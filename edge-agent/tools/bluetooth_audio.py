#!/usr/bin/env python3
"""Control the RK3588 Bluetooth speaker through BlueZ and PulseAudio."""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path


AUDIO_SINK_UUID = "0000110b-0000-1000-8000-00805f9b34fb"
STATE_PATH = Path("/home/firefly/dogrobot-runtime/data/bluetooth/speaker.json")
ADDRESS = re.compile(r"^[0-9A-F]{2}(?::[0-9A-F]{2}){5}$")


def pulse(*args: str):
    environment = dict(os.environ)
    environment.setdefault("PULSE_SERVER", f"/run/user/{os.getuid()}/pulse/native")
    result = subprocess.run(["pactl", *args], env=environment, capture_output=True, text=True, timeout=5)
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or "PulseAudio command failed")
    return result.stdout


def speaker_sink(sinks: list, address: str) -> dict | None:
    token = address.replace(":", "_").upper()
    return next((sink for sink in sinks
                 if token and token in sink.get("name", "").upper()
                 and sink.get("properties", {}).get("bluetooth.protocol", "a2dp_sink") == "a2dp_sink"
                 and sink.get("name", "").startswith("bluez_sink.")), None)


def sink_snapshot(sink: dict | None, address: str, name: str) -> dict:
    if not sink:
        return {"online": False, "address": address, "device": name, "volume_percent": None,
                "muted": False, "sink": None, "latency_ms": None}
    channel = next(iter((sink.get("volume") or {}).values()), {})
    return {
        "online": True, "address": address, "device": name, "sink": sink["name"],
        "sink_index": sink.get("index"),
        "codec": sink.get("properties", {}).get("bluetooth.codec", ""),
        "sample_specification": sink.get("sample_specification", ""),
        "sink_state": sink.get("state", ""),
        "volume_percent": max(0, min(100, round(channel.get("value", 0) * 100 / 65536))),
        "muted": bool(sink.get("mute")),
        "latency_ms": max(0, float((sink.get("latency") or {}).get("actual", 0)) / 1000),
    }


