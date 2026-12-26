"""Source-aware TCP relays around the existing OpenSSH reverse tunnel."""

import argparse
import asyncio
from contextlib import suppress
import ipaddress
import json
import logging
import os
from pathlib import Path
import socket
import struct
import sys
import threading
import uuid


LOGGER = logging.getLogger(__name__)
SIGNATURE = b"\r\n\r\n\0\r\nQUIT\n"
METADATA_TLV = 0xE0
SOURCE_DIRECTORY = "/run/roamerx-ssh-source/connections"
WEBTERM_SOCKET = "/run/roamerx-ssh-source/webterm.sock"


def normalized_ip(value):
    address = ipaddress.ip_address(value)
    return str(address.ipv4_mapped or address) if address.version == 6 else str(address)


def program_from_banner(banner):
    # OpenSSH and PuTTY engines are shared by multiple terminal applications.
    value = banner.lower()
    for marker, name in (("mobaxterm", "MobaXterm"), ("securecrt", "SecureCRT"),
                         ("xshell", "Xshell"), ("winscp", "WinSCP")):
        if marker in value:
            return name
    return ""


def program_from_environment(environment):
    value = environment.get(b"TERM_PROGRAM", b"").decode(errors="replace")
    return {"vscode": "VS Code", "mobaxterm": "MobaXterm", "iterm.app": "iTerm2",
            "apple_terminal": "Apple Terminal", "wezterm": "WezTerm"}.get(value.lower(), "")


def proxy_header(metadata):
    source = metadata.get("source_ip")
    if source:
        address = ipaddress.ip_address(source)
        family = 0x11 if address.version == 4 else 0x21
        destination = ipaddress.ip_address(metadata.get("destination_ip") or ("0.0.0.0" if address.version == 4 else "::"))
        if destination.version != address.version:
            destination = ipaddress.ip_address("0.0.0.0" if address.version == 4 else "::")
        addresses = address.packed + destination.packed + struct.pack(
            "!HH", metadata.get("source_port") or 0, metadata.get("destination_port") or 0,
        )
    else:
        family, addresses = 0, b""
    extra = json.dumps({key: metadata.get(key, "") for key in ("source_kind", "client_program")}).encode()
    body = addresses + struct.pack("!BH", METADATA_TLV, len(extra)) + extra
    return SIGNATURE + struct.pack("!BBH", 0x21, family, len(body)) + body


async def read_proxy_header(reader):
    header = await reader.readexactly(16)
    if header[:12] != SIGNATURE or header[12] != 0x21:
        raise ValueError("Expected a PROXY protocol v2 header")
    family, length = header[13], struct.unpack("!H", header[14:])[0]
    if length > 4096:
        raise ValueError("Source header is too large")
    body = await reader.readexactly(length)
    metadata = {"source_ip": "", "source_port": None, "source_kind": "unknown", "client_program": ""}
    size = {0: 0, 0x11: 12, 0x21: 36}.get(family)
    if size is None or len(body) < size:
        raise ValueError("Invalid source address family")
    if size:
        address_size = 4 if family == 0x11 else 16
        metadata["source_ip"] = normalized_ip(body[:address_size])
        metadata["source_port"] = struct.unpack("!H", body[address_size * 2:address_size * 2 + 2])[0] or None
    offset = size
    while offset < len(body):
        if offset + 3 > len(body):
            raise ValueError("Incomplete source metadata")
        kind, length = struct.unpack("!BH", body[offset:offset + 3])
        offset += 3
        if offset + length > len(body):
            raise ValueError("Incomplete source metadata")
        if kind == METADATA_TLV:
            extra = json.loads(body[offset:offset + length])
            if not isinstance(extra, dict):
                raise ValueError("Invalid source metadata")
            for key, maximum in (("client_program", 80), ("source_kind", 16)):
                if not isinstance(extra.get(key, ""), str):
                    raise ValueError("Invalid source metadata")
                metadata[key] = extra.get(key, "")[:maximum]
        offset += length
    return metadata


def tcp_connections(proc=Path("/proc")):
    connections = {}
    for name in ("tcp", "tcp6"):
        try:
            lines = (proc / "net" / name).read_text().splitlines()[1:]
        except OSError:
            continue

        def endpoint(value):
            address, port = value.split(":")
            packed = bytes.fromhex(address)
            packed = b"".join(packed[index:index + 4][::(-1 if sys.byteorder == "little" else 1)]
                              for index in range(0, len(packed), 4))
            return normalized_ip(packed), int(port, 16)

        for line in lines:
            fields = line.split()
            if fields[3] == "01":
                connections[fields[9]] = (endpoint(fields[1]), endpoint(fields[2]))
    return connections


