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
PREFILL_SECONDS = 0.20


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
        start = time.monotonic()
        # The blocking emulator queue holds about 300 ms. Prime it below that limit.
        deadline = start - PREFILL_SECONDS
        with (wave.open(str(self.trace), "wb") as capture,
              self.trace.with_suffix(".progress.tsv").open("w", encoding="utf-8", buffering=1) as progress):
            capture.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
            progress.write("producer_elapsed_seconds\tpcm_seconds_produced\n")
            offset = 0
            packet_count = 0
            while not self.stop.wait(max(0, deadline - time.monotonic())):
                packet = tone[offset:offset + packet_bytes]
                capture.writeframesraw(packet)
                packet_count += 1
                if packet_count == 1 or packet_count % (RATE // SAMPLES_PER_PACKET) == 0:
                    progress.write(f"{time.monotonic() - start:.3f}\t{packet_count * PACKET_SECONDS:.2f}\n")
                yield AudioPacket(format=audio_format, audio=packet)
                offset = (offset + packet_bytes) % len(tone)
                deadline = max(deadline + PACKET_SECONDS, time.monotonic() - PREFILL_SECONDS)

    def __enter__(self):
        try:
            self.set_host_passthrough(False)
            self.stream = self.stub.injectAudio.future(self.packets(), timeout=420, metadata=self.auth)
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline:
                self.check_running()
                if self.stub.getMicrophoneState(Empty(), timeout=5, metadata=self.auth).realAudioEnabled:
                    return self
                time.sleep(0.1)
            raise RuntimeError("The gRPC microphone stream did not take over the emulator audio input.")
        except grpc.RpcError as error:
            self.stop.set()
            self.close()
            raise RuntimeError(f"Could not attach the emulator microphone: {error.code().name}") from error
        except BaseException:
            self.stop.set()
            self.close()
            raise

    def __exit__(self, *_):
        self.stop.set()
        try:
            # This may time out if the guest has already stopped reading its audio device.
            self.stream.result(timeout=4)
        except grpc.FutureTimeoutError:
            self.stream.cancel()
        except grpc.RpcError as error:
            raise RuntimeError(f"Emulator microphone stream failed: {error.code().name}") from error
        finally:
            self.close()

    def set_host_passthrough(self, enabled):
        self.stub.setMicrophoneState(MicrophoneState(realAudioEnabled=enabled), timeout=10, metadata=self.auth)
        actual = self.stub.getMicrophoneState(Empty(), timeout=5, metadata=self.auth).realAudioEnabled
        if actual != enabled:
            raise RuntimeError(f"Host microphone passthrough did not switch to {enabled}.")

    def close(self):
        self.channel.close()

    def check_running(self):
        if self.stream.done():
            try:
                self.stream.result()
            except grpc.RpcError as error:
                raise RuntimeError(f"Emulator microphone stream stopped: {error.code().name}") from error
            raise RuntimeError("The gRPC microphone stream closed during recording.")
