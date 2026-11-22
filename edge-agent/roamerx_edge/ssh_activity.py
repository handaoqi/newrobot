"""SSH activity collector, local reporter and MQTT bridge (Linux/systemd)."""

import argparse
import asyncio
from contextlib import suppress
from datetime import datetime, timedelta, timezone
import json
import ipaddress
import logging
import os
from pathlib import Path
import pwd
import re
import socket
import sqlite3
import struct
import subprocess
import sys
import uuid

if __package__:
    from .ssh_source import SOURCE_DIRECTORY, normalized_ip, process_sockets, program_from_environment, tcp_connections
else:
    # Isolated Bash reporters still need the root-owned installed helper.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from ssh_source import SOURCE_DIRECTORY, normalized_ip, process_sockets, program_from_environment, tcp_connections


LOGGER = logging.getLogger(__name__)
SOCKET_PATH = "/run/roamerx-ssh-activity/collector.sock"
DATA_PATH = "/home/dogrobot/runtime/nx-edge/data/ssh-activity/activity.sqlite3"


def now_iso():
    return datetime.now(timezone.utc).isoformat()


def local_request(message, path=SOCKET_PATH, timeout=2):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(timeout)
        client.connect(path)
        client.sendall(json.dumps(message, ensure_ascii=True).encode() + b"\n")
        with client.makefile("rb") as stream:
            return json.loads(stream.readline(4 * 1024 * 1024))


def login_properties(object_path):
    result = subprocess.run([
        "busctl", "--json=short", "call", "org.freedesktop.login1", object_path,
        "org.freedesktop.DBus.Properties", "GetAll", "s", "org.freedesktop.login1.Session",
    ], check=True, capture_output=True, text=True, timeout=3)
    return {key: value["data"] for key, value in json.loads(result.stdout)["data"][0].items()}


def process_environment(pid):
    try:
        return dict(part.split(b"=", 1) for part in Path(f"/proc/{pid}/environ").read_bytes().split(b"\0") if b"=" in part)
    except (OSError, ValueError):
        return {}


def ssh_address(leader):
    # Some NX kernels omit /proc/<pid>/task/<pid>/children entirely.
    connections = tcp_connections()
    for inode in process_sockets(leader):
        endpoints = connections.get(inode)
        if endpoints and endpoints[0][1] == 22:
            return endpoints[1]
    pending = [leader]
    visited = set()
    while pending and len(visited) < 256:
        pid = pending.pop()
        if pid in visited:
            continue
        visited.add(pid)
        connection = process_environment(pid).get(b"SSH_CONNECTION", b"").decode(errors="replace").split()
        if len(connection) == 4 and connection[1].isdigit():
            return connection[0], int(connection[1])
        try:
            pending.extend(int(child) for child in Path(f"/proc/{pid}/task/{pid}/children").read_text().split())
        except OSError:
            pass
    return "", None


def ssh_client_program(leader):
    pending = [leader]
    visited = set()
    while pending and len(visited) < 256:
        pid = pending.pop()
        if pid in visited:
            continue
        visited.add(pid)
        program = program_from_environment(process_environment(pid))
        if program:
            return program
        try:
            pending.extend(int(child) for child in Path(f"/proc/{pid}/task/{pid}/children").read_text().split())
        except OSError:
            pass
    return ""


def session_source(address, port, directory=Path(SOURCE_DIRECTORY)):
    unknown = {"source_ip": "", "source_port": None, "source_kind": "unknown", "client_program": ""}
    try:
        address = normalized_ip(address)
        if not ipaddress.ip_address(address).is_loopback:
            return {**unknown, "source_ip": address, "source_port": port, "source_kind": "direct"}
        metadata = json.loads((directory / f"{port}.json").read_text())
        if metadata["peer_ip"] == address and metadata["peer_port"] == port:
            return {key: metadata.get(key, unknown[key]) for key in unknown}
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return unknown


