from __future__ import annotations

import argparse
import array
import ctypes
import json
import os
import sys
import threading
import time
import wave
from pathlib import Path


SND_PCM_STREAM_PLAYBACK = 0
SND_PCM_ACCESS_RW_INTERLEAVED = 3
SND_PCM_FORMAT_S16_LE = 2
CLOCK_TAI = getattr(time, "CLOCK_TAI", 11)
TIMER_ABSTIME = 1


def pcm_duration(path: Path) -> float:
    with wave.open(str(path), "rb") as source:
        return source.getnframes() / source.getframerate()


def priming_frames(frame_count: int) -> bytes:
    # Very low-level, nonzero noise opens speaker-side silence gates before speech.
    values = array.array("h")
    state = 0x13579
    for _ in range(frame_count):
        state = (1103515245 * state + 12345) & 0x7FFFFFFF
        value = ((state >> 16) % 257) - 128
        values.extend((value, value))
    if sys.byteorder != "little":
        values.byteswap()
    return values.tobytes()


def wait_until(target_tai_ns: int) -> None:
    libc = ctypes.CDLL(None)
    target = Timespec(target_tai_ns // 1_000_000_000, target_tai_ns % 1_000_000_000)
    result = libc.clock_nanosleep(CLOCK_TAI, TIMER_ABSTIME, ctypes.byref(target), None)
    if result:
        raise RuntimeError(f"clock_nanosleep failed: {result}")


class Timespec(ctypes.Structure):
    _fields_ = [("tv_sec", ctypes.c_long), ("tv_nsec", ctypes.c_long)]


class AlsaPlayer:
    progress = None
    def __init__(self, device: str, pcm_path: Path) -> None:
        with wave.open(str(pcm_path), "rb") as source:
            if (source.getsampwidth(), source.getframerate(), source.getnchannels()) != (2, 48000, 2):
                raise RuntimeError("synchronized audio must be 48kHz stereo S16_LE PCM")
            self.frames = source.readframes(source.getnframes())
        if not self.frames:
            raise RuntimeError("synchronized audio is empty")

        self.lib = ctypes.CDLL("libasound.so.2")
        self.pcm = ctypes.c_void_p()
        self._configure_signatures()
        self._check(self.lib.snd_pcm_open(ctypes.byref(self.pcm), device.encode(), SND_PCM_STREAM_PLAYBACK, 0), "open")
        self._check(
            self.lib.snd_pcm_set_params(
                self.pcm,
                SND_PCM_FORMAT_S16_LE,
                SND_PCM_ACCESS_RW_INTERLEAVED,
                2,
                48000,
                1,
                50_000,
            ),
            "configure",
        )
        self._prime()

    def _configure_signatures(self) -> None:
        self.lib.snd_pcm_open.argtypes = [ctypes.POINTER(ctypes.c_void_p), ctypes.c_char_p, ctypes.c_int, ctypes.c_int]
        self.lib.snd_pcm_set_params.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_uint, ctypes.c_uint, ctypes.c_int, ctypes.c_uint]
        self.lib.snd_pcm_get_params.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.c_ulong)]
        self.lib.snd_pcm_sw_params_malloc.argtypes = [ctypes.POINTER(ctypes.c_void_p)]
        self.lib.snd_pcm_sw_params_current.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        self.lib.snd_pcm_sw_params_set_start_threshold.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong]
        self.lib.snd_pcm_sw_params.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        self.lib.snd_pcm_writei.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong]
        self.lib.snd_pcm_writei.restype = ctypes.c_long
        self.lib.snd_pcm_delay.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_long)]
        self.lib.snd_pcm_recover.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
        self.lib.snd_pcm_start.argtypes = [ctypes.c_void_p]
        self.lib.snd_pcm_drain.argtypes = [ctypes.c_void_p]
        self.lib.snd_pcm_close.argtypes = [ctypes.c_void_p]
        self.lib.snd_pcm_sw_params_free.argtypes = [ctypes.c_void_p]
        self.lib.snd_strerror.argtypes = [ctypes.c_int]
        self.lib.snd_strerror.restype = ctypes.c_char_p

    def _check(self, result: int, action: str) -> None:
        if result < 0:
            detail = self.lib.snd_strerror(result).decode(errors="replace")
            raise RuntimeError(f"ALSA {action} failed: {detail}")

    def _prime(self) -> None:
        buffer_frames = ctypes.c_ulong()
        period_frames = ctypes.c_ulong()
        self._check(self.lib.snd_pcm_get_params(self.pcm, ctypes.byref(buffer_frames), ctypes.byref(period_frames)), "get params")
        sw_params = ctypes.c_void_p()
        self._check(self.lib.snd_pcm_sw_params_malloc(ctypes.byref(sw_params)), "allocate sw params")
        try:
            self._check(self.lib.snd_pcm_sw_params_current(self.pcm, sw_params), "read sw params")
            self._check(
                self.lib.snd_pcm_sw_params_set_start_threshold(self.pcm, sw_params, buffer_frames.value + 1),
                "set start threshold",
            )
            self._check(self.lib.snd_pcm_sw_params(self.pcm, sw_params), "apply sw params")
        finally:
            self.lib.snd_pcm_sw_params_free(sw_params)

        self.initial_frames = min(len(self.frames) // 4, buffer_frames.value)
        initial = ctypes.create_string_buffer(self.frames[: self.initial_frames * 4])
        written = self.lib.snd_pcm_writei(self.pcm, initial, self.initial_frames)
        self._check(int(written), "prime")
        if written != self.initial_frames:
            raise RuntimeError(f"ALSA prime was short: {written}/{self.initial_frames} frames")

    def play_at(self, target_tai_ns: int) -> int:
        wait_until(target_tai_ns)
        self._check(self.lib.snd_pcm_start(self.pcm), "start")
        actual_tai_ns = time.clock_gettime_ns(CLOCK_TAI)

        offset = self.initial_frames * 4
        while offset < len(self.frames):
            chunk = self.frames[offset : offset + 4096 * 4]
            payload = ctypes.create_string_buffer(chunk)
            frame_count = len(chunk) // 4
            written = self.lib.snd_pcm_writei(self.pcm, payload, frame_count)
            if written < 0:
                self._check(self.lib.snd_pcm_recover(self.pcm, int(written), 1), "recover")
                continue
            if written == 0:
                raise RuntimeError("ALSA write made no progress")
            self._check(int(written), "write")
            offset += int(written) * 4
            if self.progress:
                delay = ctypes.c_long()
                self._check(self.lib.snd_pcm_delay(self.pcm, ctypes.byref(delay)), "delay")
                self.progress(max(0, offset // 4 - delay.value) / 48000)
        self._check(self.lib.snd_pcm_drain(self.pcm), "drain")
        return actual_tai_ns

    def close(self) -> None:
        if self.pcm:
            self.lib.snd_pcm_close(self.pcm)
            self.pcm = ctypes.c_void_p()


class PulseSampleSpec(ctypes.Structure):
    _fields_ = [("format", ctypes.c_int), ("rate", ctypes.c_uint32), ("channels", ctypes.c_uint8)]


class PulseBufferAttr(ctypes.Structure):
    _fields_ = [(field, ctypes.c_uint32) for field in ("maxlength", "tlength", "prebuf", "minreq", "fragsize")]


class PulsePlayer:
    progress = None
    def __init__(self, sink: str, pcm_path: Path) -> None:
        with wave.open(str(pcm_path), "rb") as source:
            if (source.getsampwidth(), source.getframerate(), source.getnchannels()) != (2, 48000, 2):
                raise RuntimeError("synchronized audio must be 48kHz stereo S16_LE PCM")
            self.frames = source.readframes(source.getnframes())
        if not self.frames:
            raise RuntimeError("synchronized audio is empty")
        self.lib = ctypes.CDLL("libpulse-simple.so.0")
        self.lib.pa_simple_new.argtypes = [
            ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_char_p,
            ctypes.POINTER(PulseSampleSpec), ctypes.c_void_p, ctypes.POINTER(PulseBufferAttr),
            ctypes.POINTER(ctypes.c_int),
        ]
        self.lib.pa_simple_new.restype = ctypes.c_void_p
        self.lib.pa_simple_write.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_int)]
        self.lib.pa_simple_drain.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_int)]
        self.lib.pa_simple_get_latency.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_int)]
        self.lib.pa_simple_get_latency.restype = ctypes.c_uint64
        self.lib.pa_simple_free.argtypes = [ctypes.c_void_p]
        error = ctypes.c_int()
        spec = PulseSampleSpec(3, 48000, 2)
        attrs = PulseBufferAttr(0xFFFFFFFF, 192000, 0, 3840, 0xFFFFFFFF)
        server = os.environ.get("PULSE_SERVER", "").encode() or None
        self.stream = self.lib.pa_simple_new(server, b"RoamerX Alerts", 1, sink.encode(),
                                             b"Synchronized alert", ctypes.byref(spec), None,
                                             ctypes.byref(attrs), ctypes.byref(error))
        if not self.stream:
            raise RuntimeError(f"PulseAudio open failed ({error.value})")
        try:
            # Activate A2DP before reporting readiness so connection setup is outside the start deadline.
            warmup = ctypes.create_string_buffer(priming_frames(144000))
            self._check(self.lib.pa_simple_write(self.stream, warmup, 576000, ctypes.byref(error)), error)
            latency = self.lib.pa_simple_get_latency(self.stream, ctypes.byref(error))
            self.latency_ms = latency / 1000 if latency != 0xFFFFFFFFFFFFFFFF else 0
        except Exception:
            self.close()
            raise

    @staticmethod
    def _check(result: int, error: ctypes.c_int):
        if result < 0:
            raise RuntimeError(f"PulseAudio playback failed ({error.value})")

    def play_at(self, target_tai_ns: int) -> int:
        error = ctypes.c_int()
        # Feed the same A2DP stream while awaiting the shared start deadline.
        silence = ctypes.create_string_buffer(priming_frames(960))
        while time.clock_gettime_ns(CLOCK_TAI) < target_tai_ns:
            self._check(self.lib.pa_simple_write(self.stream, silence, 3840, ctypes.byref(error)), error)
        actual = time.clock_gettime_ns(CLOCK_TAI)
        for offset in range(0, len(self.frames), 16384):
            chunk = self.frames[offset:offset + 16384]
            payload = ctypes.create_string_buffer(chunk)
            self._check(self.lib.pa_simple_write(self.stream, payload, len(chunk), ctypes.byref(error)), error)
            if self.progress:
                latency = self.lib.pa_simple_get_latency(self.stream, ctypes.byref(error))
                if error.value:
                    raise RuntimeError(f"PulseAudio latency failed ({error.value})")
                self.progress(max(0, (offset + len(chunk)) / 192000 - latency / 1_000_000))
        tail = ctypes.create_string_buffer(57600)
        self._check(self.lib.pa_simple_write(self.stream, tail, 57600, ctypes.byref(error)), error)
        self._check(self.lib.pa_simple_drain(self.stream, ctypes.byref(error)), error)
        return actual

    def close(self):
        if self.stream:
            self.lib.pa_simple_free(self.stream)
            self.stream = None


