from copy import deepcopy
import asyncio
from contextlib import suppress
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import pwd
import shlex
import sys
import subprocess
from unittest.mock import Mock, patch
import uuid
import unittest

import pytest

from roamerx_edge.ssh_activity import ActivityStore, SshActivityBridge, local_request, peer_login, scan_sessions, serve_collector, session_source, ssh_address


def session():
    now = datetime.now(timezone.utc).isoformat()
    return {"id": str(uuid.uuid4()), "boot_id": str(uuid.uuid4()), "login_id": "42",
            "username": "dogrobot", "client_ip": "::1", "client_port": 12345, "tty": "pts/1",
            "started_at": now, "last_seen_at": now, "ended_at": None, "command_capture": "not_enabled"}


def test_store_restart_disconnect_and_ack(tmp_path):
    path = str(tmp_path / "activity.db")
    store = ActivityStore(path)
    active = session()
    store.update_sessions([active])
    store.report(active["id"], "cd /tmp")
    snapshot = store.snapshot(active["boot_id"])
    assert snapshot["sessions"][0]["command_capture"] == "enabled"
    assert snapshot["events"][-1]["text"] == "cd /tmp"
    store.db.close()
    restored = ActivityStore(path)
    assert restored.spool_id == snapshot["spool_id"]
    restored.update_sessions([])
    assert restored.snapshot(active["boot_id"])["events"][-1]["session"]["ended_at"]
    restored.ack("wrong-spool", snapshot["cursor"])
    assert len(restored.snapshot(active["boot_id"])["events"]) == 3
    restored.ack(snapshot["spool_id"], snapshot["cursor"])
    assert len(restored.snapshot(active["boot_id"])["events"]) == 1
    restored.db.close()


def test_same_session_after_restart_does_not_duplicate(tmp_path):
    store = ActivityStore(str(tmp_path / "activity.db"))
    active = session()
    store.update_sessions([active])
    store.report(active["id"])
    store.update_sessions([deepcopy(active)])
    assert len(store.snapshot(active["boot_id"])["events"]) == 1
    assert store.active[active["id"]]["command_capture"] == "enabled"
    store.db.close()


def test_seven_day_local_cleanup(tmp_path):
    store = ActivityStore(str(tmp_path / "activity.db"))
    old = session()
    old["ended_at"] = (datetime.now(timezone.utc) - timedelta(days=8)).isoformat()
    store.save_session(old)
    store.event({"type": "command", "text": "old"})
    store.db.execute("UPDATE events SET created_at=?", (old["ended_at"],))
    store.db.commit()
    store.update_sessions([])
    assert not store.snapshot(old["boot_id"])["events"]
    assert not store.db.execute("SELECT * FROM sessions").fetchall()
    store.db.close()


def test_scan_excludes_console_and_disconnected_lingering_sessions():
    boot = str(uuid.uuid4())
    result = Mock(stdout=json.dumps({"data": [[["1", 1000, "alice", "", "/ssh"], ["2", 1000, "alice", "seat0", "/local"], ["3", 1001, "bob", "", "/closed"]]]}))
    with patch("roamerx_edge.ssh_activity.subprocess.run", return_value=result), patch("roamerx_edge.ssh_activity.login_properties") as properties, patch.object(Path, "read_text", side_effect=["sshd\n", FileNotFoundError()]), patch("roamerx_edge.ssh_activity.ssh_address", return_value=("192.0.2.1", 45678)), patch("roamerx_edge.ssh_activity.ssh_client_program", return_value=""):
        properties.side_effect = [
            {"Service": "sshd", "Remote": True, "Leader": 12, "Timestamp": 1_000_000},
            {"Service": "login", "Remote": False},
            {"Service": "sshd", "Remote": True, "Leader": 15, "Timestamp": 1_000_000},
        ]
        sessions = scan_sessions(boot)
    assert len(sessions) == 1
    assert sessions[0]["client_port"] == 45678
    assert sessions[0]["id"] == str(uuid.uuid5(uuid.UUID(boot), "1"))
    assert sessions[0]["source_ip"] == "192.0.2.1"
    assert sessions[0]["source_kind"] == "direct"


def test_source_mapping_checks_the_full_peer_and_preserves_history(tmp_path):
    metadata = {"peer_ip": "127.0.0.1", "peer_port": 12345, "source_ip": "2001:db8::8",
                "source_port": 6789, "client_program": "webterm", "source_kind": "webterm"}
    path = tmp_path / "12345.json"
    path.write_text(json.dumps(metadata))
    source = session_source("127.0.0.1", 12345, tmp_path)
    assert source["source_ip"] == "2001:db8::8"
    assert session_source("::1", 12345, tmp_path)["source_kind"] == "unknown"
    assert session_source("127.0.0.1", 12346, tmp_path)["source_kind"] == "unknown"
    store = ActivityStore(str(tmp_path / "activity.db"))
    active = {**session(), **source}
    store.update_sessions([active])
    path.unlink()
    without_mapping = {**active, **session_source("127.0.0.1", 12345, tmp_path)}
    store.update_sessions([without_mapping])
    assert store.active[active["id"]]["source_ip"] == "2001:db8::8"
    store.db.close()
    restored = ActivityStore(str(tmp_path / "activity.db"))
    restored.update_sessions([])
    ended = restored.snapshot(active["boot_id"])["events"][-1]["session"]
    assert ended["source_ip"] == "2001:db8::8"
    assert ended["ended_at"]
    restored.db.close()


