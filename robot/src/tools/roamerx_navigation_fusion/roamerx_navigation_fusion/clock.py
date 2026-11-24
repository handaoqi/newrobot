"""Read-only NTP clock mapping; never steps either computer's system clock."""

import json
import math
import socket
import struct
import time
from pathlib import Path

import rclpy
from rclpy.node import Node
from rclpy.executors import ExternalShutdownException
from std_msgs.msg import String


NTP_EPOCH = 2208988800


def ntp_probe(host):
    packet = bytearray(48)
    packet[0] = 0x23
    sent = time.time()
    seconds = sent+NTP_EPOCH
    struct.pack_into('!II', packet, 40, int(seconds), int((seconds % 1)*2**32))
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(.3)
        sock.connect((host, 123))
        sock.send(packet)
        reply = sock.recv(512)
    received = time.time()
    if (len(reply) < 48 or reply[0] >> 6 == 3 or reply[0] & 7 != 4
            or not 1 <= reply[1] <= 15 or reply[24:32] != packet[40:48]):
        raise ValueError('ntp_reply_invalid')
    values = struct.unpack('!12I', reply[:48])
    remote_received = values[8]-NTP_EPOCH+values[9]/2**32
    remote_sent = values[10]-NTP_EPOCH+values[11]/2**32
    delay = received-sent-(remote_sent-remote_received)
    # Include the server's root dispersion and half its upstream root delay.
    root_delay = struct.unpack('!i', reply[4:8])[0]/65536
    error = max(0, delay)/2 + values[2]/65536 + max(0, root_delay)/2
    if delay < -.001 or error > .005:
        raise ValueError('ntp_error_bound_exceeded')
    return -((remote_received-sent)+(remote_sent-received))/2, error, received


def tai_utc(now, path='/usr/share/zoneinfo/leap-seconds.list'):
    expiry, entries = None, []
    for line in Path(path).read_text().splitlines():
        if line.startswith('#@'):
            expiry = int(line.split()[1])-NTP_EPOCH
        elif line and not line.startswith('#'):
            fields = line.split()
            entries.append((int(fields[0])-NTP_EPOCH, int(fields[1])))
    if expiry is None or now >= expiry:
        raise ValueError('leap_seconds_table_expired')
    return max((item for item in entries if item[0] <= now), key=lambda item: item[0])[1]


class NavigationClock(Node):
    def __init__(self):
        super().__init__('navigation_clock')
        self.host = self.declare_parameter('rk_ntp_host', '192.168.234.1').value
        self.publisher = self.create_publisher(String, '/navigation/clock_mapping', 10)
        self.samples, self.generation, self.last_offset = [], 0, None
        self.create_timer(1., self.poll)

    def poll(self):
        now = time.time()
        result = {'valid': False, 'updated': now, 'generation': self.generation}
        try:
            offset, error, measured = ntp_probe(self.host)
            if self.last_offset is not None and abs(offset-self.last_offset) > .005:
                self.generation += 1
                self.samples.clear()
            self.last_offset = offset
            self.samples = [s for s in self.samples if now-s[2] < 4]+[(offset, error, measured)]
            if len(self.samples) < 3:
                raise ValueError('clock_mapping_warming_up')
            recent = [s for s in self.samples if now-s[2] < 1.5]
            offset, error, measured = min(recent, key=lambda s: s[1])
            # Uncertainty also includes disagreement among recent measurements.
            error += max(abs(s[0]-offset) for s in self.samples)
            if not math.isfinite(error) or error > .005:
                raise ValueError('clock_mapping_unstable')
            leap = tai_utc(now)
            result.update(valid=True, generation=self.generation, error=error,
                          updated=measured, offsets={'rk_utc': offset, 'rk_tai': offset-leap,
                                                    'nx_utc': 0.0}, tai_utc=leap)
        except (OSError, ValueError) as exc:
            result.update(reason=str(exc), generation=self.generation)
        self.publisher.publish(String(data=json.dumps(result, allow_nan=False)))


def main(args=None):
    rclpy.init(args=args)
    node = NavigationClock()
    try:
        rclpy.spin(node)
    except (KeyboardInterrupt, ExternalShutdownException):
        pass
    finally:
        node.destroy_node()
        rclpy.try_shutdown()