def process_sockets(pid, proc=Path("/proc")):
    try:
        result = set()
        for fd in (proc / str(pid) / "fd").iterdir():
            with suppress(OSError):
                link = os.readlink(fd)
                if link.startswith("socket:["):
                    result.add(link[8:-1])
        return result
    except OSError:
        return set()


def jump_source(peer, destination, proc=Path("/proc"), ssh_port=22):
    """Resolve an exact loopback connection to its owning SSH transport."""
    connections = tcp_connections(proc)
    inode = next((key for key, endpoints in connections.items() if endpoints == (peer, destination)), None)
    if inode is None:
        return None
    pid = None
    for entry in proc.iterdir():
        if entry.name.isdigit() and inode in process_sockets(entry.name, proc):
            pid = int(entry.name)
            break
    seen = set()
    while pid and pid not in seen:
        seen.add(pid)
        directory = proc / str(pid)
        try:
            comm = (directory / "comm").read_text().strip()
            if comm.startswith("sshd"):
                for key in process_sockets(pid, proc):
                    endpoints = connections.get(key)
                    if endpoints and not ipaddress.ip_address(endpoints[1][0]).is_loopback:
                        # An sshd session owns the inherited inbound transport;
                        # other forwarding sockets must not be mistaken for it.
                        stat = (directory / "environ").read_bytes()
                        environment = dict(part.split(b"=", 1) for part in stat.split(b"\0") if b"=" in part)
                        connection = environment.get(b"SSH_CONNECTION", b"").decode().split()
                        if endpoints[0][1] == ssh_port or (len(connection) == 4 and endpoints[1] == (connection[0], int(connection[1]))):
                            return {"source_ip": endpoints[1][0], "source_port": endpoints[1][1], "source_kind": "jump"}
            pid = int((directory / "stat").read_text().rsplit(")", 1)[1].split()[1])
        except (OSError, ValueError):
            return None
    return None


async def relay(left_reader, left_writer, right_reader, right_writer, inspect=None):
    async def copy(reader, writer, callback=None):
        while data := await reader.read(65536):
            if callback:
                callback(data)
            writer.write(data)
            await writer.drain()
        if writer.can_write_eof():
            writer.write_eof()

    tasks = [asyncio.create_task(copy(left_reader, right_writer, inspect)),
             asyncio.create_task(copy(right_reader, left_writer))]
    try:
        await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        for writer in (left_writer, right_writer):
            writer.close()
            with suppress(OSError):
                await writer.wait_closed()


async def cloud_connection(reader, writer, tunnel_port, metadata=None):
    remote_writer = None
    try:
        if metadata is None:
            peer = writer.get_extra_info("peername")
            destination = writer.get_extra_info("sockname")
            peer = (normalized_ip(peer[0]), peer[1])
            destination = (normalized_ip(destination[0]), destination[1])
            metadata = {"source_ip": peer[0], "source_port": peer[1], "source_kind": "direct"}
            if ipaddress.ip_address(peer[0]).is_loopback:
                metadata = await asyncio.to_thread(jump_source, peer, destination) or {"source_kind": "unknown"}
            metadata.update(destination_ip=destination[0], destination_port=destination[1])
        remote_reader, remote_writer = await asyncio.open_connection("127.0.0.1", tunnel_port)
        remote_writer.write(proxy_header(metadata))
        await remote_writer.drain()
        await relay(reader, writer, remote_reader, remote_writer)
    except (OSError, ValueError, asyncio.IncompleteReadError):
        LOGGER.exception("SSH source forwarding failed")
    finally:
        for stream in (writer, remote_writer):
            if stream:
                stream.close()
                with suppress(OSError):
                    await stream.wait_closed()


