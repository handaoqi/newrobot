from __future__ import annotations

from dataclasses import dataclass
import shlex
import sys

from django.conf import settings
from django.db import close_old_connections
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
            "-o", "ServerAliveInterval=30",
            "-o", "ServerAliveCountMax=3",
            "-o", "StrictHostKeyChecking=accept-new",
            *proxy,
            "-l", self.username, "--", self.host,
        ]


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
