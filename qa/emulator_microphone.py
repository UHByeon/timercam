"""Feed a continuous test tone to the emulator's authenticated virtual microphone."""

from array import array
import math
from pathlib import Path
import sys
from threading import Event
import time
import wave

import grpc
from google.protobuf.empty_pb2 import Empty

from emulator_controller_pb2 import AudioFormat, AudioPacket, MicrophoneState
from emulator_controller_pb2_grpc import EmulatorControllerStub


RATE = 48_000
PACKET_SECONDS = 0.02
SAMPLES_PER_PACKET = round(RATE * PACKET_SECONDS)


class VirtualMicrophone:
    def __init__(self, registration, port, trace):
        values = dict(line.split("=", 1) for line in registration.read_text().splitlines() if "=" in line)
        token = values.get("grpc.token")
        if not token or values.get("grpc.port") != str(port):
            raise RuntimeError("The emulator did not publish the expected local gRPC port and token.")
        self.channel = grpc.insecure_channel(f"127.0.0.1:{port}")
        self.stub = EmulatorControllerStub(self.channel)
        self.auth = (("authorization", f"Bearer {token}"),)
        self.trace = Path(trace)
        self.stop = Event()
        self.stream = None

    def packets(self):
        samples = array("h", (round(7_000 * math.sin(math.tau * 997 * index / RATE)) for index in range(RATE)))
        if sys.byteorder == "big":
            samples.byteswap()
        tone = samples.tobytes()
        packet_bytes = SAMPLES_PER_PACKET * 2
        audio_format = AudioFormat(samplingRate=RATE, channels=AudioFormat.Mono,
                                   format=AudioFormat.AUD_FMT_S16, mode=AudioFormat.MODE_UNSPECIFIED)
        self.trace.with_suffix(".start.txt").write_text(f"{time.time():.6f}\n", encoding="utf-8")
        deadline = time.monotonic()
        with wave.open(str(self.trace), "wb") as capture:
            capture.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
            offset = 0
            while not self.stop.wait(max(0, deadline - time.monotonic())):
                packet = tone[offset:offset + packet_bytes]
                capture.writeframesraw(packet)
                yield AudioPacket(format=audio_format, audio=packet)
                offset = (offset + packet_bytes) % len(tone)
                deadline = max(deadline + PACKET_SECONDS, time.monotonic() - 0.25)

    def __enter__(self):
        try:
            self.stub.setMicrophoneState(MicrophoneState(realAudioEnabled=False), timeout=10, metadata=self.auth)
            if self.stub.getMicrophoneState(Empty(), timeout=5, metadata=self.auth).realAudioEnabled:
                raise RuntimeError("Host microphone passthrough is still enabled.")
            self.stream = self.stub.injectAudio.future(self.packets(), timeout=420, metadata=self.auth)
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline:
                self.check_running()
                if self.stub.getMicrophoneState(Empty(), timeout=5, metadata=self.auth).realAudioEnabled:
                    return self
                time.sleep(0.1)
            raise RuntimeError("The gRPC microphone stream did not take over the emulator audio input.")
        except BaseException:
            self.stop.set()
            self.channel.close()
            raise

    def __exit__(self, *_):
        self.stop.set()
        try:
            # This may time out if the guest has already stopped reading its audio device.
            self.stream.result(timeout=4)
        except grpc.FutureTimeoutError:
            self.stream.cancel()
        finally:
            self.channel.close()

    def check_running(self):
        if self.stream.done():
            self.stream.result()
            raise RuntimeError("The gRPC microphone stream closed during recording.")