def scan_sessions(boot_id):
    result = subprocess.run([
        "busctl", "--json=short", "call", "org.freedesktop.login1", "/org/freedesktop/login1",
        "org.freedesktop.login1.Manager", "ListSessions",
    ], check=True, capture_output=True, text=True, timeout=3)
    sessions = []
    observed = now_iso()
    for login_id, _uid, username, _seat, object_path in json.loads(result.stdout)["data"][0]:
        properties = login_properties(object_path)
        leader = properties.get("Leader", 0)
        if properties.get("Service") != "sshd" or not properties.get("Remote"):
            continue
        try:
            if Path(f"/proc/{leader}/comm").read_text().strip() != "sshd":
                continue
        except OSError:
            continue
        address, port = ssh_address(leader)
        address = address or properties.get("RemoteHost", "")
        source = session_source(address, port)
        if not source["client_program"]:
            source["client_program"] = ssh_client_program(leader)
        sessions.append({
            "id": str(uuid.uuid5(uuid.UUID(boot_id), str(login_id))),
            "boot_id": boot_id, "login_id": str(login_id), "username": username,
            "client_ip": address, "client_port": port, **source,
            "tty": properties.get("TTY", ""),
            "started_at": datetime.fromtimestamp(properties["Timestamp"] / 1_000_000, timezone.utc).isoformat(),
            "last_seen_at": observed, "ended_at": None, "command_capture": "not_enabled",
        })
    return sessions


