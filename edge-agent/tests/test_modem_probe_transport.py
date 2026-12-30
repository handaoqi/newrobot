import os
from pathlib import Path
import pty
import select
import termios
import threading
from types import SimpleNamespace

import pytest

from roamerx_edge import modem_probe


@pytest.mark.parametrize("command", ["AT+CFUN=1,1", "AT+QCFG=1", "AT$MYGPSPOS=1"])
def test_unapproved_configuration_commands_cannot_reach_the_port(command, monkeypatch):
    opened = []
    monkeypatch.setattr(modem_probe.os, "open", lambda *args: opened.append(args))
    with pytest.raises(ValueError, match="approved"):
        modem_probe.query_responses("/dev/ttyUSB9", [command])
    assert opened == []


@pytest.mark.parametrize("complete", [True, False])
def test_serial_settings_restore_and_incomplete_reply_stops_next_command(tmp_path, monkeypatch, complete):
    master, slave = pty.openpty()
    original = termios.tcgetattr(slave)
    original_open = os.open
    commands = []
    stopped = threading.Event()
    device = os.ttyname(slave)
    monkeypatch.setattr(modem_probe, "Path", lambda path: tmp_path if str(path) == "/run/lock" else Path(path))
    monkeypatch.setattr(modem_probe.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(returncode=1))
    monkeypatch.setattr(modem_probe.os, "open", lambda path, flags: original_open(device if path == "/dev/ttyUSB9" else path, flags))

    def emulate():
        pending = b""
        while not stopped.is_set():
            if not select.select([master], [], [], 0.05)[0]:
                continue
            pending += os.read(master, 4096)
            while b"\r" in pending:
                command, pending = pending.split(b"\r", 1)
                commands.append(command)
                os.write(master, b"\r\nVALUE\r\n" + (b"OK\r\n" if complete else b""))

    worker = threading.Thread(target=emulate)
    worker.start()
    try:
        responses = modem_probe.query_responses("/dev/ttyUSB9", ["AT+CSQ", "AT+CGMM"], 0.2)
        assert commands == ([b"AT+CSQ", b"AT+CGMM"] if complete else [b"AT+CSQ"])
        assert responses[0]["complete"] is complete
        assert termios.tcgetattr(slave) == original
    finally:
        stopped.set()
        worker.join(timeout=2)
        os.close(master)
        os.close(slave)
