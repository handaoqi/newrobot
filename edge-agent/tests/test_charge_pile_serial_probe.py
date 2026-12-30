import os
from pathlib import Path
import pty
import select
import subprocess
import zipfile

import pytest


ROOT = Path(__file__).parents[2]


@pytest.fixture(scope="module")
def probe(tmp_path_factory):
    build = tmp_path_factory.mktemp("charge-pile-probe")
    with zipfile.ZipFile(ROOT / "runtime/3588-motion/install/charge-pile/xg_charge_pile_sdk.zip") as archive:
        for entry in archive.namelist():
            if entry.startswith("xg_charge_pile_sdk/mavlink/"):
                archive.extract(entry, build)
    include = build / "xg_charge_pile_sdk/mavlink/robot_mcu"
    compiler = ["g++", "-std=c++17", "-O2", "-Wno-address-of-packed-member", "-I", str(include)]
    executable = build / "probe"
    subprocess.run([*compiler, str(ROOT / "edge-agent/tools/charge_pile/serial_probe.cpp"),
                    "-o", str(executable)], check=True, capture_output=True)
    packets = build / "packets"
    source = r'''
#include <cstdio>
#include "mavlink.h"
void print(mavlink_message_t& message) {
    unsigned char packet[MAVLINK_MAX_PACKET_LEN];
    auto size = mavlink_msg_to_send_buffer(packet, &message);
    for (int i = 0; i < size; ++i) printf("%02x", packet[i]);
    printf("\n");
}
int main() {
    mavlink_message_t message{};
    const uint8_t reserved[8]{};
    mavlink_msg_charge_dog_status_pack(0, 0, &message, 2, reserved);
    print(message);
    mavlink_msg_heartbeat_charge_pile_pack(1, 1, &message, 42);
    print(message);
    mavlink_msg_charge_pile_status_pack(1, 1, &message, 0, 0, 0, 0, 0, 1, 1, 65535, reserved);
    print(message);
}
'''
    subprocess.run([*compiler, "-x", "c++", "-", "-o", str(packets)], input=source,
                   text=True, check=True, capture_output=True)
    lines = subprocess.check_output([str(packets)], text=True).splitlines()
    return executable, [bytes.fromhex(line) for line in lines]


@pytest.mark.parametrize("reply,healthy", [
    ("valid", True),
    ("none", False),
    ("bad_crc", False),
    ("status_only", False),
])
def test_data_probe_requires_crc_valid_heartbeat_and_status(probe, reply, healthy):
    executable, (unknown, heartbeat, status) = probe
    master, slave = pty.openpty()
    process = subprocess.Popen([str(executable), os.ttyname(slave), "1"],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        assert select.select([master], [], [], 3)[0]
        sent = os.read(master, 4096)
        assert sent.startswith(unknown)
        if reply == "valid":
            os.write(master, heartbeat + status)
        elif reply == "status_only":
            os.write(master, status)
        elif reply == "bad_crc":
            os.write(master, heartbeat[:-1] + bytes([heartbeat[-1] ^ 1]))
        stdout, stderr = process.communicate(timeout=4)
        assert process.returncode == (0 if healthy else 1), stderr
        if healthy:
            assert "connected=yes heartbeat=42" in stdout
            assert "heartbeats=1 statuses=1" in stdout
        else:
            assert "connected=yes" not in stdout
        if reply == "none":
            assert "rx_bytes=0 valid_frames=0" in stdout
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=4)
        os.close(master)
        os.close(slave)