class BluetoothAudio:
    def __init__(self, state_path: Path = STATE_PATH):
        import dbus
        from dbus.mainloop.glib import DBusGMainLoop
        from gi.repository import GLib

        DBusGMainLoop(set_as_default=True)
        self.dbus, self.glib = dbus, GLib
        self.bus = dbus.SystemBus()
        self.manager = dbus.Interface(self.bus.get_object("org.bluez", "/"),
                                      "org.freedesktop.DBus.ObjectManager")
        self.state_path = state_path

    def objects(self):
        return self.manager.GetManagedObjects(timeout=5)

    def interface(self, path: str, name: str):
        return self.dbus.Interface(self.bus.get_object("org.bluez", path), name)

    def saved(self) -> dict:
        try:
            value = json.loads(self.state_path.read_text())
            return value if isinstance(value, dict) else {}
        except (OSError, ValueError):
            return {}

    def save(self, address: str, name: str, *, auto_connect: bool = True, volume: int | None = None):
        previous = self.saved()
        value = previous if previous.get("selected_address") == address else {}
        value.update(selected_address=address, selected_name=name, auto_connect=auto_connect)
        value.pop("reconnect_retry", None)
        if volume is not None:
            value["volume_percent"] = volume
        self._write_saved(value)

    def _write_saved(self, value: dict):
        self.state_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with tempfile.NamedTemporaryFile(mode="w", dir=self.state_path.parent, delete=False) as output:
            json.dump(value, output)
            temporary = output.name
        os.replace(temporary, self.state_path)

    def status(self) -> dict:
        objects = self.objects()
        adapter = next((props["org.bluez.Adapter1"] for props in objects.values()
                        if "org.bluez.Adapter1" in props), None)
        devices = []
        for path, interfaces in objects.items():
            props = interfaces.get("org.bluez.Device1")
            if not props:
                continue
            uuids = [str(value).lower() for value in props.get("UUIDs", [])]
            audio = AUDIO_SINK_UUID in uuids or int(props.get("Class", 0)) & 0x1F00 == 0x0400
            if not audio:
                continue
            devices.append({
                "address": str(props.get("Address", "")),
                "name": str(props.get("Name") or props.get("Alias") or props.get("Address", "")),
                "paired": bool(props.get("Paired")), "trusted": bool(props.get("Trusted")),
                "connected": bool(props.get("Connected")),
                "rssi": int(props["RSSI"]) if "RSSI" in props else None,
            })
        devices.sort(key=lambda item: (not item["connected"], not item["paired"], item["name"]))
        saved = self.saved()
        selected = str(saved.get("selected_address") or "")
        if not selected:
            selected = next((device["address"] for device in devices if device["connected"]), "")
        selected_device = next((device for device in devices if device["address"] == selected), {})
        name = selected_device.get("name") or saved.get("selected_name") or "3588 Bluetooth Audio"
        error = ""
        try:
            sink = speaker_sink(json.loads(pulse("--format=json", "list", "sinks")), selected)
        except (RuntimeError, ValueError) as exc:
            sink, error = None, str(exc)
        return {
            "available": adapter is not None, "powered": bool(adapter and adapter.get("Powered")),
            "adapter_address": str(adapter.get("Address", "")) if adapter else "",
            "selected_address": selected, "auto_connect": bool(selected) and saved.get("auto_connect", True),
            "devices": devices[:100], "error": error,
            "speaker": sink_snapshot(sink, selected, name),
        }

    def adapter(self):
        path = next((str(path) for path, props in self.objects().items() if "org.bluez.Adapter1" in props), "")
        if not path:
            raise RuntimeError("Bluetooth controller is unavailable")
        properties = self.interface(path, "org.freedesktop.DBus.Properties")
        properties.Set("org.bluez.Adapter1", "Powered", self.dbus.Boolean(True), timeout=10)
        return path, self.interface(path, "org.bluez.Adapter1")

    def scan(self, seconds: float = 6) -> dict:
        if any(interfaces.get("org.bluez.MediaTransport1", {}).get("State") == "active"
               for interfaces in self.objects().values()):
            raise RuntimeError("Stop Bluetooth playback before starting a discovery scan")
        _path, adapter = self.adapter()
        adapter.SetDiscoveryFilter({"Transport": "bredr"}, timeout=5)
        adapter.StartDiscovery(timeout=5)
        try:
            time.sleep(seconds)
            return self.status()
        finally:
            adapter.StopDiscovery(timeout=5)

    def _await(self, method, *args, timeout: int = 25):
        loop = self.glib.MainLoop()
        errors = []
        expired = []

        def failed(error):
            errors.append(str(error))
            loop.quit()

        def deadline():
            expired.append(True)
            failed("Bluetooth operation timed out")
            return False

        timer = self.glib.timeout_add_seconds(timeout, deadline)
        try:
            method(*args, reply_handler=lambda *_: loop.quit(), error_handler=failed, timeout=timeout)
            loop.run()
        finally:
            if not expired:
                self.glib.source_remove(timer)
        if errors:
            raise RuntimeError(errors[0])

    def connect(self, address: str, *, timeout: int = 20) -> dict:
        import dbus.service

        path, adapter = self.adapter()
        device_path = f"{path}/dev_{address.replace(':', '_')}"
        discovery = False
        agent = None
        agent_manager = self.interface("/org/bluez", "org.bluez.AgentManager1")
        try:
            if device_path not in self.objects():
                adapter.StartDiscovery(timeout=5)
                discovery = True
                deadline = time.monotonic() + 10
                while device_path not in self.objects() and time.monotonic() < deadline:
                    time.sleep(0.25)
            if device_path not in self.objects():
                raise RuntimeError("Selected speaker was not found; enable its pairing mode")

            class Agent(dbus.service.Object):
                @dbus.service.method("org.bluez.Agent1", in_signature="o", out_signature="s")
                def RequestPinCode(self, _device):
                    raise dbus.exceptions.DBusException("PIN pairing requires a local pairing agent",
                                                       name="org.bluez.Error.Rejected")

                @dbus.service.method("org.bluez.Agent1", in_signature="ou", out_signature="")
                def RequestConfirmation(self, device, _passkey):
                    if str(device) != device_path:
                        raise dbus.exceptions.DBusException(name="org.bluez.Error.Rejected")

                @dbus.service.method("org.bluez.Agent1", in_signature="o", out_signature="")
                def RequestAuthorization(self, device):
                    if str(device) != device_path:
                        raise dbus.exceptions.DBusException(name="org.bluez.Error.Rejected")

                @dbus.service.method("org.bluez.Agent1", in_signature="os", out_signature="")
                def AuthorizeService(self, device, uuid):
                    if str(device) != device_path or str(uuid)[4:8] not in {"110b", "110c", "110e", "111e"}:
                        raise dbus.exceptions.DBusException(name="org.bluez.Error.Rejected")

                @dbus.service.method("org.bluez.Agent1", in_signature="", out_signature="")
                def Cancel(self):
                    pass

                @dbus.service.method("org.bluez.Agent1", in_signature="", out_signature="")
                def Release(self):
                    pass

            agent_path = "/com/roamerx/BluetoothAudioAgent"
            agent = Agent(self.bus, agent_path)
            agent_manager.RegisterAgent(agent_path, "NoInputNoOutput", timeout=5)
            device = self.interface(device_path, "org.bluez.Device1")
            properties = self.interface(device_path, "org.freedesktop.DBus.Properties")
            if not properties.Get("org.bluez.Device1", "Paired"):
                self._await(device.Pair)
            properties.Set("org.bluez.Device1", "Trusted", self.dbus.Boolean(True))
            try:
                self._await(device.ConnectProfile, AUDIO_SINK_UUID, timeout=timeout)
            except RuntimeError as exc:
                if "AlreadyConnected" not in str(exc):
                    raise
            name = str(properties.Get("org.bluez.Device1", "Alias"))
            deadline = time.monotonic() + 7
            while time.monotonic() < deadline:
                sink = speaker_sink(json.loads(pulse("--format=json", "list", "sinks")), address)
                if sink:
                    self._restore_speech_codec(sink_snapshot(sink, address, name))
                    sink = speaker_sink(json.loads(pulse("--format=json", "list", "sinks")), address)
                    if sink is None:
                        time.sleep(0.25)
                        continue
                    pulse("set-default-sink", sink["name"])
                    saved = self.saved()
                    if saved.get("selected_address") == address and isinstance(saved.get("volume_percent"), int):
                        pulse("set-sink-volume", sink["name"], f"{max(0, min(100, saved['volume_percent']))}%")
                    self.save(address, name)
                    return self.status()
                time.sleep(0.25)
            raise RuntimeError("Speaker connected, but its A2DP audio output is unavailable")
        finally:
            if discovery:
                adapter.StopDiscovery(timeout=5)
            if agent is not None:
                try:
                    agent_manager.UnregisterAgent(agent_path, timeout=5)
                except dbus.exceptions.DBusException:
                    pass
                finally:
                    agent.remove_from_connection()

    def disconnect(self, address: str) -> dict:
        snapshot = self.status()
        if address == snapshot["selected_address"]:
            self.save(address, snapshot["speaker"]["device"], auto_connect=False)
        path, _adapter = self.adapter()
        self._await(self.interface(f"{path}/dev_{address.replace(':', '_')}", "org.bluez.Device1").Disconnect,
                    timeout=10)
        return self.status()

    def reconnect(self) -> dict:
        saved = self.saved()
        address = str(saved.get("selected_address") or "").upper()
        if not ADDRESS.fullmatch(address) or not saved.get("auto_connect", True):
            return {"reconnect": "paused"}
        snapshot = self.status()
        if snapshot["speaker"]["online"]:
            if self._restore_speech_codec(snapshot["speaker"]):
                snapshot = self.status()
            self._restore_session_volume(snapshot["speaker"], saved)
            if "reconnect_retry" in saved:
                saved.pop("reconnect_retry")
                self._write_saved(saved)
            return {"reconnect": "connected", "address": address}
        retry = saved.get("reconnect_retry")
        retry = retry if isinstance(retry, dict) else {}
        try:
            remaining = float(retry.get("not_before_unix", 0)) - time.time()
            failures = max(0, min(10, int(retry.get("failures", 0))))
        except (TypeError, ValueError, OverflowError):
            remaining, failures = 0, 0
        # Bound persisted deadlines so a clock adjustment cannot disable reconnect forever.
        if 0 < remaining <= 60:
            return {"reconnect": "backoff", "retry_after_seconds": max(1, int(remaining + 0.999))}
        try:
            return self.connect(address, timeout=6)
        except Exception:
            failures += 1
            delay = min(60, 8 * 2 ** min(failures - 1, 3))
            saved["reconnect_retry"] = {"failures": failures, "not_before_unix": time.time() + delay}
            self._write_saved(saved)
            raise

    @staticmethod
    def _restore_speech_codec(speaker: dict) -> bool:
        # Restore the tested speech profile without renegotiating a running stream.
        if not str(speaker.get("codec", "")).startswith("sbc_xq") or speaker.get("sink_state") == "RUNNING":
            return False
        address = str(speaker.get("address", "")).upper()
        if not ADDRESS.fullmatch(address):
            raise RuntimeError("Invalid Bluetooth speaker address")
        path = f"/card/bluez_card.{address.replace(':', '_')}/bluez"
        pulse("send-message", path, "switch-codec", json.dumps("sbc"))
        return True

    @staticmethod
    def _pulse_instance() -> str:
        result = subprocess.run(
            ["systemctl", "--user", "show", "pulseaudio.service", "-p", "MainPID", "--value"],
            capture_output=True, text=True, timeout=3,
        )
        pid = result.stdout.strip()
        if result.returncode or not pid.isdigit() or pid == "0":
            return ""
        return Path("/proc/sys/kernel/random/boot_id").read_text().strip() + ":" + pid

    def _restore_session_volume(self, speaker: dict, saved: dict):
        volume = saved.get("volume_percent")
        if not speaker.get("sink") or type(volume) is not int or not 0 <= volume <= 100:
            return
        instance = self._pulse_instance()
        if not instance:
            return
        session = f"{instance}:{speaker['sink']}:{speaker.get('sink_index')}"
        if saved.get("volume_session") == session:
            return
        pulse("set-sink-mute", speaker["sink"], "0")
        pulse("set-sink-volume", speaker["sink"], f"{volume}%")
        saved["volume_session"] = session
        self._write_saved(saved)

    def volume(self, value: int) -> dict:
        speaker = self.status()["speaker"]
        if not speaker["online"]:
            raise RuntimeError("Selected Bluetooth speaker is disconnected")
        pulse("set-sink-mute", speaker["sink"], "0")
        pulse("set-sink-volume", speaker["sink"], f"{value}%")
        self.save(speaker["address"], speaker["device"],
                  auto_connect=self.saved().get("auto_connect", True), volume=value)
        return self.status()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--action", choices=("status", "scan", "connect", "disconnect", "volume", "reconnect"), default="status")
    parser.add_argument("--address", default="")
    parser.add_argument("--volume", type=int)
    parser.add_argument("--state-path", type=Path, default=STATE_PATH)
    args = parser.parse_args()
    args.address = args.address.upper()
    if args.action in {"connect", "disconnect"} and not ADDRESS.fullmatch(args.address):
        parser.error("a valid Bluetooth address is required")
    if args.action == "volume" and (args.volume is None or not 0 <= args.volume <= 100):
        parser.error("volume must be between 0 and 100")
    controller = BluetoothAudio(args.state_path)
    if args.action == "status":
        result = controller.status()
    else:
        args.state_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with args.state_path.with_suffix(".lock").open("a") as lock:
            deadline = time.monotonic() + 15
            while True:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if args.action == "reconnect":
                        print(json.dumps({"reconnect": "busy"}), flush=True)
                        return 0
                    if time.monotonic() >= deadline:
                        raise RuntimeError("Another Bluetooth operation is in progress; retry shortly")
                    time.sleep(0.1)
            result = getattr(controller, args.action)(
                *([args.volume] if args.action == "volume" else [args.address] if args.address else [])
            )
    print(json.dumps(result, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), flush=True)
        raise SystemExit(1)
