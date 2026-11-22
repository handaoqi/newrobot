import asyncio
from contextlib import suppress
import json
import os
import pwd
from pathlib import Path
import socket
import shlex
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import pytest

from roamerx_edge import ssh_source as source


class SourceProtocolTests(unittest.IsolatedAsyncioTestCase):
    async def test_ipv4_ipv6_and_unknown_round_trip_without_eating_ssh_bytes(self):
        for address in ("192.0.2.8", "2001:db8::8", ""):
            metadata = {"source_ip": address, "source_port": 32123,
                        "source_kind": "webterm", "client_program": "webterm"}
            reader = asyncio.StreamReader()
            payload = source.proxy_header(metadata) + b"SSH-2.0-Client\r\n"
            for byte in payload:
                reader.feed_data(bytes([byte]))
            result = await source.read_proxy_header(reader)
            self.assertEqual(result["source_ip"], address)
            self.assertEqual(result["client_program"], "webterm")
            self.assertEqual(await reader.readexactly(16), b"SSH-2.0-Client\r\n")

    async def test_rejects_invalid_headers_and_truncated_metadata(self):
        payloads = [b"X" * 16, source.SIGNATURE + struct.pack("!BBH", 0x21, 0, 4097),
                    source.SIGNATURE + struct.pack("!BBH", 0x21, 0, 4) + b"\xe0\x00\x03x"]
        for payload in payloads:
            reader = asyncio.StreamReader()
            reader.feed_data(payload)
            reader.feed_eof()
            with self.assertRaises(ValueError):
                await source.read_proxy_header(reader)

    async def test_identifies_only_explicit_program_markers(self):
        self.assertEqual(source.program_from_banner("SSH-2.0-MobaXterm_25"), "MobaXterm")
        self.assertEqual(source.program_from_banner("SSH-2.0-OpenSSH_9.6"), "")
        self.assertEqual(source.program_from_banner("SSH-2.0-PuTTY_Release_0.83"), "")
        self.assertEqual(source.program_from_environment({b"TERM_PROGRAM": b"vscode"}), "VS Code")


class SourceRelayTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.directory = Path(self.temporary.name)
        self.seen = asyncio.Queue()
        self.tasks = set()

        async def fake_ssh(reader, writer):
            task = asyncio.current_task()
            self.tasks.add(task)
            try:
                writer.write(b"SSH-2.0-TestServer\r\n")
                await writer.drain()
                line = await reader.readline()
                port = writer.get_extra_info("peername")[1]
                metadata = json.loads((self.directory / f"{port}.json").read_text())
                await self.seen.put((line, metadata))
                while data := await reader.read(65536):
                    writer.write(data)
                    await writer.drain()
            finally:
                writer.close()
                self.tasks.discard(task)

        self.ssh = await asyncio.start_server(fake_ssh, "127.0.0.1", 0)
        self.ssh_port = self.ssh.sockets[0].getsockname()[1]
        self.edge = await asyncio.start_server(
            lambda reader, writer: source.edge_connection(reader, writer, self.directory, self.ssh_port), "127.0.0.1", 0,
        )
        self.edge_port = self.edge.sockets[0].getsockname()[1]
        self.servers = [self.ssh, self.edge]

    async def asyncTearDown(self):
        for server in self.servers:
            server.close()
            await server.wait_closed()
        for task in list(self.tasks):
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        for _ in range(20):
            if not list(self.directory.glob("*.json")):
                break
            await asyncio.sleep(0.01)
        self.temporary.cleanup()

    async def test_concurrent_connections_keep_distinct_sources_and_cleanup(self):
        async def connect(number):
            reader, writer = await asyncio.open_connection("127.0.0.1", self.edge_port)
            writer.write(source.proxy_header({"source_ip": f"192.0.2.{number}", "source_port": 10000 + number,
                                               "source_kind": "direct"}))
            self.assertEqual(await reader.readline(), b"SSH-2.0-TestServer\r\n")
            writer.write(f"SSH-2.0-MobaXterm_{number}\r\n".encode())
            await writer.drain()
            return reader, writer

        pairs = await asyncio.gather(*(connect(number) for number in range(1, 5)))
        records = [await asyncio.wait_for(self.seen.get(), 2) for _ in pairs]
        for line, metadata in records:
            number = int(line.decode().strip().rsplit("_", 1)[1])
            self.assertEqual(metadata["source_ip"], f"192.0.2.{number}")
            self.assertEqual(metadata["source_port"], 10000 + number)
            self.assertEqual(metadata["client_program"], "MobaXterm")
        for reader, writer in pairs:
            writer.write(b"binary\x00payload\xff")
            await writer.drain()
            self.assertEqual(await reader.readexactly(15), b"binary\x00payload\xff")
            writer.close()
            await writer.wait_closed()
        for _ in range(50):
            if not list(self.directory.glob("*.json")):
                break
            await asyncio.sleep(0.01)
        self.assertEqual(list(self.directory.glob("*.json")), [])

    async def test_webterm_stdio_proxy_transmits_browser_origin_and_checks_uid(self):
        path = self.directory / "webterm.sock"
        routes = {9000: self.edge_port}
        unix = await asyncio.start_unix_server(
            lambda reader, writer: source.webterm_connection(reader, writer, routes, os.getuid()), path,
        )
        self.servers.append(unix)
        process = await asyncio.create_subprocess_exec(
            sys.executable, str(Path(source.__file__)), "proxy", "--socket", str(path), "--port", "9000",
            env={**os.environ, "ROAMERX_WEBTERM_SOURCE_IP": "2001:db8::42", "ROAMERX_WEBTERM_SOURCE_PORT": "54321"},
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        try:
            self.assertEqual(await process.stdout.readline(), b"SSH-2.0-TestServer\r\n")
            process.stdin.write(b"SSH-2.0-OpenSSH_TEST\r\n")
            await process.stdin.drain()
            _line, metadata = await asyncio.wait_for(self.seen.get(), 2)
            self.assertEqual(metadata["source_ip"], "2001:db8::42")
            self.assertEqual(metadata["source_port"], 54321)
            self.assertEqual(metadata["client_program"], "webterm")
            process.stdin.close()
            await asyncio.wait_for(process.wait(), 3)
            self.assertEqual(process.returncode, 0)
        finally:
            if process.returncode is None:
                process.kill()
                await process.wait()
        unix.close()
        await unix.wait_closed()
        path.unlink()
        rejected = await asyncio.start_unix_server(
            lambda reader, writer: source.webterm_connection(reader, writer, routes, os.getuid() + 1), path,
        )
        self.servers.append(rejected)
        reader, writer = await asyncio.open_unix_connection(path)
        self.assertEqual(await asyncio.wait_for(reader.read(), 2), b"")
        writer.close()
        await writer.wait_closed()


def test_jump_connection_uses_exact_socket_and_ssh_ancestry(tmp_path):
    for pid, name, parent in ((50, "ssh", 40), (40, "sshd", 30), (30, "sshd", 1), (60, "sshd", 1)):
        directory = tmp_path / str(pid)
        directory.mkdir()
        (directory / "comm").write_text(name)
        (directory / "stat").write_text(f"{pid} ({name}) S {parent} 0 0")
        (directory / "environ").write_bytes(b"")
    connections = {"1": (("127.0.0.1", 55555), ("127.0.0.1", 9000)),
                   "2": (("192.0.2.10", 22), ("198.51.100.42", 54321)),
                   "3": (("192.0.2.10", 22), ("198.51.100.99", 12345))}
    owners = {"50": {"1"}, "40": {"2"}, "30": {"2"}, "60": {"3"}, "1": set()}
    with patch.object(source, "tcp_connections", return_value=connections), patch.object(
        source, "process_sockets", side_effect=lambda pid, _proc: owners.get(str(pid), set()),
    ):
        metadata = source.jump_source(("127.0.0.1", 55555), ("127.0.0.1", 9000), tmp_path)
        assert metadata == {"source_ip": "198.51.100.42", "source_port": 54321, "source_kind": "jump"}
        assert source.jump_source(("127.0.0.1", 55556), ("127.0.0.1", 9000), tmp_path) is None


def test_proc_tcp_parser_reads_ipv4_and_ipv6(tmp_path):
    directory = tmp_path / "net"
    directory.mkdir()
    (directory / "tcp").write_text("header\n 0: 0100007F:D903 0100007F:2328 01 0:0 0:0 0 0 0 123 0\n")
    (directory / "tcp6").write_text("header\n 0: 00000000000000000000000001000000:D903 00000000000000000000000001000000:2328 01 0:0 0:0 0 0 0 456 0\n")
    connections = source.tcp_connections(tmp_path)
    assert connections["123"] == (("127.0.0.1", 55555), ("127.0.0.1", 9000))
    assert connections["456"] == (("::1", 55555), ("::1", 9000))


@pytest.mark.skipif(os.environ.get("RUN_SSH_SOURCE_INTEGRATION") != "1", reason="Requires passwordless sudo for an isolated sshd")
class RealSshSourceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await SourceRelayTests.asyncSetUp(self)
        self.processes = []
        self.patch = None
        try:
            username = pwd.getpwuid(os.getuid()).pw_name
            self.key = self.directory / "key"
            subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(self.key)], check=True)
            self.sshd_port = self.free_port()
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as route:
                route.connect(("192.0.2.1", 9))
                self.address = route.getsockname()[0]
            config = self.directory / "sshd_config"
            config.write_text("\n".join([
                f"Port {self.sshd_port}", f"ListenAddress {self.address}", f"HostKey {self.key}",
                f"AuthorizedKeysFile {self.key}.pub", f"PidFile {self.directory / 'sshd.pid'}",
                "StrictModes no", "PasswordAuthentication no", "KbdInteractiveAuthentication no",
                "UsePAM no", "AllowTcpForwarding yes", "LogLevel ERROR", f"AllowUsers {username}",
            ]) + "\n")
            self.sshd = await asyncio.create_subprocess_exec(
                "sudo", "-n", "/usr/sbin/sshd", "-D", "-e", "-f", str(config),
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            )
            self.processes.append(self.sshd)
            for _ in range(100):
                try:
                    reader, writer = await asyncio.open_connection(self.address, self.sshd_port)
                    await reader.readline()
                    writer.close()
                    await writer.wait_closed()
                    break
                except OSError:
                    if self.sshd.returncode is not None:
                        self.fail((await self.sshd.stderr.read()).decode())
                    await asyncio.sleep(0.05)
            else:
                self.fail("Isolated sshd did not start")
            self.ssh_options = ["ssh", "-p", str(self.sshd_port), "-i", str(self.key),
                                "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=no",
                                "-o", "UserKnownHostsFile=/dev/null", "-o", "ExitOnForwardFailure=yes"]
            self.destination = f"{username}@{self.address}"
            remote_port = self.free_port()
            await self.start_forward("reverse", ["-R", f"{remote_port}:127.0.0.1:{self.edge_port}"])

            def root_resolve(peer, destination):
                code = ("import json,sys;sys.path.insert(0,sys.argv[1]);"
                        "from roamerx_edge.ssh_source import jump_source;"
                        "print(json.dumps(jump_source(tuple(json.loads(sys.argv[2])),"
                        "tuple(json.loads(sys.argv[3])),ssh_port=int(sys.argv[4]))))")
                result = subprocess.run(
                    ["sudo", "-n", "python3", "-c", code, str(Path(source.__file__).parents[1]),
                     json.dumps(peer), json.dumps(destination), str(self.sshd_port)],
                    check=True, capture_output=True, text=True, timeout=5,
                )
                return json.loads(result.stdout)

            self.patch = patch.object(source, "jump_source", side_effect=root_resolve)
            self.patch.start()
            gateway = await asyncio.start_server(
                lambda reader, writer: source.cloud_connection(reader, writer, remote_port), "127.0.0.1", 0,
            )
            self.servers.append(gateway)
            self.gateway_port = gateway.sockets[0].getsockname()[1]
        except BaseException:
            await self.asyncTearDown()
            raise

    @staticmethod
    def free_port():
        with socket.socket() as bound:
            bound.bind(("127.0.0.1", 0))
            return bound.getsockname()[1]

    async def start_forward(self, name, forwarding):
        control = self.directory / name
        process = await asyncio.create_subprocess_exec(
            *self.ssh_options, "-M", "-S", str(control), "-N", *forwarding, self.destination,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        self.processes.append(process)
        for _ in range(100):
            if control.exists():
                return process
            if process.returncode is not None:
                self.fail((await process.stderr.read()).decode())
            await asyncio.sleep(0.05)
        self.fail("SSH forwarding did not start")

    async def asyncTearDown(self):
        for process in reversed(self.processes):
            if process is getattr(self, "sshd", None):
                pid_file = self.directory / "sshd.pid"
                if pid_file.exists():
                    pid = int(pid_file.read_text())
                    command = Path(f"/proc/{pid}/cmdline").read_bytes()
                    if str(self.directory / "sshd_config").encode() in command:
                        subprocess.run(["sudo", "-n", "kill", "-TERM", str(pid)], check=True)
            if process.returncode is None:
                if process is not getattr(self, "sshd", None):
                    process.terminate()
                try:
                    await asyncio.wait_for(process.wait(), 5)
                except asyncio.TimeoutError:
                    process.kill()
                    await process.wait()
            await asyncio.wait_for(process.communicate(), 5)
        if self.patch:
            self.patch.stop()
        await SourceRelayTests.asyncTearDown(self)

    async def check_origin(self):
        line, metadata = await asyncio.wait_for(self.seen.get(), 5)
        self.assertEqual(line, b"SSH-2.0-MobaXterm_TEST\r\n")
        self.assertEqual(metadata["source_ip"], self.address)
        self.assertTrue(metadata["source_port"])
        self.assertEqual(metadata["source_kind"], "jump")
        self.assertEqual(metadata["client_program"], "MobaXterm")

    async def test_real_reverse_tunnel_local_forward_proxyjump_and_interactive_jump(self):
        local_port = self.free_port()
        await self.start_forward("local", ["-L", f"{local_port}:127.0.0.1:{self.gateway_port}"])
        reader, writer = await asyncio.open_connection("127.0.0.1", local_port)
        writer.write(b"SSH-2.0-MobaXterm_TEST\r\n")
        await writer.drain()
        self.assertEqual(await asyncio.wait_for(reader.readline(), 5), b"SSH-2.0-TestServer\r\n")
        await self.check_origin()
        writer.close()
        await writer.wait_closed()

        proxy = await asyncio.create_subprocess_exec(
            *self.ssh_options, "-W", f"127.0.0.1:{self.gateway_port}", self.destination,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        self.processes.append(proxy)
        proxy.stdin.write(b"SSH-2.0-MobaXterm_TEST\r\n")
        await proxy.stdin.drain()
        self.assertEqual(await asyncio.wait_for(proxy.stdout.readline(), 5), b"SSH-2.0-TestServer\r\n")
        await self.check_origin()
        proxy.stdin.close()
        await asyncio.wait_for(proxy.wait(), 5)

        code = (f"import socket,sys;s=socket.create_connection(('127.0.0.1',{self.gateway_port}));"
                "s.sendall(b'SSH-2.0-MobaXterm_TEST\\r\\n');"
                "sys.stdout.buffer.write(s.recv(100));sys.stdout.buffer.flush();sys.stdin.buffer.read(1)")
        interactive = await asyncio.create_subprocess_exec(
            *self.ssh_options, "-T", self.destination, shlex.join(["python3", "-c", code]),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        self.processes.append(interactive)
        self.assertEqual(await asyncio.wait_for(interactive.stdout.readline(), 5), b"SSH-2.0-TestServer\r\n")
        await self.check_origin()
        interactive.stdin.close()
        await asyncio.wait_for(interactive.wait(), 5)
