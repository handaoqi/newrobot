import os
import select
import shlex
import shutil
import subprocess
import time
import unittest
import uuid

from ptyprocess import PtyProcess

from .services.webterm_service import TerminalTarget


@unittest.skipUnless(shutil.which("tmux"), "tmux is required for terminal scrollback integration")
class WebTerminalScrollbackTests(unittest.TestCase):
    def test_batched_output_uses_history_preserving_scroll_commands(self):
        target = TerminalTarget(1, "test", "Test", "127.0.0.1", 22, "test")
        command = shlex.split(target.session_command(uuid.uuid4().hex, "test-token")[-1])
        overrides = command[command.index("terminal-overrides") + 1]
        tmux = ["tmux", "-u", "-L", f"webterm-scrollback-test-{uuid.uuid4().hex}"]

        def run(*args):
            return subprocess.run([*tmux, *args], check=True, capture_output=True, timeout=5)

        run("-f", "/dev/null", "new-session", "-d", "-s", "terminal", "/bin/sh")
        self.addCleanup(lambda: subprocess.run([*tmux, "kill-server"], capture_output=True, timeout=5))
        run("set-option", "-g", "status", "off", ";",
            "set-option", "-s", "terminal-overrides", overrides)
        process = PtyProcess.spawn(
            [*tmux, "attach-session", "-t", "terminal"],
            dimensions=(24, 80), env={**os.environ, "TERM": "xterm-256color"},
        )
        self.addCleanup(process.close, force=True)

        def output_until(marker):
            output = b""
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                if select.select([process.fd], [], [], 0.05)[0]:
                    output += os.read(process.fd, 65536)
                    if marker in output:
                        return output
            self.fail(f"Terminal did not emit {marker!r}: {output!r}")

        output_until(b"$ ")
        process.write(b"stty -echo\r")
        output_until(b"$ ")
        # A burst inside a TUI's output region makes tmux use CSI S by default.
        process.write(
            b"printf '\\033[1;20r\\033[20;1H'; "
            b"for i in $(seq 1 40); do printf 'AGENT-%s\\r\\n' \"$i\"; done\r"
        )
        output = output_until(b"AGENT-40")
        self.assertNotRegex(output, rb"\x1b\[\d*S")
        self.assertIn(b"\n", output)
        history = run("capture-pane", "-p", "-S", "-10000", "-t", "terminal").stdout
        self.assertIn(b"AGENT-1\n", history)
        self.assertIn(b"AGENT-40\n", history)
