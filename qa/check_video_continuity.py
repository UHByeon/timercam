"""Verify timing and visible motion in a TimerCam moving-fixture recording."""

import argparse
from fractions import Fraction
from itertools import pairwise
import json
import math
from pathlib import Path
import re
import subprocess

MAX_GAP = Fraction(1, 4)
MIN_FPS = 24
DURATION_TOLERANCE = 1
FREEZE_EVENT = re.compile(r"lavfi\.freezedetect\.freeze_(start|duration|end):\s+(\S+)")


def inspect(path, expected, report):
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_frames", "-show_packets",
         "-show_entries", "format=duration,start_time:stream=time_base:frame=best_effort_timestamp:packet=dts",
         "-of", "json", str(path)],
        capture_output=True, text=True, timeout=120,
    )
    if probe.returncode or probe.stderr.strip():
        raise RuntimeError("ffprobe: " + probe.stderr.strip())
    media = json.loads(probe.stdout)
    time_base = Fraction(media["streams"][0]["time_base"])
    start = Fraction(media["format"].get("start_time", "0"))
    duration = Fraction(media["format"]["duration"])
    items = media["packets_and_frames"]
    frames = [int(item["best_effort_timestamp"]) for item in items if item["type"] == "frame"]
    packets = [int(item["dts"]) for item in items if item["type"] == "packet"]
    if len(frames) < 2 or len(packets) < 2:
        raise ValueError("Too few video frames or packets to measure continuity.")

    frame_steps = [right - left for left, right in pairwise(frames)]
    packet_steps = [right - left for left, right in pairwise(packets)]
    nonincreasing_pts = sum(step <= 0 for step in frame_steps)
    nonincreasing_dts = sum(step <= 0 for step in packet_steps)
    frame_gap = max(frame_steps) * time_base
    edge_gap = max(frames[0] * time_base - start, start + duration - frames[-1] * time_base)
    fps = len(frames) / duration

    report.update(duration_seconds=float(duration), video_frames=len(frames), fps=round(float(fps), 3),
                  max_timestamp_gap_ms=round(float(max(frame_gap, edge_gap) * 1000), 3),
                  max_interframe_gap_ms=round(float(frame_gap * 1000), 3),
                  nonincreasing_frame_pts=nonincreasing_pts, nonincreasing_packet_dts=nonincreasing_dts)
    errors = report["errors"]
    if abs(float(duration) - expected) > DURATION_TOLERANCE:
        errors.append(f"Duration differs from {expected:g} s by more than {DURATION_TOLERANCE} s.")
    if fps < MIN_FPS:
        errors.append(f"Video frame rate is below {MIN_FPS} fps.")
    if nonincreasing_pts or nonincreasing_dts:
        errors.append("Video frame PTS or packet DTS failed the monotonic clock check.")
    if max(frame_gap, edge_gap) >= MAX_GAP:
        errors.append("Video has a timestamp gap of at least 250 ms.")

    decoded = subprocess.run(
        ["ffmpeg", "-nostdin", "-hide_banner", "-nostats", "-v", "info", "-xerror", "-copyts", "-noautorotate",
         "-i", str(path), "-map", "0:v:0", "-vf", "freezedetect=n=-60dB:d=0.25", "-fps_mode", "passthrough",
         "-enc_time_base:v", f"{time_base.numerator}:{time_base.denominator}", "-f", "null", "-"],
        capture_output=True, text=True, timeout=120,
    )
    if decoded.returncode:
        raise RuntimeError("FFmpeg decode: " + "\n".join(decoded.stderr.strip().splitlines()[-5:]))

    freezes = []
    for event, value in FREEZE_EVENT.findall(decoded.stderr):
        if event == "start":
            freezes.append({"start_seconds": float(value) - float(start)})
        elif freezes:
            freezes[-1][f"{event}_seconds"] = float(value) - (float(start) if event == "end" else 0)
    # FFmpeg may leave the final freeze open when the file ends without new motion.
    report["freezes_at_least_250ms"] = freezes
    if freezes:
        errors.append("FFmpeg found a freeze of at least 250 ms in the moving fixture.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", type=Path)
    parser.add_argument("--seconds", type=float, required=True, help="Expected recording length")
    args = parser.parse_args()
    if not math.isfinite(args.seconds) or args.seconds <= 0:
        parser.error("--seconds must be a positive finite number")
    report = {"file": str(args.file), "expected_seconds": args.seconds, "errors": []}
    try:
        report["size_bytes"] = args.file.stat().st_size
        inspect(args.file.resolve(), args.seconds, report)
    except (OSError, ValueError, KeyError, IndexError, ZeroDivisionError, RuntimeError, subprocess.TimeoutExpired) as error:
        report["errors"].append(str(error))
    report["passed"] = not report["errors"]
    print(json.dumps(report))
    return int(not report["passed"])


if __name__ == "__main__":
    raise SystemExit(main())
