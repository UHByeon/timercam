"""Supply 10 ms blocks of 997 Hz PCM to the private PulseAudio source."""

from array import array
import math
import os
import sys
import time


RATE = 48_000
BLOCK_SECONDS = 0.01
BLOCK_BYTES = round(RATE * BLOCK_SECONDS) * 2


def main(path):
    samples = array("h", (round(7_000 * math.sin(math.tau * 997 * index / RATE)) for index in range(RATE)))
    if sys.byteorder != "little":
        samples.byteswap()
    tone = samples.tobytes()

    fifo = os.open(path, os.O_WRONLY | os.O_NONBLOCK)
    offset = blocks = blocked = 0
    start = deadline = time.monotonic()
    try:
        while True:
            time.sleep(max(0, deadline - time.monotonic()))
            try:
                os.write(fifo, tone[offset:offset + BLOCK_BYTES])
            except BlockingIOError:
                blocked += 1
            else:
                # A block is smaller than PIPE_BUF, so a nonblocking write is atomic.
                offset = (offset + BLOCK_BYTES) % len(tone)
                blocks += 1
                if blocks % 100 == 0:
                    print(f"{time.monotonic() - start:.3f}s: {blocks} blocks written, {blocked} blocked", flush=True)
            deadline = max(deadline + BLOCK_SECONDS, time.monotonic() - 3 * BLOCK_SECONDS)
    finally:
        os.close(fifo)


if __name__ == "__main__":
    main(sys.argv[1])
