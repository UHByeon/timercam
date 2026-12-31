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
image_dir="$sdk/system-images/android-35/default/x86_64"
avd=TimerCam_KVM_API35
serial=emulator-5554
grpc_port=8554
run=$(mktemp -d "${RUNNER_TEMP:-/tmp}/timercam-kvm.XXXXXX")

export ANDROID_USER_HOME="$run/android"
export ANDROID_AVD_HOME="$ANDROID_USER_HOME/avd"
export ANDROID_EMULATOR_HOME="$ANDROID_USER_HOME"
export XDG_RUNTIME_DIR="$run/runtime"
install -d -m 700 "$ANDROID_AVD_HOME" "$XDG_RUNTIME_DIR"

cleanup() {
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
}
trap cleanup EXIT

"$tools/sdkmanager" --install emulator platform-tools "$image" > "$out/sdk-install.log" 2>&1 || {
    tail -40 "$out/sdk-install.log"
    exit 1
}
"$emulator" -accel-check | tee "$out/kvm.log"
module="$project/qa/emulator/virtio_snd.ko"
vendor_image="$run/vendor-timercam.img"
python3 "$project/qa/emulator/make_vendor.py" "$image_dir" "$module" "$vendor_image"     > "$out/vendor-image.log" 2>&1 || {
    cat "$out/vendor-image.log"
    exit 1
}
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

"$adb" start-server
# Keep the guest VirtIO microphone, with audio supplied by the authenticated controller.
"$emulator" -avd "$avd" -vendor "$vendor_image" -port 5554 -accel on -gpu swiftshader -qt-hide-window -no-boot-anim \
    -no-snapshot -no-metrics -crash-report-mode disabled -camera-back emulated -camera-front none \
    -audio none -allow-host-audio -grpc "$grpc_port" -grpc-use-token \
    -cores 2 -memory 3072 -skin 432x960 -show-kernel > "$out/emulator.log" 2>&1 &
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
# The vendor builder verifies the module bytes. The guest boot log confirms
# the kernel actually loaded that module, without elevated ADB access.
if ! grep -F 'Loaded kernel module /vendor/lib/modules/virtio_snd.ko' "$out/emulator.log"     | tee "$out/guest-module.log"; then
    echo "The Android kernel did not report loading the VirtIO sound module."
    exit 1
fi
timeout 10 "$adb" -s "$serial" shell cat /proc/asound/cards     > "$out/guest-sound-card.log" 2>&1 || true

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
    --kvm-preflight-log "$out/kvm.log" --emulator-info "$emulator_info" --grpc-port "$grpc_port" --grpc-only \
    2>&1 | tee "$out/result.log"
if [ -s "$out/injected-locked-mic-trace.wav" ]; then
    python3 "$project/qa/check_fixture_audio.py" "$out/injected-locked-mic-trace.wav" --minimum-seconds 89 \
        --maximum-gap-ms 200 | tee "$out/injected-locked-mic-trace.json"
fi
