from __future__ import annotations

import tempfile
import time
import wave
from pathlib import Path

from .multi_audio import play_scheduled_outputs


def _temporary(owner):
    with tempfile.NamedTemporaryFile(prefix="narration-", suffix=".wav", dir=owner.cache_dir, delete=False) as file:
        return Path(file.name)


def prepare(owner, session):
    from .audio_commands import PlaybackSuperseded

    path = _temporary(owner)
    try:
        boundaries = []
        frames = 0
        with wave.open(str(path), "wb") as target:
            target.setparams((2, 2, 48000, 0, "NONE", "not compressed"))
            payload = session.command["payload"]
            for segment in payload.get("segments") or [{"audio_url": payload["audio_url"]}]:
                if session.cancel.is_set():
                    raise PlaybackSuperseded("interrupted while preparing narration")
                downloaded = owner._download_audio(segment["audio_url"])
                pcm = None
                try:
                    pcm = owner._prepare_sync_pcm(downloaded, session.cancel, alert_mode=False)
                    with wave.open(str(pcm), "rb") as source:
                        if (source.getnchannels(), source.getsampwidth(), source.getframerate()) != (2, 2, 48000):
                            raise ValueError("narration PCM format mismatch")
                        boundaries.append(frames)
                        frames += source.getnframes()
                        while True:
                            chunk = source.readframes(48000)
                            if not chunk:
                                break
                            target.writeframesraw(chunk)
                finally:
                    downloaded.unlink(missing_ok=True)
                    if pcm is not None:
                        pcm.unlink(missing_ok=True)
        session.pcm, session.boundaries = path, boundaries
    except BaseException:
        path.unlink(missing_ok=True)
        raise


def play(owner, session):
    from .audio_commands import PlaybackSuperseded

    payload = session.command["payload"]
    if session.pcm is None:
        prepare(owner, session)
    index = max((i for i, frame in enumerate(session.boundaries) if frame <= session.played_frame), default=0)
    offset = session.boundaries[index]
    owner.report(session.command["id"], "running", {"phase": "playing", "sentence_index": index}, "")
    remainder = _temporary(owner)
    try:
        with wave.open(str(session.pcm), "rb") as source, wave.open(str(remainder), "wb") as target:
            target.setparams(source.getparams())
            source.setpos(offset)
            while True:
                chunk = source.readframes(48000)
                if not chunk:
                    break
                target.writeframesraw(chunk)

        def progress(seconds):
            session.played_frame = offset + int(seconds * 48000)

        reconnect_deadline = None
        while True:
            if session.cancel.is_set():
                raise PlaybackSuperseded("narration interrupted")
            try:
                previous_frame = session.played_frame
                return play_scheduled_outputs(
                    owner, remainder, session.cancel, prepared_pcm=True,
                    output_targets=payload.get("output_targets"),
                    allow_single_fallback=bool(payload.get("allow_single_fallback", True)),
                    progress=progress, alert_mode=False,
                )
            except PlaybackSuperseded:
                raise
            except Exception:
                if reconnect_deadline is None or session.played_frame > previous_frame:
                    reconnect_deadline = time.monotonic() + 30
                if payload.get("output_targets") != ["3588_bluetooth"] or time.monotonic() >= reconnect_deadline:
                    raise
                # Rebuild from the last confirmed sentence, never from queued frames.
                if session.cancel.wait(min(2, max(0, reconnect_deadline - time.monotonic()))):
                    raise PlaybackSuperseded("narration interrupted during reconnect")
                index = max((i for i, frame in enumerate(session.boundaries) if frame <= session.played_frame), default=0)
                offset = session.boundaries[index]
                with wave.open(str(session.pcm), "rb") as source, wave.open(str(remainder), "wb") as target:
                    target.setparams(source.getparams())
                    source.setpos(offset)
                    target.writeframes(source.readframes(source.getnframes() - offset))
    finally:
        remainder.unlink(missing_ok=True)
