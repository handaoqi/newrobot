from __future__ import annotations

from dataclasses import dataclass
import shlex
import sys

from django.conf import settings
from django.db import close_old_connections
from django.utils.crypto import salted_hmac
from rest_framework.authtoken.models import Token

from monitoring.models import Robot


@dataclass(frozen=True)
class TerminalTarget:
    robot_id: int
    robot_code: str
    robot_name: str
    host: str
    port: int
    username: str

    @property
    def address(self) -> str:
        return f"{self.username}@{self.host}:{self.port}"

    @property
    def command(self) -> list[str]:
        proxy = []
        if settings.WEBTERM_SOURCE_PROXY:
            command = shlex.join([
                sys.executable, settings.WEBTERM_SOURCE_PROXY, "proxy",
                "--socket", settings.WEBTERM_SOURCE_SOCKET, "--port", str(self.port),
            ])
            proxy = ["-o", f"ProxyCommand={command}"]
        return [
            "ssh", "-tt", "-p", str(self.port),
            "-o", "ConnectTimeout=10",
            # Keep the SSH transport alive across idle periods and tolerate
            # brief half-open blips on the 5G link / reverse tunnel. A shorter
            # interval keeps carrier NAT mappings warm; six misses still give
            # the same ~90s detection window as before.
            "-o", "ServerAliveInterval=15",
            "-o", "ServerAliveCountMax=6",
            "-o", "TCPKeepAlive=yes",
            "-o", "StrictHostKeyChecking=accept-new",
            *proxy,
            "-l", self.username, "--", self.host,
        ]

    def session_command(self, session_id: str, token: str) -> list[str]:
        name = salted_hmac(
            "monitoring.webterm.session",
            f"{token}:{self.robot_id}:{session_id}",
            algorithm="sha256",
        ).hexdigest()
        tmux = ["tmux", "-u", "-L", f"roamerx-webterm-{name[:32]}"]
        prepare = [*tmux,
            "start-server", ";",
            "set-option", "-g", "status", "off", ";",
            "set-option", "-g", "mouse", "on", ";",
            "set-option", "-g", "history-limit", "10000", ";",
            # Keep xterm's native scrollbar while tmux retains remote history.
            # xterm.js does not retain lines scrolled out by CSI S (indn).
            "set-option", "-s", "terminal-overrides", "xterm*:smcup@:rmcup@:indn@", ";",
            "if-shell", "-F", "#{session_name}", "", "new-session -d -s terminal", ";",
            # Rebuild browser scrollback before attaching and redrawing the screen.
            "capture-pane", "-p", "-e", "-S", "-10000", "-t", "terminal",
        ]
        attach = ["exec", *tmux, "attach-session", "-t", "terminal"]
        return [*self.command, f"{shlex.join(prepare)} && {shlex.join(attach)}"]


def terminal_target(robot: Robot) -> TerminalTarget:
    target = settings.WEBTERM_SSH_TARGETS.get(robot.code)
    if not isinstance(target, dict):
        raise ValueError("该机器狗尚未配置 SSH 隧道")
    host = str(target.get("host", "")).strip()
    username = str(target.get("username", "dogrobot")).strip()
    try:
        port = int(target.get("port", 9000))
    except (TypeError, ValueError) as exc:
        raise ValueError("SSH 隧道端口配置无效") from exc
    if not host or host.startswith("-") or not username or not 1 <= port <= 65535:
        raise ValueError("SSH 隧道配置无效")
    return TerminalTarget(robot.pk, robot.code, robot.name, host, port, username)


def authorize_terminal(token: str, robot_id: int) -> TerminalTarget:
    close_old_connections()
    try:
        if not token or not Token.objects.filter(key=token, user__is_active=True).exists():
            raise PermissionError("登录已失效，请重新登录平台")
        try:
            robot = Robot.objects.get(pk=robot_id)
        except (Robot.DoesNotExist, ValueError, TypeError) as exc:
            raise ValueError("机器狗不存在") from exc
        return terminal_target(robot)
    finally:
        close_old_connections()