async def webterm_connection(reader, writer, routes, allowed_uid):
    try:
        _pid, uid, _gid = struct.unpack("3i", writer.get_extra_info("socket").getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
        if uid != allowed_uid:
            raise PermissionError("Web terminal peer is not authorized")
        request = json.loads(await asyncio.wait_for(reader.readline(), 10))
        tunnel_port = routes[int(request["port"])]
        source = normalized_ip(request["source_ip"])
        port = request.get("source_port")
        if port is not None and (type(port) is not int or not 1 <= port <= 65535):
            raise ValueError("Invalid browser source port")
        await cloud_connection(reader, writer, tunnel_port, {
            "source_ip": source, "source_port": port, "source_kind": "webterm", "client_program": "webterm",
        })
    except (OSError, ValueError, KeyError, TypeError, asyncio.TimeoutError):
        LOGGER.exception("Web terminal source forwarding failed")
    finally:
        writer.close()
        with suppress(OSError):
            await writer.wait_closed()


async def edge_connection(reader, writer, directory=Path(SOURCE_DIRECTORY), ssh_port=22):
    path = None
    remote_writer = None
    identity = str(uuid.uuid4())
    try:
        metadata = await asyncio.wait_for(read_proxy_header(reader), 10)
        remote_reader, remote_writer = await asyncio.open_connection("127.0.0.1", ssh_port)
        peer = remote_writer.get_extra_info("sockname")
        metadata.update(peer_ip=normalized_ip(peer[0]), peer_port=peer[1], connection_id=identity)
        path = directory / f"{peer[1]}.json"

        def save():
            temporary = path.with_suffix(".tmp")
            temporary.write_text(json.dumps(metadata))
            temporary.replace(path)

        save()
        banner = bytearray()
        complete = False

        def inspect(data):
            nonlocal complete
            if complete or metadata.get("client_program"):
                return
            banner.extend(data[:8192 - len(banner)])
            for line in banner.splitlines(keepends=True):
                if line.endswith(b"\n") and line.startswith(b"SSH-"):
                    metadata["client_program"] = program_from_banner(line.decode(errors="replace"))
                    complete = True
                    save()
                    break
            if len(banner) >= 8192:
                complete = True

        await relay(reader, writer, remote_reader, remote_writer, inspect)
    except (OSError, ValueError, TypeError, asyncio.IncompleteReadError, asyncio.TimeoutError):
        LOGGER.exception("SSH source receiver failed")
    finally:
        for stream in (writer, remote_writer):
            if stream:
                stream.close()
                with suppress(OSError):
                    await stream.wait_closed()
        if path:
            with suppress(OSError, ValueError):
                if json.loads(path.read_text()).get("connection_id") == identity:
                    path.unlink()


async def serve_cloud(options):
    routes = {int(key): int(value) for key, value in json.loads(options.routes).items()}
    servers = []
    path = Path(options.socket)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.unlink(missing_ok=True)
    try:
        for port, tunnel in routes.items():
            async def connect(reader, writer, tunnel_port=tunnel):
                await cloud_connection(reader, writer, tunnel_port)
            servers.append(await asyncio.start_server(connect, options.host, port))
        servers.append(await asyncio.start_unix_server(
            lambda reader, writer: webterm_connection(reader, writer, routes, options.webterm_uid), path=path,
        ))
        path.chmod(0o600)
        await asyncio.Future()
    finally:
        for server in servers:
            server.close()
            await server.wait_closed()
        path.unlink(missing_ok=True)


async def serve_edge(options):
    directory = Path(options.directory)
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    for path in directory.glob("*.json"):
        path.unlink()
    async with await asyncio.start_server(
        lambda reader, writer: edge_connection(reader, writer, directory, options.ssh_port), "127.0.0.1", options.port,
    ):
        await asyncio.Future()


def stdio_proxy(options):
    request = {"port": options.port, "source_ip": os.environ["ROAMERX_WEBTERM_SOURCE_IP"],
               "source_port": int(os.environ["ROAMERX_WEBTERM_SOURCE_PORT"]) if os.environ.get("ROAMERX_WEBTERM_SOURCE_PORT") else None}
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as stream:
        stream.connect(options.socket)
        stream.sendall(json.dumps(request).encode() + b"\n")

        def input_copy():
            try:
                while data := os.read(0, 65536):
                    stream.sendall(data)
                stream.shutdown(socket.SHUT_WR)
            except OSError:
                with suppress(OSError):
                    stream.shutdown(socket.SHUT_RDWR)

        threading.Thread(target=input_copy, daemon=True).start()
        while data := stream.recv(65536):
            remaining = memoryview(data)
            while remaining:
                remaining = remaining[os.write(1, remaining):]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    cloud = commands.add_parser("cloud")
    cloud.add_argument("--host", default=os.environ.get("ROAMERX_SSH_SOURCE_HOST", "127.0.0.1"))
    cloud.add_argument("--routes", default=os.environ.get("ROAMERX_SSH_SOURCE_ROUTES", '{"9000":19000}'))
    cloud.add_argument("--socket", default=WEBTERM_SOCKET)
    cloud.add_argument("--webterm-uid", type=int, default=os.getuid())
    edge = commands.add_parser("edge")
    edge.add_argument("--port", type=int, default=19022)
    edge.add_argument("--ssh-port", type=int, default=22)
    edge.add_argument("--directory", default=SOURCE_DIRECTORY)
    proxy = commands.add_parser("proxy")
    proxy.add_argument("--port", type=int, required=True)
    proxy.add_argument("--socket", default=WEBTERM_SOCKET)
    options = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    if options.command == "proxy":
        stdio_proxy(options)
    else:
        with suppress(KeyboardInterrupt):
            asyncio.run(serve_cloud(options) if options.command == "cloud" else serve_edge(options))


if __name__ == "__main__":
    main()