class ActivityStore:
    def __init__(self, path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS sessions (id TEXT PRIMARY KEY, body TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS events (
                seq INTEGER PRIMARY KEY AUTOINCREMENT, body TEXT NOT NULL, created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        """)
        self.db.execute("INSERT OR IGNORE INTO metadata VALUES ('spool_id', ?)", (str(uuid.uuid4()),))
        self.spool_id = self.db.execute("SELECT value FROM metadata WHERE key='spool_id'").fetchone()[0]
        self.db.commit()
        self.active = {}
        self.status = "unavailable"
        self.observed_at = None

    def event(self, data):
        self.db.execute("INSERT INTO events(body, created_at) VALUES (?, ?)", (json.dumps(data), now_iso()))

    def save_session(self, session):
        self.db.execute("INSERT OR REPLACE INTO sessions VALUES (?, ?)", (session["id"], json.dumps(session)))

    def update_sessions(self, sessions):
        observed = now_iso()
        previous = {row[0]: json.loads(row[1]) for row in self.db.execute("SELECT id, body FROM sessions")}
        active = {}
        with self.db:
            for session in sessions:
                old = previous.get(session["id"])
                if old:
                    session["command_capture"] = old["command_capture"]
                    for key in ("source_ip", "source_port", "client_program", "source_kind"):
                        if old.get(key) and (not session.get(key) or session.get(key) == "unknown"):
                            session[key] = old[key]
                active[session["id"]] = session
                self.save_session(session)
                if not old:
                    self.event({"type": "session", "session": session})
            for sid, old in previous.items():
                if sid not in active and not old.get("ended_at"):
                    old.update(ended_at=observed, last_seen_at=observed)
                    self.save_session(old)
                    self.event({"type": "session", "session": old})
            cutoff = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()
            self.db.execute("DELETE FROM events WHERE created_at < ?", (cutoff,))
            for sid, old in previous.items():
                if old.get("ended_at") and old["ended_at"] < cutoff:
                    self.db.execute("DELETE FROM sessions WHERE id=?", (sid,))
        self.active = active
        self.observed_at = observed
        self.status = "available"

    def report(self, session_id, command=None):
        session = self.active.get(session_id)
        if not session:
            return
        session["command_capture"] = "enabled"
        session["last_seen_at"] = now_iso()
        with self.db:
            self.save_session(session)
            if command is not None:
                self.event({
                    "type": "command", "session": session, "id": str(uuid.uuid4()),
                    "occurred_at": now_iso(), "text": command,
                })

    def snapshot(self, boot_id):
        rows = self.db.execute("SELECT seq, body FROM events ORDER BY seq LIMIT 100").fetchall()
        batch = []
        size = 0
        for row in rows:
            size += len(row[1].encode())
            if batch and size > 1024 * 1024:
                break
            batch.append(row)
        return {
            "status": self.status, "boot_id": boot_id, "spool_id": self.spool_id,
            "observed_at": self.observed_at or now_iso(),
            "sessions": list(self.active.values()),
            "events": [json.loads(row[1]) for row in batch],
            "cursor": batch[-1][0] if batch else 0,
        }

    def ack(self, spool_id, cursor):
        if spool_id == self.spool_id and isinstance(cursor, int) and cursor > 0:
            with self.db:
                self.db.execute("DELETE FROM events WHERE seq <= ?", (cursor,))


def peer_login(pid, boot_id):
    # logind's cgroup is inherited through sudo, nested shells and VS Code PTYs.
    cgroup = Path(f"/proc/{pid}/cgroup").read_text()
    match = re.search(r"/session-([^/]+)\.scope(?:/|$)", cgroup, re.MULTILINE)
    if not match:
        return None
    return str(uuid.uuid5(uuid.UUID(boot_id), match.group(1)))


async def serve_collector(path, data_path, reader_user):
    store = ActivityStore(data_path)
    boot_id = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    reader_uid = pwd.getpwnam(reader_user).pw_uid

    async def handle(reader, writer):
        try:
            pid, uid, _gid = struct.unpack("3i", writer.get_extra_info("socket").getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
            message = json.loads(await asyncio.wait_for(reader.readline(), timeout=2))
            action = message.get("action")
            if action in {"snapshot", "ack"}:
                if uid not in {0, reader_uid}:
                    raise PermissionError("Reader is not authorized")
                if action == "ack":
                    store.ack(message.get("spool_id"), message.get("cursor"))
                    response = {"ok": True}
                else:
                    response = store.snapshot(boot_id)
            elif action in {"register", "command"}:
                sid = peer_login(pid, boot_id)
                command = message.get("text") if action == "command" else None
                if command is not None and not isinstance(command, str):
                    raise ValueError("Invalid command")
                if sid and sid not in store.active:
                    # A new shell can execute its first command before the
                    # five-second inventory poll has discovered the login.
                    sessions = await asyncio.to_thread(scan_sessions, boot_id)
                    store.update_sessions(sessions)
                store.report(sid, command)
                response = {"ok": True}
            else:
                raise ValueError("Invalid action")
            writer.write(json.dumps(response).encode() + b"\n")
            await writer.drain()
        except (OSError, ValueError, KeyError, subprocess.SubprocessError, asyncio.TimeoutError):
            pass
        finally:
            writer.close()
            with suppress(OSError):
                await writer.wait_closed()

    async def poll():
        while True:
            try:
                sessions = await asyncio.to_thread(scan_sessions, boot_id)
                store.update_sessions(sessions)
            except (OSError, ValueError, KeyError, subprocess.SubprocessError):
                store.status = "unavailable"
                store.observed_at = now_iso()
                LOGGER.exception("SSH session scan failed")
            await asyncio.sleep(5)

    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).unlink(missing_ok=True)
    server = await asyncio.start_unix_server(handle, path, limit=2 * 1024 * 1024)
    os.chmod(path, 0o666)
    try:
        async with server:
            await poll()
    finally:
        store.db.close()
        Path(path).unlink(missing_ok=True)


class SshActivityBridge:
    def __init__(self, mqtt, config, path=SOCKET_PATH):
        self.mqtt = mqtt
        self.config = config
        self.path = path

    def poll(self):
        from .protocol import build_envelope

        if not self.mqtt.wait_connected(0):
            return
        try:
            payload = local_request({"action": "snapshot"}, self.path)
        except (OSError, ValueError):
            payload = {"status": "not_installed" if not Path(self.path).exists() else "unavailable",
                       "observed_at": now_iso(), "sessions": [], "events": []}
        # The collector retains events until the cloud commits and ACKs them.
        # Avoid copying command bodies into the generic, longer-lived outbox.
        message = build_envelope(
                message_type="ssh.activity", robot_id=self.config.robot.id,
                session_id=self.mqtt.session_id, sequence=0, payload=payload,
        )
        self.mqtt.client.publish(
            f"robots/{self.config.robot.id}/events/ssh", json.dumps(message), qos=1,
        )

    def acknowledge(self, payload):
        try:
            local_request({"action": "ack", **payload}, self.path)
        except (OSError, ValueError):
            LOGGER.warning("Could not acknowledge SSH activity batch")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["serve", "register", "command"])
    parser.add_argument("text", nargs="?")
    parser.add_argument("--socket", default=SOCKET_PATH)
    parser.add_argument("--data", default=DATA_PATH)
    parser.add_argument("--reader-user", default="dogrobot")
    args = parser.parse_args()
    if args.action == "serve":
        logging.basicConfig(level=logging.INFO)
        asyncio.run(serve_collector(args.socket, args.data, args.reader_user))
    else:
        try:
            local_request({"action": args.action, "text": args.text}, args.socket, timeout=0.2)
        except (OSError, ValueError):
            pass


if __name__ == "__main__":
    main()