def test_session_address_uses_its_accepted_socket_without_proc_children():
    sockets = {"accepted": (("127.0.0.1", 22), ("127.0.0.1", 45500)),
               "forwarded": (("127.0.0.1", 54321), ("192.0.2.99", 22))}
    with patch("roamerx_edge.ssh_activity.tcp_connections", return_value=sockets), patch(
        "roamerx_edge.ssh_activity.process_sockets", return_value={"accepted", "forwarded"},
    ), patch.object(Path, "read_text", side_effect=FileNotFoundError):
        assert ssh_address(123) == ("127.0.0.1", 45500)


@pytest.mark.parametrize("flags", [["-I"], ["-E", "-s"]])
def test_standalone_reporter_can_import_its_installed_neighbor(tmp_path, flags):
    reporter = Path(__file__).resolve().parents[1] / "roamerx_edge" / "ssh_activity.py"
    result = subprocess.run(
        [sys.executable, *flags, str(reporter), "register", "--socket", str(tmp_path / "absent.sock")],
        capture_output=True, text=True, timeout=5,
    )
    assert result.returncode == 0, result.stderr


def test_reporter_session_identity_comes_from_peer_cgroup():
    boot = str(uuid.uuid4())
    with patch.object(Path, "read_text", return_value="0::/user.slice/user-1000.slice/session-42.scope\n"):
        assert peer_login(123, boot) == str(uuid.uuid5(uuid.UUID(boot), "42"))


def test_bridge_retains_commands_in_collector_until_cloud_ack():
    mqtt = Mock(session_id=str(uuid.uuid4()))
    config = Mock()
    config.robot.id = "robot-a"
    bridge = SshActivityBridge(mqtt, config)
    payload = {"status": "available", "events": [], "cursor": 2}
    with patch("roamerx_edge.ssh_activity.local_request", return_value=payload) as request:
        bridge.poll()
        mqtt.client.publish.assert_called_once()
        assert json.loads(mqtt.client.publish.call_args.args[1])["payload"] == payload
        assert request.call_count == 1
        bridge.acknowledge({"cursor": 2, "spool_id": "spool"})
        assert request.call_args.args[0]["action"] == "ack"
    mqtt.publish.assert_not_called()


def test_interactive_hook_records_execution_without_history_or_program_input():
    hook = Path(__file__).resolve().parents[1] / "tools" / "ssh-activity.bash"
    script = "\n".join([
        f"source {shlex.quote(str(hook))}",
        "__rx_ssh_report() { printf 'RX:%s:%s\\n' \"$1\" \"${3-}\"; }",
        "HISTCONTROL=ignoreboth; HISTIGNORE='*'",
        " cd /tmp",
        "printf 'USER_OUTPUT\\n'",
        "read -r -s secret",
        "PASSWORD_SHOULD_NOT_BE_RECORDED",
        "false",
        "printf 'STATUS:%s\\n' \"$?\"",
        "exit",
        "",
    ])
    result = subprocess.run(["bash", "--noprofile", "--norc", "-i"], input=script, text=True, capture_output=True, timeout=10)
    assert "RX:command:cd /tmp" in result.stdout
    assert "RX:command:printf 'USER_OUTPUT" in result.stdout
    assert "PASSWORD_SHOULD_NOT_BE_RECORDED" not in result.stdout
    assert "STATUS:1" in result.stdout


@pytest.mark.parametrize("functrace", [False, True])
def test_hook_preserves_existing_debug_and_prompt_handlers(functrace):
    hook = Path(__file__).resolve().parents[1] / "tools" / "ssh-activity.bash"
    script = "\n".join([
        "set -T" if functrace else "set +T",
        "trap 'printf \"OLD_DEBUG:%s\\n\" \"$BASH_COMMAND\"' DEBUG",
        "PROMPT_COMMAND='printf OLD_PROMPT'",
        f"source {shlex.quote(str(hook))}",
        "__rx_ssh_report() { printf 'RX:%s:%s\\n' \"$1\" \"${3-}\"; }",
        "echo USER_COMMAND",
        "exit", "",
    ])
    result = subprocess.run(["bash", "--noprofile", "--norc", "-i"], input=script, text=True, capture_output=True, timeout=10)
    assert "OLD_DEBUG:echo USER_COMMAND" in result.stdout
    assert "OLD_PROMPT" in result.stdout
    assert "RX:command:echo USER_COMMAND" in result.stdout


class CollectorTransportTests(unittest.IsolatedAsyncioTestCase):
    async def test_socket_reports_first_command_and_cloud_ack(self):
        import tempfile

        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / "collector.sock")
            data_path = str(Path(directory) / "activity.db")
            active = session()
            scans = [[], [active]]
            with patch("roamerx_edge.ssh_activity.scan_sessions", side_effect=lambda _boot: scans.pop(0) if scans else [active]), patch("roamerx_edge.ssh_activity.peer_login", return_value=active["id"]):
                task = asyncio.create_task(serve_collector(path, data_path, pwd.getpwuid(os.getuid()).pw_name))
                try:
                    for _ in range(100):
                        if Path(path).exists():
                            break
                        await asyncio.sleep(0.01)
                    reply = await asyncio.to_thread(local_request, {"action": "command", "text": "cd /tmp"}, path)
                    self.assertTrue(reply["ok"])
                    snapshot = await asyncio.to_thread(local_request, {"action": "snapshot"}, path)
                    self.assertEqual(snapshot["sessions"][0]["id"], active["id"])
                    self.assertEqual(snapshot["events"][-1]["text"], "cd /tmp")
                    await asyncio.to_thread(local_request, {
                        "action": "ack", "cursor": snapshot["cursor"], "spool_id": snapshot["spool_id"],
                    }, path)
                    acknowledged = await asyncio.to_thread(local_request, {"action": "snapshot"}, path)
                    self.assertEqual(acknowledged["events"], [])
                finally:
                    task.cancel()
                    with suppress(asyncio.CancelledError):
                        await task
