"""Check the test microphone's 997 Hz reference tone in a saved recording."""

import argparse
from array import array
import json
import math
import subprocess
import sys

RATE = 8_000
TARGET_HZ = 997
WINDOW_MS = 100
WINDOW_SAMPLES = RATE * WINDOW_MS // 1_000


def tone_fraction(samples, frequency):
    energy = sum(sample * sample for sample in samples)
    if not energy:
        return 0
    coefficient = 2 * math.cos(2 * math.pi * frequency / RATE)
    previous = older = 0.0
    for sample in samples:
        previous, older = sample + coefficient * previous - older, previous
    power = previous**2 + older**2 - coefficient * previous * older
    return min(1, 2 * power / (len(samples) * energy))


def measure(samples):
    window_count = len(samples) // WINDOW_SAMPLES
    tone_windows = []
    quiet_windows = 0
    for index in range(window_count):
        start = index * WINDOW_SAMPLES
        window = samples[start : start + WINDOW_SAMPLES]
        if max(abs(sample) for sample in window) < 128:
            quiet_windows += 1
            continue
        # Allow a small mismatch between host and emulator sample clocks.
        if max(tone_fraction(window, TARGET_HZ + delta) for delta in (-2, -1, 0, 1, 2)) >= 0.35:
            tone_windows.append(index)
    boundaries = [-1, *tone_windows, window_count]
    longest_gap = max(end - start - 1 for start, end in zip(boundaries, boundaries[1:]))
    return {
        "audio_seconds": len(samples) / RATE,
        "tone_seconds": len(tone_windows) * WINDOW_MS / 1_000,
        "first_tone_second": tone_windows[0] * WINDOW_MS / 1_000 if tone_windows else None,
        "last_tone_second": tone_windows[-1] * WINDOW_MS / 1_000 if tone_windows else None,
        "longest_tone_gap_ms": longest_gap * WINDOW_MS,
        "quiet_seconds": quiet_windows * WINDOW_MS / 1_000,
        "audible_without_reference_seconds": (window_count - quiet_windows - len(tone_windows)) * WINDOW_MS / 1_000,
        "longest_interior_tone_gap_ms": max(
            (end - start - 1 for start, end in zip(tone_windows, tone_windows[1:])),
            default=0,
        ) * WINDOW_MS,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("video")
    parser.add_argument("--minimum-seconds", type=float, required=True)
    parser.add_argument("--maximum-gap-ms", type=int)
    args = parser.parse_args()
    decoded = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", args.video, "-map", "0:a:0", "-ac", "1",
         "-af", f"aresample={RATE}:async=1:min_hard_comp=0.05:first_pts=0", "-f", "s16le", "-"],
        stdout=subprocess.PIPE,
    )
    if decoded.returncode:
        return 1
    samples = array("h")
    samples.frombytes(decoded.stdout)
    if sys.byteorder == "big":
        samples.byteswap()
    result = measure(samples)
    print(json.dumps(result, ensure_ascii=False))
    if args.maximum_gap_ms is not None and result["longest_tone_gap_ms"] > args.maximum_gap_ms:
        return 1
    return 0 if result["tone_seconds"] >= args.minimum_seconds else 1


if __name__ == "__main__":
    sys.exit(main())
