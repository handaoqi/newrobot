"""Bounded, read-only AT queries on a port not owned by a dialer."""

import csv
import fcntl
import json
import os
from pathlib import Path
import re
import select
import subprocess
import sys
import termios
import time


def parse_cells(output):
    cells = []
    for match in re.finditer(r'\+QENG:\s*([^\r\n]+)', output):
        fields = next(csv.reader([match.group(1)], skipinitialspace=True))
        if not fields:
            continue
        if fields[0] == "servingcell":
            fields = fields[2:]
        if not fields or fields[0] not in {"LTE", "NR5G-SA", "NR5G-NSA"}:
            continue
        radio = fields[0]
        values = fields[2:] if radio in {"LTE", "NR5G-SA"} else fields[1:]
        cell = {"radio": radio, "raw": match.group(0), "parse_status": "partial"}
        if len(values) >= 2:
            cell.update(mcc=values[0], mnc=values[1])
        # Only documented full serving-cell layouts carry a global cell ID.
        if radio == "LTE" and len(values) >= 11:
            cell.update(cell_id=values[2], pci=values[3], channel=values[4], band=values[5],
                        tac=values[8], rsrp=values[9], parse_status="parsed")
        elif radio == "NR5G-SA" and len(values) >= 9:
            cell.update(cell_id=values[2], pci=values[3], tac=values[4], channel=values[5],
                        band=values[6], rsrp=values[8], parse_status="parsed")
        elif radio == "NR5G-NSA" and len(values) >= 6:
            cell.update(pci=values[2], rsrp=values[3])
        cells.append(cell)
    return cells


READ_COMMANDS = frozenset({
    "AT", "AT+CSQ", "AT+QNWINFO", 'AT+QENG="servingcell"', "AT+CGMM", "AT+CGMR", "AT+CLAC",
    "AT$MYGPSPOS?", "AT$MYGPSPOS=?", "AT$MYGPSPOS",
})


def query_responses(device, commands, timeout_seconds=0.65):
    if not commands or any(command not in READ_COMMANDS for command in commands):
        raise ValueError("command is not an approved modem query")
    if not 0 < timeout_seconds <= 10:
        raise ValueError("modem query timeout must be between zero and ten seconds")
    if not re.fullmatch(r"/dev/ttyUSB\d+", device):
        raise ValueError("unexpected modem device")
    interface = Path("/sys/class/tty") / Path(device).name / "device/../interface"
    if interface.exists() and interface.read_text().strip() == "AT Interface":
        raise RuntimeError("dedicated dialer AT interface is reserved")
    owner = subprocess.run(["fuser", device], capture_output=True, timeout=1)
    if owner.returncode != 1:
        raise RuntimeError("modem port busy or ownership unavailable")
    lock_path = Path("/run/lock") / ("roamerx-" + Path(device).name + ".lock")
    with lock_path.open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fd = os.open(device, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        original = None
        try:
            fcntl.ioctl(fd, termios.TIOCEXCL)
            original = termios.tcgetattr(fd)
            attrs = list(original)
            attrs[6] = list(original[6])
            attrs[0], attrs[1], attrs[3] = 0, 0, 0
            attrs[2] = termios.CS8 | termios.CREAD | termios.CLOCAL
            attrs[4] = attrs[5] = termios.B115200
            attrs[6][termios.VMIN] = 0
            attrs[6][termios.VTIME] = 0
            termios.tcsetattr(fd, termios.TCSANOW, attrs)
            termios.tcflush(fd, termios.TCIOFLUSH)
            responses = []
            for command in commands:
                payload = (command + "\r").encode("ascii")
                if os.write(fd, payload) != len(payload):
                    raise RuntimeError("incomplete modem command write")
                deadline, data = time.monotonic() + timeout_seconds, b""
                while time.monotonic() < deadline and len(data) < 16384:
                    if select.select([fd], [], [], max(0, deadline - time.monotonic()))[0]:
                        data += os.read(fd, 4096)
                        if re.search(rb"(?:\r|\n)(?:OK|ERROR|\+CME ERROR[^\r\n]*)(?:\r|\n)", data):
                            break
                terminal = re.search(rb"(?:\r|\n)(OK|ERROR|\+CME ERROR[^\r\n]*)(?:\r|\n)", data)
                responses.append({"command": command, "response": data.decode("ascii", "replace"),
                                  "complete": terminal is not None,
                                  "ok": bool(terminal and terminal.group(1) == b"OK")})
                if terminal is None:
                    # A delayed reply must not be assigned to the next query.
                    break
            return responses
        finally:
            try:
                if original is not None:
                    termios.tcsetattr(fd, termios.TCSANOW, original)
            finally:
                try:
                    fcntl.ioctl(fd, termios.TIOCNXCL)
                finally:
                    os.close(fd)


def query(device, identity=False, capabilities=False):
    commands = ["AT+CSQ", "AT+QNWINFO", 'AT+QENG="servingcell"']
    if identity:
        commands += ["AT+CGMM", "AT+CGMR"]
    if capabilities:
        commands += ["AT+CLAC"]
    return "\n".join(item["response"] for item in query_responses(device, commands))


if __name__ == "__main__":
    try:
        if "--location-capabilities" in sys.argv:
            print(json.dumps(query_responses(sys.argv[1], ["AT$MYGPSPOS=?", "AT$MYGPSPOS?"], 2)))
        else:
            print(query(sys.argv[1], identity="--identity" in sys.argv, capabilities="--capabilities" in sys.argv))
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(1)
