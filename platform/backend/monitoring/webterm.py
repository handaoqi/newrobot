from __future__ import annotations

import asyncio
import errno
import ipaddress
import json
import logging
import os
from urllib.parse import urlsplit

from ptyprocess import PtyProcess
from websockets.exceptions import ConnectionClosed

from .services.webterm_service import authorize_terminal


LOGGER = logging.getLogger(__name__)


def browser_source(websocket):
    peer = websocket.remote_address
    address, port = peer[0], peer[1]
    # Only the local reverse proxy may supply the browser address.
    if ipaddress.ip_address(address).is_loopback:
        header = websocket.request_headers.get("X-Real-IP")
        if header:
            address = str(ipaddress.ip_address(header))
            port = websocket.request_headers.get("X-Real-Port")
    try:
        port = int(port)
        if not 1 <= port <= 65535:
            port = None
    except (ValueError, TypeError):
        port = None
    return {"ROAMERX_WEBTERM_SOURCE_IP": address, "ROAMERX_WEBTERM_SOURCE_PORT": str(port) if port else ""}


def terminal_size(message: dict) -> tuple[int, int]:
    return (
        max(2, min(500, int(message.get("rows", 24)))),
        max(2, min(500, int(message.get("cols", 80)))),
    )


async def wait_for_fd(fd: int, *, writable: bool = False) -> None:
    loop = asyncio.get_running_loop()
    ready = loop.create_future()

    def wake():
        if not ready.done():
            ready.set_result(None)

    register = loop.add_writer if writable else loop.add_reader
    remove = loop.remove_writer if writable else loop.remove_reader
    register(fd, wake)
    try:
        await ready
    finally:
        remove(fd)


async def copy_output(process: PtyProcess, websocket) -> None:
    while True:
        await wait_for_fd(process.fd)
        try:
            data = os.read(process.fd, 65536)
        except BlockingIOError:
            continue
        except OSError as exc:
            if exc.errno == errno.EIO:
                return
            raise
        if not data:
            return
        await websocket.send(data)


async def copy_input(process: PtyProcess, websocket) -> None:
    async for raw in websocket:
        message = json.loads(raw)
        if message.get("type") == "resize":
            process.setwinsize(*terminal_size(message))
        elif message.get("type") == "keepalive":
            continue
        elif message.get("type") == "input" and isinstance(message.get("data"), str):
            data = memoryview(message["data"].encode("utf-8"))
            while data:
                try:
                    written = os.write(process.fd, data)
                    data = data[written:]
                except BlockingIOError:
                    await wait_for_fd(process.fd, writable=True)
        else:
            raise ValueError("终端消息格式无效")


async def terminal_connection(websocket, path: str) -> None:
    process = None
    tasks = []
    try:
        origin = websocket.request_headers.get("Origin")
        if origin and urlsplit(origin).netloc != websocket.request_headers.get("Host"):
            raise PermissionError("终端仅允许从平台页面连接")
        if path != "/webterm-ws/":
            raise ValueError("终端地址无效")
        # Browser WebSockets cannot send Authorization headers. Authenticate in
        # the first frame so the platform token stays out of URLs and access logs.
        message = json.loads(await asyncio.wait_for(websocket.recv(), timeout=10))
        if message.get("type") != "auth":
            raise PermissionError("请先登录平台")
        target = await asyncio.to_thread(
            authorize_terminal, str(message.get("token", "")), message.get("robot_id"),
        )
        process = PtyProcess.spawn(
            target.command,
            dimensions=terminal_size(message),
            env={**os.environ, "TERM": "xterm-256color", **browser_source(websocket)},
        )
        os.set_blocking(process.fd, False)
        LOGGER.info("Web terminal opened for robot %s", target.robot_code)
        await websocket.send(json.dumps({"type": "ready", "robot_code": target.robot_code}))
        tasks = [
            asyncio.create_task(copy_output(process, websocket)),
            asyncio.create_task(copy_input(process, websocket)),
        ]
        done, _pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
        if tasks[0] in done:
            process.isalive()
            await websocket.send(json.dumps({"type": "exit", "exit_code": process.exitstatus}))
    except ConnectionClosed:
        pass
    except (ValueError, TypeError, AttributeError, PermissionError, asyncio.TimeoutError) as exc:
        try:
            await websocket.send(json.dumps({"type": "error", "message": str(exc) or "终端登录超时"}))
            await websocket.close(code=1008)
        except ConnectionClosed:
            pass
    except Exception:
        LOGGER.exception("Web terminal failed")
        try:
            await websocket.send(json.dumps({"type": "error", "message": "无法启动 SSH 终端"}))
            await websocket.close(code=1011)
        except ConnectionClosed:
            pass
    finally:
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        if process is not None:
            await asyncio.to_thread(process.close, force=True)