def run_outputs(outputs: list[dict], pcm_path: Path, *, progress_enabled: bool = False) -> int:
    players = {}
    errors = {}
    latency = {}
    starts = {}
    try:
        for output in outputs:
            name = output["name"]
            try:
                player = (PulsePlayer if output["backend"] == "pulse" else AlsaPlayer)(output["device"], pcm_path)
                if progress_enabled:
                    last_report = [0.0]
                    def report(seconds, name=name, last_report=last_report):
                        if time.monotonic() - last_report[0] >= 0.25:
                            print("PROGRESS " + json.dumps({"output": name, "played_seconds": seconds}), flush=True)
                            last_report[0] = time.monotonic()
                    player.progress = report
                players[name] = player
                latency[name] = max(0, float(output.get("latency_ms", 0)))
                if output["backend"] == "pulse":
                    latency[name] = min(3000, max(latency[name], player.latency_ms))
            except Exception as exc:
                errors[name] = str(exc)
        print("READY " + json.dumps({"outputs": list(players), "errors": errors,
                                     "latency_ms": latency, "tai_ns": time.clock_gettime_ns(CLOCK_TAI)}), flush=True)
        command = sys.stdin.readline().strip().split()
        if len(command) != 2 or command[0] != "START":
            raise RuntimeError("expected START <tai_ns>")
        target = int(command[1])

        def play(name, player):
            try:
                starts[name] = player.play_at(target - int(latency[name] * 1_000_000))
            except Exception as exc:
                errors[name] = str(exc)

        threads = [threading.Thread(target=play, args=(name, player)) for name, player in players.items()]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        successful = [name for name in starts if name not in errors]
        print("RESULT " + json.dumps({"outputs": successful, "errors": errors, "starts": starts,
                                      "latency_ms": latency}), flush=True)
        return 0 if successful else 1
    finally:
        for player in players.values():
            player.close()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--device")
    parser.add_argument("--outputs", type=json.loads)
    parser.add_argument("--file", required=True, type=Path)
    parser.add_argument("--progress", action="store_true")
    args = parser.parse_args()
    if args.outputs is not None:
        return run_outputs(args.outputs, args.file, progress_enabled=args.progress)
    if not args.device:
        parser.error("--device or --outputs is required")
    player = AlsaPlayer(args.device, args.file)
    try:
        print("READY", flush=True)
        command = sys.stdin.readline().strip().split()
        if len(command) != 2 or command[0] != "START":
            raise RuntimeError("expected START <tai_ns>")
        target_tai_ns = int(command[1])
        actual_tai_ns = player.play_at(target_tai_ns)
        print(f"STARTED {actual_tai_ns} DELTA_NS {actual_tai_ns - target_tai_ns}", flush=True)
        return 0
    finally:
        player.close()


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"ERROR {exc}", file=sys.stderr, flush=True)
        raise SystemExit(1)
