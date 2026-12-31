#!/usr/bin/env bash
set -euo pipefail

project=$(cd "$(dirname "$0")/.." && pwd)
out="$project/evidence"
mkdir -p "$out"
sdk=${ANDROID_HOME:-${ANDROID_SDK_ROOT:?Android SDK is unavailable}}
tools="$sdk/cmdline-tools/latest/bin"
emulator="$sdk/emulator/emulator"
adb="$sdk/platform-tools/adb"
image='system-images;android-35;default;x86_64'
avd=TimerCam_KVM_API35
serial=emulator-5554
grpc_port=8554
run=$(mktemp -d "${RUNNER_TEMP:-/tmp}/timercam-kvm.XXXXXX")

export ANDROID_USER_HOME="$run/android"
export ANDROID_AVD_HOME="$ANDROID_USER_HOME/avd"
export ANDROID_EMULATOR_HOME="$ANDROID_USER_HOME"
export XDG_RUNTIME_DIR="$run/runtime"
export PULSE_RUNTIME_PATH="$run/pulse-runtime"
export PULSE_STATE_PATH="$run/pulse-state"
export PULSE_SERVER="unix:$PULSE_RUNTIME_PATH/native"
export PULSE_COOKIE="$PULSE_RUNTIME_PATH/cookie"
export PULSE_SOURCE=mic_fixture PULSE_SINK=speaker_fixture
install -d -m 700 "$ANDROID_AVD_HOME" "$XDG_RUNTIME_DIR" "$PULSE_RUNTIME_PATH" "$PULSE_STATE_PATH"
head -c 256 /dev/urandom > "$PULSE_COOKIE"
chmod 600 "$PULSE_COOKIE"

cleanup() {
    if [ -n "${audio_state_pid:-}" ]; then
        kill "$audio_state_pid" 2>/dev/null || true
        wait "$audio_state_pid" 2>/dev/null || true
    fi
    if [ -n "${mic_trace_pid:-}" ]; then
        kill -INT "$mic_trace_pid" 2>/dev/null || true
        wait "$mic_trace_pid" 2>/dev/null || true
        if [ -s "$out/host-mic-trace.wav" ]; then
            python3 "$project/qa/check_fixture_audio.py" "$out/host-mic-trace.wav" --minimum-seconds 1 --maximum-gap-ms 200 > "$out/host-mic-trace.json" || true
        fi
    fi
    for trace in "$out"/injected-*-mic-trace.wav; do
        if [ -s "$trace" ] && [ ! -f "${trace%.wav}.json" ]; then
            python3 "$project/qa/check_fixture_audio.py" "$trace" \
                --minimum-seconds 1 --maximum-gap-ms 200 > "${trace%.wav}.json" || true
        fi
    done
    if [ -n "${emulator_pid:-}" ]; then
        timeout 15 "$adb" -s "$serial" logcat -d -v threadtime -s \
            TimerCamCamera:I TimerCamAudioProbe:I CameraService:W MediaRecorder:W AudioRecord:W \
            AudioFlinger:W android.hardware.audio@7.1-impl.ranchu:D AndroidRuntime:E '*:S' \
            > "$out/android-recording.log" 2>&1 || true
        timeout 8 "$adb" -s "$serial" logcat -d -b kernel -v threadtime > "$out/android-kernel.log" 2>&1 || true
        kill "$emulator_pid" 2>/dev/null || true
    fi
    if [ -n "${tone_pid:-}" ]; then
        kill "$tone_pid" 2>/dev/null || true
        wait "$tone_pid" 2>/dev/null || true
    fi
    if [ -n "${pulse_pid:-}" ]; then kill "$pulse_pid" 2>/dev/null || true; fi
}
trap cleanup EXIT

"$tools/sdkmanager" --install emulator platform-tools "$image" > "$out/sdk-install.log" 2>&1 || {
    tail -40 "$out/sdk-install.log"
    exit 1
}
"$emulator" -accel-check | tee "$out/kvm.log"
printf 'no\n' | "$tools/avdmanager" create avd --name "$avd" --package "$image" --device pixel_6

python3 -m venv "$run/python"
python="$run/python/bin/python"
"$python" -m pip --disable-pip-version-check install --only-binary=:all: \
    grpcio==1.86.1 grpcio-tools==1.78.0 protobuf==6.33.6 > "$out/grpc-install.log" 2>&1 || {
    tail -25 "$out/grpc-install.log"
    exit 1
}
mkdir -p "$run/proto"
"$python" -m grpc_tools.protoc -I "$sdk/emulator/lib" --python_out="$run/proto" \
    --grpc_python_out="$run/proto" "$sdk/emulator/lib/emulator_controller.proto"

