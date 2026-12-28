"""Bounded, read-only AT queries on a port not owned by a dialer."""

import csv
import fcntl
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


def query(device, identity=False, capabilities=False):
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
        try:
            fcntl.ioctl(fd, termios.TIOCEXCL)
            attrs = termios.tcgetattr(fd)
            attrs[0], attrs[1], attrs[3] = 0, 0, 0
            attrs[2] = termios.CS8 | termios.CREAD | termios.CLOCAL
            attrs[4] = attrs[5] = termios.B115200
            attrs[6][termios.VMIN] = 0
            attrs[6][termios.VTIME] = 0
            termios.tcsetattr(fd, termios.TCSANOW, attrs)
            commands = ["AT+CSQ", "AT+QNWINFO", 'AT+QENG="servingcell"']
            if identity:
                commands += ["AT+CGMM", "AT+CGMR"]
            if capabilities:
                commands += ["AT+CLAC"]
            responses = []
            for command in commands:
                os.write(fd, (command + "\r").encode("ascii"))
                deadline, data = time.monotonic() + 0.65, b""
                while time.monotonic() < deadline and len(data) < 16384:
                    if select.select([fd], [], [], max(0, deadline - time.monotonic()))[0]:
                        data += os.read(fd, 4096)
                        if re.search(rb"(?:\r|\n)(?:OK|ERROR|\+CME ERROR[^\r\n]*)(?:\r|\n)", data):
                            break
                responses.append(data.decode("ascii", "replace"))
            return "\n".join(responses)
        finally:
            try:
                fcntl.ioctl(fd, termios.TIOCNXCL)
            finally:
                os.close(fd)


if __name__ == "__main__":
    try:
        print(query(sys.argv[1], identity="--identity" in sys.argv, capabilities="--capabilities" in sys.argv))
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(1)
