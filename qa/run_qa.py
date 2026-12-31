"""Run the TimerCam keyguard and recording checks on a dedicated Android emulator."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time


PACKAGE = "com.timercam.app"
RUNNER = f"{PACKAGE}.test/{PACKAGE}.RecordingInstrumentation"
ROOT = Path(__file__).resolve().parent
MIC_OPEN = "QA_MIC_INPUT_OPEN"
TEST_ERRORS = (OSError, RuntimeError, subprocess.SubprocessError, StopIteration, ValueError, KeyError)


def command(args, timeout=30):
    result = subprocess.run(args, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout)
    return result.returncode, result.stdout


def checked(args, timeout=30, log=None):
    try:
        status, output = command(args, timeout)
    except subprocess.TimeoutExpired as error:
        if log:
            log.write_bytes(error.stdout or b"")
        raise
    if log:
        log.write_text(output, encoding="utf-8")
    if status:
        raise RuntimeError(f"{Path(args[0]).name} exited {status}\n{output}")
    return output.strip()


def checked_with_microphone(args, timeout, log, microphone):
    """Attach only while the guest's current input stream is open."""
    deadline = time.monotonic() + timeout
    with log.open("w", encoding="utf-8") as writer, log.open(encoding="utf-8") as reader:
        with subprocess.Popen(args, stdout=writer, stderr=subprocess.STDOUT) as process, ExitStack() as stack:
            attached = False
            try:
                while process.poll() is None:
                    if time.monotonic() >= deadline:
                        raise subprocess.TimeoutExpired(args[0], timeout)
                    if not attached and any(line.strip() == MIC_OPEN for line in reader):
                        stack.enter_context(microphone)
                        attached = True
                    time.sleep(0.025)
                if attached:
                    microphone.check_running()
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait()
    output = log.read_text(encoding="utf-8")
    if process.returncode:
        raise RuntimeError(f"Android instrumentation exited {process.returncode}. See {log.name}.\n{output}")
    if not attached:
        raise RuntimeError(f"Android did not report an open microphone. See {log.name}.\n{output}")
    return output.strip()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("serial", help="ADB serial of the dedicated, booted test emulator")
    parser.add_argument("--sdk", default=os.environ.get("ANDROID_HOME") or os.environ.get("ANDROID_SDK_ROOT"))
    parser.add_argument("--output", type=Path, default=Path("timercam-qa-evidence"))
    parser.add_argument("--kvm-preflight-log", type=Path,
                        help="Result of the successful KVM probe before launching the emulator with -accel on")
    parser.add_argument("--emulator-info", type=Path, required=True)
    parser.add_argument("--grpc-port", type=int, required=True)
    parser.add_argument("--grpc-only", action="store_true", help="Use authenticated injection without host audio passthrough")
    args = parser.parse_args()

    def sdk_tool(folder, name):
        executable = name + (".exe" if os.name == "nt" else "")
        return str(Path(args.sdk) / folder / executable) if args.sdk else shutil.which(name) or name

    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=False)
    acceleration_log = out / "acceleration.log"
    if args.kvm_preflight_log:
        preflight = args.kvm_preflight_log.read_text(encoding="utf-8")
        acceleration_log.write_text(preflight, encoding="utf-8")
        if not re.search(r"(?m)^accel:\s*\n0\s*\nKVM \(version \d+\) is installed and usable\.", preflight):
            raise RuntimeError("The emulator's pre-launch KVM check did not pass.")
    else:
        checked([sdk_tool("emulator", "emulator"), "-accel-check"], log=acceleration_log)
    adb = [sdk_tool("platform-tools", "adb"), "-s", args.serial]

    def shell(*parts, timeout=30):
        return checked([*adb, "shell", *parts], timeout=timeout)

    if "1" not in (shell("getprop", "ro.kernel.qemu"), shell("getprop", "ro.boot.qemu")):
        raise RuntimeError("Select a dedicated Android emulator. This test does not run on phones.")
    if shell("getprop", "sys.boot_completed") != "1":
        raise RuntimeError("Wait for Android to finish booting before trying again.")

    def instrument(mode, seconds, log_name, timeout, source=5, snapshot=False, inject=False):
        print(f"{datetime.now(timezone.utc).isoformat()} {log_name}: start {mode} for {seconds}s", flush=True)
        call = [*adb, "shell", "am", "instrument", "-w", "-r", "-e", "mode", mode,
                "-e", "duration", str(seconds), "-e", "resolution", "1", "-e", "microphone", "true",
                "-e", "audio_source", str(source), "-e", "lock_immediately", "true", RUNNER]
        def record():
            if not inject:
                return checked(call, timeout=timeout, log=out / log_name)
            trace = out.parent / f"injected-{Path(log_name).stem}-mic-trace.wav"
            with closing(emulator_mic(trace)) as microphone:
                return checked_with_microphone(call, timeout, out / log_name, microphone)

        if not snapshot:
            return record()

        with ThreadPoolExecutor(max_workers=1) as pool:
            job = pool.submit(record)
            start = time.monotonic()
            for offset in ((8, 65) if mode == "all" else (6,)):
                while not job.done() and time.monotonic() < start + offset:
                    time.sleep(0.25)
                if job.done():
                    break
                stem = Path(log_name).stem
                with (out / f"{stem}-{offset}s-routing.log").open("w") as report:
                    report.write(datetime.now(timezone.utc).isoformat() + "\n")
                    for service in ("power", "audio", "media.audio_policy", "media.audio_flinger"):
                        try:
                            report.write(shell("dumpsys", service, timeout=5) + "\n")
                        except TEST_ERRORS as error:
                            report.write(f"dumpsys {service}: {error}\n")
            return job.result()

    def instrumentation_passed(output):
        return "TimerCam QA PASS" in output and "INSTRUMENTATION_CODE: -1" in output

    def inspect_audio(file, minimum):
        output = checked([sys.executable, str(ROOT / "check_fixture_audio.py"), str(file),
                          "--minimum-seconds", str(minimum), "--maximum-gap-ms", "200"],
                         timeout=60, log=out / f"{file.stem}-audio.json")
        print(output)

    def inspect_video(file, seconds):
        output = checked([sys.executable, str(ROOT / "check_video_continuity.py"), str(file), "--seconds", str(seconds)],
                         timeout=90, log=out / f"{file.stem}-video.json")
        print(output)

    def pull_cache(name, target):
        with target.open("wb") as media:
            subprocess.run([*adb, "exec-out", "run-as", PACKAGE, "cat", f"cache/{name}"],
                           stdout=media, check=True, timeout=30)

    def json_result(output, key):
        line = next(line for line in output.splitlines() if line.startswith('{"' + key + '":'))
        return json.loads(line)[key]

    def probe(label, source):
        shell("run-as", PACKAGE, "rm", "-f", "cache/audio-probe.wav")
        report = instrument("audio_probe", 5, f"{label}.log", 45, source=source, inject=label.startswith("grpc-"))
        if not instrumentation_passed(report):
            try:
                pull_cache("audio-probe.wav", out / f"{label}-partial.wav")
            except subprocess.SubprocessError as error:
                print(f"Partial AudioRecord WAV unavailable: {error}")
            raise RuntimeError(f"Android AudioRecord probe failed. See {label}.log.")
        clip = out / f"{label}.wav"
        pull_cache("audio-probe.wav", clip)
        inspect_audio(clip, 4.5)

    def platform_control(prefix):
        log_name = f"{prefix}-platform.log"
        platform = instrument("platform", 30, log_name, 100, snapshot=True, inject=prefix == "grpc")
        control = out / f"{prefix}-platform.mp4"
        pull_cache("platform-control.mp4", control)
        inspect_audio(control, 29)
        if not instrumentation_passed(platform):
            raise RuntimeError(f"Android control instrumentation did not pass. See {log_name}.")
        clip = json_result(platform, "platform_control")
        seconds = clip["duration_ms"] / 1_000
        if (abs(seconds - 30) > 1 or abs(clip["wall_elapsed_ms"] - 30_000) > 1_000
                or clip["last_video_pts_us"] < 29_000_000 or clip["max_video_gap_us"] > 250_000
                or clip["video_frames"] < 24 * seconds or abs(clip["audio_duration_us"] - 30_000_000) > 1_000_000):
            raise RuntimeError(f"The emulator failed the Camera2 and MediaRecorder control. See {log_name}.")

    def app_baseline(inject):
        report = instrument("baseline", 12, "baseline.log", 85, snapshot=True, inject=inject)
        if not instrumentation_passed(report):
            raise RuntimeError("The unlocked app recording did not pass. See baseline.log.")
        clip = json_result(report, "recording")["recording"]
        file = out / "baseline.mp4"
        checked([*adb, "pull", f"/sdcard/Movies/TimerCam/{clip['file']}", str(file)], timeout=45)
        inspect_audio(file, 11)

    def lock_test(inject):
        shell("cmd", "lock_settings", "set-disabled", "false")
        shell("wm", "dismiss-keyguard")
        locked = instrument("all", 90, "locked.log", 210, snapshot=True, inject=inject)
        name = re.search(r"MediaStore finalized (TimerCam_[0-9A-Za-z_.-]+\.mp4) with the display still off", locked)
        if name is None:
            raise RuntimeError("No published MP4 was reported while the display was off. See locked.log.")
        saved = out / "locked.mp4"
        checked([*adb, "pull", f"/sdcard/Movies/TimerCam/{name[1]}", str(saved)], timeout=90)
        video_ok = evaluate("Saved video continuity", inspect_video, saved, 90, force_stop=False)
        audio_ok = evaluate("Saved audio continuity", inspect_audio, saved, 89, force_stop=False)
        if not (video_ok and audio_ok):
            raise RuntimeError("The published MP4 failed its video or audio continuity check.")
        if not instrumentation_passed(locked):
            raise RuntimeError("The locked recording did not pass the Android instrumentation checks. See locked.log.")

    def evaluate(label, check, *arguments, force_stop=True):
        try:
            check(*arguments)
            print(f"{label}: PASS")
            return True
        except TEST_ERRORS as error:
            print(f"{label}: FAIL\n{error}")
            if force_stop:
                shell("am", "force-stop", PACKAGE)
            return False

    def qualify_microphone(label, prefix):
        if not evaluate(f"{label} → Android AudioRecord CAMCORDER", probe, f"{prefix}-camcorder", 5):
            evaluate(f"{label} → Android AudioRecord MIC", probe, f"{prefix}-mic", 1)
            return False
        return evaluate(f"{label} → Android MediaRecorder", platform_control, prefix)

    def verify_timer_cam(label, inject):
        print(f"Android PCM and MediaRecorder passed using {label}.")
        if not evaluate("TimerCam with display on", app_baseline, inject):
            raise RuntimeError(f"TimerCam failed the unlocked recording with {label}.")
        if not evaluate("TimerCam with 90-second lock and automatic save", lock_test, inject):
            raise RuntimeError(f"TimerCam failed the locked recording with {label}.")

    checked([*adb, "install", "-r", "-g", str(ROOT / "timercam-debug.apk")], timeout=120,
            log=out / "install-app.log")
    checked([*adb, "install", "-r", str(ROOT / "timercam-instrumentation.apk")], timeout=120,
            log=out / "install-instrumentation.log")

    from emulator_microphone import VirtualMicrophone

    def emulator_mic(trace):
        return VirtualMicrophone(args.emulator_info, args.grpc_port, trace)

    previous = shell("cmd", "lock_settings", "get-disabled")
    if previous not in {"true", "false"}:
        raise RuntimeError("Cannot read the test emulator's keyguard setting.")
    try:
        shell("input", "keyevent", "KEYCODE_WAKEUP")
        shell("wm", "dismiss-keyguard")
        if args.grpc_only:
            if not evaluate("Virtual microphone → Android AudioRecord CAMCORDER", probe, "grpc-camcorder", 5):
                evaluate("Virtual microphone → Android AudioRecord MIC", probe, "grpc-mic", 1)
            evaluate("Virtual microphone → Android MediaRecorder", platform_control, "grpc")
            evaluate("TimerCam with display on", app_baseline, True)
            if not evaluate("TimerCam with 90-second lock and automatic save", lock_test, True):
                raise RuntimeError("TimerCam failed the locked recording with the virtual microphone.")
        else:
            with closing(emulator_mic(out.parent / "host-passthrough.wav")) as microphone:
                microphone.set_host_passthrough(True)
            if qualify_microphone("PulseAudio", "pulse"):
                verify_timer_cam("PulseAudio", False)
            elif qualify_microphone("Virtual microphone", "grpc"):
                verify_timer_cam("the virtual microphone", True)
            else:
                raise RuntimeError("No emulator input passed the Android microphone checks.")
        print(f"PASS: 90-second locked recording, automatic save, video and audio. Evidence: {out}")
    finally:
        shell("cmd", "lock_settings", "set-disabled", previous)


if __name__ == "__main__":
    try:
        main()
    except TEST_ERRORS as error:
        print(f"Test incomplete or failed: {error}", file=sys.stderr)
        sys.exit(1)
