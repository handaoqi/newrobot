import asyncio
import json
import shlex
import subprocess
import unittest
import uuid
from unittest.mock import patch
from types import SimpleNamespace

import websockets
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from ptyprocess import PtyProcess
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient

from .models import Robot
from .services.webterm_service import TerminalTarget, authorize_terminal, terminal_target
from .webterm import browser_source, terminal_connection


@override_settings(WEBTERM_SSH_TARGETS={
    "robot-a": {"host": "127.0.0.1", "port": 9000, "username": "dogrobot"},
    "robot-b": {"host": "127.0.0.1", "port": 9001, "username": "dogrobot"},
})
class WebTerminalApiTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="terminal-user")
        self.token = Token.objects.create(user=self.user)
        self.robot = Robot.objects.create(code="robot-a", name="Robot A", location="", area="")
        self.other = Robot.objects.create(code="robot-b", name="Robot B", location="", area="")
        self.client = APIClient()

    def test_terminal_endpoint_requires_platform_login(self):
        response = self.client.get(f"/api/development/robots/{self.robot.pk}/terminal/")
        self.assertEqual(response.status_code, 401)

    def test_selected_robot_resolves_its_own_tunnel(self):
        self.client.credentials(HTTP_AUTHORIZATION=f"Token {self.token.key}")
        first = self.client.get(f"/api/development/robots/{self.robot.pk}/terminal/")
        second = self.client.get(f"/api/development/robots/{self.other.pk}/terminal/")
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.data["address"], "dogrobot@127.0.0.1:9000")
        self.assertEqual(second.data["address"], "dogrobot@127.0.0.1:9001")
        self.assertEqual(second.data["robot"], self.other.pk)

    def test_unconfigured_robot_does_not_fall_back_to_port_9000(self):
        robot = Robot.objects.create(code="unconfigured", name="Robot C", location="", area="")
        self.client.force_authenticate(self.user)
        response = self.client.get(f"/api/development/robots/{robot.pk}/terminal/")
        self.assertEqual(response.status_code, 400)

    def test_inactive_and_invalid_users_cannot_authorize_websocket(self):
        with self.assertRaises(PermissionError):
            authorize_terminal("invalid", self.robot.pk)
        self.user.is_active = False
        self.user.save(update_fields=["is_active"])
        with self.assertRaises(PermissionError):
            authorize_terminal(self.token.key, self.robot.pk)

    def test_target_is_derived_from_server_configuration(self):
        target = terminal_target(self.robot)
        self.assertEqual(target.command[-4:], ["-l", "dogrobot", "--", "127.0.0.1"])
        self.assertIn("9000", target.command)

    def test_persistent_session_is_bound_to_login_and_robot(self):
        target = terminal_target(self.robot)
        command = target.session_command("session-a", self.token.key)
        self.assertEqual(command, target.session_command("session-a", self.token.key))
        self.assertNotEqual(command[-1], target.session_command("session-a", "another-token")[-1])
        self.assertNotEqual(command[-1], terminal_target(self.other).session_command("session-a", self.token.key)[-1])
        self.assertNotIn(self.token.key, command[-1])
        self.assertIn("new-session -d -s terminal", command[-1])

    @override_settings(WEBTERM_SOURCE_PROXY="/usr/local/lib/roamerx/ssh_source.py")
    def test_source_proxy_uses_the_configured_robot_port(self):
        command = terminal_target(self.other).command
        proxy = next(option for option in command if option.startswith("ProxyCommand="))
        self.assertIn("--port 9001", proxy)

    def test_only_local_proxy_headers_override_the_browser_peer(self):
        headers = {"X-Real-IP": "2001:db8::42", "X-Real-Port": "12345"}
        proxied = SimpleNamespace(remote_address=("127.0.0.1", 54321), request_headers=headers)
        self.assertEqual(browser_source(proxied), {
            "ROAMERX_WEBTERM_SOURCE_IP": "2001:db8::42", "ROAMERX_WEBTERM_SOURCE_PORT": "12345",
        })
        direct = SimpleNamespace(remote_address=("192.0.2.42", 56789), request_headers=headers)
        self.assertEqual(browser_source(direct)["ROAMERX_WEBTERM_SOURCE_IP"], "192.0.2.42")
        self.assertEqual(browser_source(direct)["ROAMERX_WEBTERM_SOURCE_PORT"], "56789")


class WebTerminalTransportTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.processes = []
        self.original_spawn = PtyProcess.spawn
        self.spawn_patch = patch("monitoring.webterm.PtyProcess.spawn", side_effect=self.spawn_shell)
        self.spawn_mock = self.spawn_patch.start()
        self.target = TerminalTarget(1, "robot-a", "Robot A", "127.0.0.1", 9000, "dogrobot")
        self.auth_patch = patch("monitoring.webterm.authorize_terminal", return_value=self.target)
        self.authorize = self.auth_patch.start()
        self.server = await websockets.serve(terminal_connection, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]
        self.url = f"ws://127.0.0.1:{self.port}/webterm-ws/"

    def spawn_shell(self, _command, **options):
        process = self.original_spawn(["/bin/sh"], **options)
        self.processes.append(process)
        return process

    async def asyncTearDown(self):
        self.server.close()
        await self.server.wait_closed()
        self.auth_patch.stop()
        self.spawn_patch.stop()
        for process in self.processes:
            self.assertFalse(process.isalive(), "SSH child must end with the web terminal")

    async def authenticate(self, socket, session_id=None):
        await socket.send(json.dumps({
            "type": "auth", "token": "platform-token", "robot_id": 1, "cols": 80, "rows": 24,
            "session_id": session_id,
        }))
        ready = json.loads(await socket.recv())
        self.assertEqual(ready["type"], "ready")
        return ready["session_id"]

    async def output_until(self, socket, marker):
        async def read():
            output = b""
            while marker not in output:
                message = await socket.recv()
                if isinstance(message, bytes):
                    output += message
            return output

        return await asyncio.wait_for(read(), timeout=5)

    async def test_interactive_input_resize_and_exit(self):
        async with websockets.connect(self.url) as socket:
            await self.authenticate(socket)
            await socket.send(json.dumps({"type": "resize", "rows": 31, "cols": 110}))
            await socket.send(json.dumps({"type": "input", "data": "printf 'TERM-%s-END\\n' OK; stty size\r"}))
            output = await self.output_until(socket, b"31 110")
            self.assertIn(b"TERM-OK-END", output)
            await socket.send(json.dumps({"type": "input", "data": "exit 7\r"}))
            async def read_exit():
                async for message in socket:
                    if isinstance(message, str) and json.loads(message).get("type") == "exit":
                        return json.loads(message)["exit_code"]
                self.fail("Terminal did not report shell exit")

            self.assertEqual(await asyncio.wait_for(read_exit(), timeout=5), 7)

    async def test_ctrl_c_interrupts_foreground_command(self):
        async with websockets.connect(self.url) as socket:
            await self.authenticate(socket)
            await self.output_until(socket, b"$ ")
            await socket.send(json.dumps({"type": "input", "data": "sleep 30\r"}))
            await self.output_until(socket, b"sleep 30")
            await socket.send(json.dumps({"type": "input", "data": "\u0003"}))
            await socket.send(json.dumps({"type": "input", "data": "printf 'INT-%s-END\\n' OK\r"}))
            output = await self.output_until(socket, b"INT-OK-END")
            self.assertIn(b"INT-OK-END", output)

    async def test_keepalive_frames_do_not_disturb_the_shell(self):
        async with websockets.connect(self.url) as socket:
            await self.authenticate(socket)
            await socket.send(json.dumps({"type": "keepalive", "visibility": "hidden"}))
            while True:
                message = await asyncio.wait_for(socket.recv(), timeout=5)
                if isinstance(message, str):
                    self.assertEqual(json.loads(message), {"type": "keepalive"})
                    break
            await socket.send(json.dumps({"type": "input", "data": "printf 'KA-%s-END\\n' OK\r"}))
            output = await self.output_until(socket, b"KA-OK-END")
            self.assertIn(b"KA-OK-END", output)

    async def test_rejected_authentication_never_starts_ssh(self):
        self.authorize.side_effect = PermissionError("Login required")
        async with websockets.connect(self.url) as socket:
            await socket.send(json.dumps({"type": "auth", "token": "bad", "robot_id": 1}))
            self.assertEqual(json.loads(await socket.recv())["type"], "error")
        self.spawn_mock.assert_not_called()

    async def test_cross_origin_connection_never_starts_ssh(self):
        async with websockets.connect(self.url, origin="https://another.example") as socket:
            self.assertEqual(json.loads(await socket.recv())["type"], "error")
        self.authorize.assert_not_called()
        self.spawn_mock.assert_not_called()

    async def test_browser_disconnect_terminates_shell(self):
        async with websockets.connect(self.url) as socket:
            await self.authenticate(socket)

    async def test_invalid_resume_session_never_starts_ssh(self):
        async with websockets.connect(self.url) as socket:
            await socket.send(json.dumps({
                "type": "auth", "token": "platform-token", "robot_id": 1,
                "session_id": "not-a-valid-session; shell-command",
            }))
            self.assertEqual(json.loads(await socket.recv())["type"], "error")
        self.spawn_mock.assert_not_called()

    async def test_remote_shell_survives_transport_loss_and_resumes(self):
        tmux_socket = f"webterm-test-{uuid.uuid4().hex}"
        self.addCleanup(subprocess.run,
                        ["tmux", "-L", tmux_socket, "kill-server"],
                        capture_output=True, check=False)

        def spawn_tmux(command, **options):
            remote = shlex.split(command[-1])
            separator = remote.index("&&")
            prepare, attach = remote[:separator], remote[separator + 1:]
            for invocation in (prepare, attach):
                invocation[invocation.index("-L") + 1] = tmux_socket
            prepare[1:1] = ["-f", "/dev/null"]
            prepare[prepare.index("new-session -d -s terminal")] += " /bin/sh"
            remote_command = f"{shlex.join(prepare)} && {shlex.join(attach)}"
            process = self.original_spawn(["/bin/sh", "-c", remote_command], **options)
            self.processes.append(process)
            return process

        self.spawn_mock.side_effect = spawn_tmux
        async with websockets.connect(self.url) as socket:
            session_id = await self.authenticate(socket)
            initial = await self.output_until(socket, b"$ ")
            self.assertNotIn(b"\x1b[?1049h", initial)
            self.assertNotIn(b"[terminal]", initial)
            options = subprocess.check_output([
                "tmux", "-L", tmux_socket, "display-message", "-p", "-t", "terminal",
                "#{status}:#{mouse}:#{history_limit}",
            ], text=True).strip()
            self.assertEqual(options, "off:1:10000")
            await socket.send(json.dumps({
                "type": "input", "data": "saved=SESSION-STILL-ALIVE; cd /tmp; printf 'BEFORE-%s-END\\n' OK\r",
            }))
            await self.output_until(socket, b"BEFORE-OK-END")
            await socket.send(json.dumps({
                "type": "input", "data": "seq 1 150; printf 'SCROLL-%s-END\\n' READY\r",
            }))
            await self.output_until(socket, b"SCROLL-READY-END")
            await socket.send(json.dumps({"type": "input", "data": "\u001b[<64;10;10M"}))
            await self.output_until(socket, b"[0/")
            in_mode = subprocess.check_output([
                "tmux", "-L", tmux_socket, "display-message", "-p", "-t", "terminal",
                "#{pane_in_mode}",
            ], text=True).strip()
            self.assertEqual(in_mode, "1")
            await socket.send(json.dumps({"type": "input", "data": "q"}))
            await self.output_until(socket, b"SCROLL-READY-END")
        async with websockets.connect(self.url) as socket:
            self.assertEqual(await self.authenticate(socket, session_id), session_id)
            replay = await self.output_until(socket, b"SCROLL-READY-END")
            self.assertIn(b"BEFORE-OK-END", replay)
            self.assertIn(b"\r\n1\r\n2\r\n", replay)
            self.assertNotIn(b"\x1b[?1049h", replay)
            if b"\x1b[?1002h" not in replay:
                await self.output_until(socket, b"\x1b[?1002h")
            await socket.send(json.dumps({
                "type": "input", "data": "printf 'AFTER-%s-DIR-%s-END\\n' \"$saved\" \"$PWD\"\r",
            }))
            await self.output_until(socket, b"AFTER-SESSION-STILL-ALIVE-DIR-/tmp-END")

    async def test_browser_close_records_code_and_duration_without_credentials(self):
        with self.assertLogs("monitoring.webterm", level="INFO") as captured:
            async with websockets.connect(self.url) as socket:
                await self.authenticate(socket)
                await socket.close(code=1001, reason="tab closed")
            self.server.close()
            await self.server.wait_closed()
        records = "\n".join(captured.output)
        self.assertIn("websocket_code=1001", records)
        self.assertIn("websocket_reason='tab closed'", records)
        self.assertIn("duration_seconds=", records)
        self.assertNotIn("platform-token", records)

    async def test_local_nginx_source_is_passed_to_the_proxy_environment(self):
        async with websockets.connect(self.url, extra_headers={"X-Real-IP": "192.0.2.42", "X-Real-Port": "12345"}) as socket:
            await self.authenticate(socket)
            environment = self.spawn_mock.call_args.kwargs["env"]
            self.assertEqual(environment["ROAMERX_WEBTERM_SOURCE_IP"], "192.0.2.42")
            self.assertEqual(environment["ROAMERX_WEBTERM_SOURCE_PORT"], "12345")