# Feed the FIFO at recording cadence. The built-in sine source posts two-second blocks.
cat > "$run/fixture.pa" <<EOF
load-module module-native-protocol-unix socket=$PULSE_RUNTIME_PATH/native auth-cookie=$PULSE_COOKIE
load-module module-pipe-source source_name=mic_fixture file=$run/mic.pcm rate=48000 channels=1 format=s16le
load-module module-null-sink sink_name=speaker_fixture rate=48000 channels=2 channel_map=stereo
set-default-source mic_fixture
set-default-sink speaker_fixture
EOF
pulseaudio -nF "$run/fixture.pa" --daemonize=no --use-pid-file=no --high-priority=no --realtime=no --exit-idle-time=-1 > "$out/pulse.log" 2>&1 &
pulse_pid=$!
for _ in {1..15}; do
    if pactl info >/dev/null 2>&1; then break; fi
    sleep 1
done
pactl list sources short | tee "$out/audio-sources.log"
test -p "$run/mic.pcm"
"$python" "$project/qa/write_pulse_tone.py" "$run/mic.pcm" > "$out/mic-fixture.log" 2>&1 &
tone_pid=$!
date -u +%FT%T.%NZ > "$out/host-mic-trace-start.txt"
ffmpeg -nostdin -v error -f pulse -i mic_fixture -ar 8000 -ac 1 -c:a pcm_s16le "$out/host-mic-trace.wav" > "$out/host-mic-trace.log" 2>&1 &
mic_trace_pid=$!

"$adb" start-server
"$emulator" -avd "$avd" -port 5554 -accel on -gpu swiftshader -qt-hide-window -no-boot-anim \
    -no-snapshot -no-metrics -crash-report-mode disabled -camera-back emulated -camera-front none \
    -audio pa -allow-host-audio -grpc "$grpc_port" -grpc-use-token \
    -cores 2 -memory 3072 -skin 432x960 > "$out/emulator.log" 2>&1 &
emulator_pid=$!
timeout 150 "$adb" -s "$serial" wait-for-device
deadline=$((SECONDS + 175))
while :; do
    state=$(timeout 12 "$adb" -s "$serial" shell 'getprop sys.boot_completed; am get-started-user-state 0; service check media.camera' 2>/dev/null | tr -d '\r' || true)
    if [[ "$state" == $'1\nRUNNING_UNLOCKED\nService media.camera: found' ]]; then
        printf '%s\n' "$state" > "$out/guest-ready.log"
        break
    fi
    if ! kill -0 "$emulator_pid" 2>/dev/null || (( SECONDS >= deadline )); then
        printf '%s\n' "$state" > "$out/guest-ready.log"
        tail -45 "$out/emulator.log"
        exit 1
    fi
    sleep 3
done
timeout 10 "$adb" -s "$serial" shell cat /proc/asound/cards > "$out/guest-sound-card.log" 2>&1 || true

if ! kill -0 "$tone_pid" 2>/dev/null; then
    tail -20 "$out/mic-fixture.log"
    exit 1
fi
timeout 12 ffmpeg -nostdin -v error -f pulse -i mic_fixture -t 3.1 -c:a aac "$out/host-mic-reference.m4a"
python3 "$project/qa/check_fixture_audio.py" "$out/host-mic-reference.m4a" --minimum-seconds 3 --maximum-gap-ms 200 | tee "$out/host-mic-reference.json"
pactl list source-outputs short | tee "$out/emulator-audio-connection.log"
(
    while :; do
        date -u +%FT%T.%NZ
        pactl list source-outputs
        sleep 4
    done
) > "$out/pulse-source-outputs.log" 2>&1 &
audio_state_pid=$!

shopt -s nullglob
registrations=()
for registration in "$XDG_RUNTIME_DIR"/avd/running/pid_*.ini; do
    if grep -Fxq "grpc.port=$grpc_port" "$registration"; then
        registrations+=("$registration")
    fi
done
if (( ${#registrations[@]} != 1 )); then
    echo "Expected one private emulator registration for gRPC port $grpc_port, found ${#registrations[@]}." >&2
    exit 1
fi
emulator_info=${registrations[0]}
ss -H -ltn "sport = :$grpc_port" > "$out/grpc-listener.log"
if ! awk -v port="$grpc_port" '
    $4 == "127.0.0.1:" port || $4 == "[::ffff:127.0.0.1]:" port || $4 == "[::1]:" port { local_count++; next }
    { other_count++ }
    END { exit (!local_count || other_count) }
' "$out/grpc-listener.log"; then
    echo "Expected the authenticated emulator gRPC listener on loopback only." >&2
    cat "$out/grpc-listener.log" >&2
    exit 1
fi
PYTHONPATH="$run/proto" "$python" -u "$project/qa/run_qa.py" "$serial" --sdk "$sdk" --output "$out/capture" \
    --kvm-preflight-log "$out/kvm.log" --emulator-info "$emulator_info" --grpc-port "$grpc_port" \
    2>&1 | tee "$out/result.log"
if [ -s "$out/injected-locked-mic-trace.wav" ]; then
    python3 "$project/qa/check_fixture_audio.py" "$out/injected-locked-mic-trace.wav" --minimum-seconds 89 \
        --maximum-gap-ms 200 | tee "$out/injected-locked-mic-trace.json"
fi
