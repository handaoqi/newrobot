import struct
import json
from types import SimpleNamespace

import pytest

pytest.importorskip('rclpy')
from roamerx_navigation_fusion import clock


def test_ntp_uses_root_dispersion_not_reference_id(monkeypatch):
    request = []
    reply = bytearray(48)
    reply[0], reply[1] = 0x24, 1
    struct.pack_into('!II', reply, 4, 0, 33)
    reply[12:16] = b'PPS0'
    for offset in (32, 40):
        stamp=clock.NTP_EPOCH+102.241
        struct.pack_into('!II', reply, offset, int(stamp), int((stamp % 1)*2**32))

    def receive(size):
        reply[24:32]=request[0][40:48]
        return reply

    class Socket:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def settimeout(self, value): pass
        def connect(self, address): pass
        def send(self, packet): request.append(packet)
        def recv(self, size): return receive(size)

    monkeypatch.setattr(clock.socket, 'socket', lambda *args: Socket())
    times=iter([100., 100.002])
    monkeypatch.setattr(clock.time, 'time', lambda: next(times))
    offset,error,measured=clock.ntp_probe('rk3588')
    assert offset==pytest.approx(-2.24, abs=1e-6)
    assert .001 <= error < .002
    assert measured==100.002


def test_clock_mapping_uses_recent_probe_before_next_poll(monkeypatch):
    published = []
    node = SimpleNamespace(host='rk3588', generation=0, last_offset=-2.,
        samples=[(-2., .0001, 97.), (-2., .001, 98.), (-2., .002, 99.)],
        publisher=SimpleNamespace(publish=lambda message: published.append(json.loads(message.data))))
    monkeypatch.setattr(clock.time, 'time', lambda: 100.)
    monkeypatch.setattr(clock, 'ntp_probe', lambda host: (-2., .003, 100.))
    monkeypatch.setattr(clock, 'tai_utc', lambda now: 37)
    clock.NavigationClock.poll(node)
    assert published[-1]['valid'] is True
    assert published[-1]['updated'] >= 99.
    assert 101.1-published[-1]['updated'] < 5.
