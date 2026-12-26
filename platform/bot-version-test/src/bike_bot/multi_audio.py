from __future__ import annotations

import json
import logging
import shlex
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path


LOGGER = logging.getLogger(__name__)
OUTPUT_NAMES = ("nx", "3588", "3588_bluetooth")


def _text(value) -> str:
    return value.decode("utf-8", errors="replace") if isinstance(value, bytes) else str(value or "")


def _message(line: str, prefix: str) -> dict:
    if not line.startswith(prefix + " "):
        raise RuntimeError(line or "audio player did not report readiness")
    result = json.loads(line[len(prefix) + 1:])
    if not isinstance(result, dict):
        raise RuntimeError("invalid audio player response")
    return result


def play_scheduled_outputs(owner, local_path: Path, cancel_event: threading.Event, *, allow_single_fallback: bool):
    from .audio_commands import PlaybackOutcome, PlaybackSuperseded

    config = owner.config.audio_playback
    unavailable = {}
    local_outputs = []
    remote_outputs = []
    client = None
    local_process = None
    remote_streams = None
    lease = None
    pcm_path = None
    suspended_sink = ""
    temporary = []
    token = uuid.uuid4().hex
    root = config.remote_temp_dir.rstrip("/")
    remote_file, remote_helper = f"{root}/roamerx-sync-{token}.wav", f"{root}/roamerx-sync-{token}.py"
    own_pidfile = f"{owner._remote_pidfile()}.{token}"
    active_pidfile = owner._remote_pidfile()

    def check_cancel():
        if cancel_event.is_set():
            raise PlaybackSuperseded("replaced during synchronized audio playback")

    try:
        check_cancel()
        try:
            device = owner._local_audio_endpoint()
            local_outputs.append({"name": "nx", "backend": "alsa", "device": device,
                                  "latency_ms": config.local_latency_compensation_ms})
        except Exception as exc:
            unavailable["nx"] = str(exc)
        try:
            client = owner._connect_remote()
        except Exception as exc:
            unavailable.update({"3588": str(exc), "3588_bluetooth": str(exc)})
        if client is not None:
            try:
                device, suspended_sink = owner._remote_audio_endpoints(client)
                remote_outputs.append({"name": "3588", "backend": "alsa", "device": device,
                                       "latency_ms": config.remote_latency_compensation_ms})
            except Exception as exc:
                unavailable["3588"] = str(exc)
            try:
                helper = shlex.quote(config.bluetooth_helper)
                snapshot = json.loads(owner._remote_command(client, f"python3 {helper} --action status"))
                speaker = snapshot.get("speaker") or {}
                if not speaker.get("online") or not str(speaker.get("sink", "")).startswith("bluez_sink."):
                    raise RuntimeError("Selected Bluetooth speaker is disconnected")
                remote_outputs.append({"name": "3588_bluetooth", "backend": "pulse", "device": speaker["sink"],
                                       "latency_ms": config.bluetooth_latency_compensation_ms})
            except Exception as exc:
                unavailable["3588_bluetooth"] = str(exc)
            if local_outputs and remote_outputs and config.sync_enabled:
                try:
                    owner._assert_synchronized_clocks(client)
                except Exception as exc:
                    unavailable.update({output["name"]: str(exc) for output in remote_outputs})
                    remote_outputs = []
        check_cancel()
        if not local_outputs and not remote_outputs:
            raise RuntimeError(owner._format_unavailable_outputs(unavailable))
        if unavailable and not allow_single_fallback:
            raise RuntimeError(owner._format_unavailable_outputs(unavailable))
        if local_outputs:
            try:
                lease = owner._acquire_nx_audio_lease(cancel_event)
            except PlaybackSuperseded:
                raise
            except Exception as exc:
                unavailable["nx"] = str(exc)
                local_outputs = []
                if not remote_outputs or not allow_single_fallback:
                    raise
        pcm_path = owner._prepare_sync_pcm(local_path, cancel_event)
        helper_path = Path(__file__).with_name("sync_audio_player.py")
        groups = {}
        if remote_outputs:
            sftp = client.open_sftp()
            try:
                for source, target, mode in ((pcm_path, remote_file, 0o600), (helper_path, remote_helper, 0o700)):
                    temporary.append(target)
                    sftp.put(str(source), target)
                    sftp.chmod(target, mode)
            finally:
                sftp.close()
            if suspended_sink and any(output["name"] == "3588" for output in remote_outputs):
                owner._remote_command(client, owner._pulse_command(f"pactl suspend-sink {shlex.quote(suspended_sink)} 1"))
            command = (
                f"echo $$ > {shlex.quote(own_pidfile)}; echo $$ > {shlex.quote(active_pidfile)}; "
                f"exec python3 {shlex.quote(remote_helper)} --file {shlex.quote(remote_file)} "
                f"--outputs {shlex.quote(json.dumps(remote_outputs))}"
            )
            remote_streams = client.exec_command(
                owner._pulse_command(f"setsid --wait sh -c {shlex.quote(command)}"), timeout=130,
            )
            groups["remote"] = {"stdin": remote_streams[0], "stdout": remote_streams[1],
                                "stderr": remote_streams[2], "outputs": remote_outputs}
        if local_outputs:
            local_process = subprocess.Popen(
                [sys.executable, str(helper_path), "--file", str(pcm_path), "--outputs", json.dumps(local_outputs)],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1,
            )
            owner._register_processes(cancel_event, [local_process])
            groups["local"] = {"stdin": local_process.stdin, "stdout": local_process.stdout,
                               "stderr": local_process.stderr, "outputs": local_outputs}

        def read_ready(group):
            try:
                group["ready"] = _message(_text(group["stdout"].readline()).strip(), "READY")
                group["received_at"] = time.monotonic()
            except Exception as exc:
                group["error"] = str(exc)
            finally:
                group["event"].set()

        for group in groups.values():
            group["event"] = threading.Event()
            threading.Thread(target=read_ready, args=(group,), daemon=True).start()
        deadline = time.monotonic() + max(4, config.sync_ready_timeout_seconds)
        while time.monotonic() < deadline and not all(group["event"].is_set() for group in groups.values()):
            if cancel_event.wait(0.02):
                check_cancel()
        ready_outputs = []
        for group in groups.values():
            ready = group.get("ready", {})
            expected = {output["name"] for output in group["outputs"]}
            group["active"] = [name for name in ready.get("outputs", []) if name in expected]
            ready_outputs.extend(group["active"])
            for name in expected - set(group["active"]):
                unavailable[name] = ready.get("errors", {}).get(name) or group.get("error") or "readiness timeout"
        if not ready_outputs or (unavailable and not allow_single_fallback):
            raise RuntimeError(owner._format_unavailable_outputs(unavailable))
        check_cancel()
        now = time.clock_gettime_ns(time.CLOCK_TAI)
        if "nx" not in ready_outputs and "remote" in groups:
            remote = groups["remote"]
            remote_now = remote.get("ready", {}).get("tai_ns")
            if isinstance(remote_now, int):
                now = remote_now + int((time.monotonic() - remote["received_at"]) * 1_000_000_000)
        max_latency = max((max(group.get("ready", {}).get("latency_ms", {}).values(), default=0)
                           for group in groups.values()), default=0)
        target = now + int(max(config.sync_lead_time_ms, max_latency + 100) * 1_000_000)
        for group in groups.values():
            if group["active"]:
                group_target = target
                if not config.sync_enabled and isinstance(group.get("ready", {}).get("tai_ns"), int):
                    group_target = group["ready"]["tai_ns"] + int(
                        (time.monotonic() - group["received_at"]) * 1_000_000_000
                    ) + int(max(config.sync_lead_time_ms, max_latency + 100) * 1_000_000)
                group["stdin"].write(f"START {group_target}\n")
                group["stdin"].flush()
        finish_deadline = time.monotonic() + 130
        while time.monotonic() < finish_deadline:
            local_done = not groups.get("local", {}).get("active") or local_process.poll() is not None
            remote_done = not groups.get("remote", {}).get("active") or remote_streams[1].channel.exit_status_ready()
            if local_done and remote_done:
                break
            if cancel_event.wait(0.05):
                check_cancel()
        else:
            raise RuntimeError("synchronized audio playback timed out")
        successful = []
        for group in groups.values():
            if not group["active"]:
                continue
            lines = _text(group["stdout"].read()).splitlines()
            try:
                result = _message(next((line for line in lines if line.startswith("RESULT ")), ""), "RESULT")
                reported = set(result.get("outputs", []))
                for name in group["active"]:
                    if name in reported:
                        successful.append(name)
                    else:
                        unavailable[name] = result.get("errors", {}).get(name) or "playback failed"
            except Exception as exc:
                error = _text(group["stderr"].read()).strip() or str(exc)
                unavailable.update({name: error for name in group["active"]})
        check_cancel()
        if not successful or (unavailable and not allow_single_fallback):
            raise RuntimeError(owner._format_unavailable_outputs(unavailable))
        successful = tuple(name for name in OUTPUT_NAMES if name in successful)
        mode = "multi" if len(successful) == 3 else "dual" if len(successful) == 2 else f"single_{successful[0]}"
        LOGGER.info("synchronized alert outputs=%s unavailable=%s", successful, unavailable)
        return PlaybackOutcome(f"scheduled-{mode}", mode, successful, unavailable)
    finally:
        if local_process is not None:
            owner._clear_processes(cancel_event, [local_process])
            if local_process.poll() is None:
                local_process.terminate()
                try:
                    local_process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    local_process.kill()
                    local_process.wait(timeout=2)
        if client is not None:
            try:
                cleanup = (
                    f"if [ -r {shlex.quote(own_pidfile)} ]; then pid=$(cat {shlex.quote(own_pidfile)}); "
                    "case $pid in ''|*[!0-9]*) ;; *) kill -TERM -- -\"$pid\" 2>/dev/null || true;; esac; "
                    f"if [ \"$(cat {shlex.quote(active_pidfile)} 2>/dev/null)\" = \"$pid\" ]; "
                    f"then rm -f {shlex.quote(active_pidfile)}; fi; fi; "
                    "rm -f " + " ".join(shlex.quote(path) for path in [*temporary, own_pidfile])
                )
                owner._remote_command(client, cleanup, check=False)
                if suspended_sink:
                    owner._remote_command(client, owner._pulse_command(
                        f"pactl suspend-sink {shlex.quote(suspended_sink)} 0"), check=False)
            except Exception:
                LOGGER.warning("failed to clean up synchronized audio session", exc_info=True)
            finally:
                client.close()
        if pcm_path is not None:
            pcm_path.unlink(missing_ok=True)
        if lease is not None:
            owner._release_nx_audio_lease(lease)
