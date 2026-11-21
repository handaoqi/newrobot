#!/usr/bin/env python3
"""一次会话内完成：连上 → （必要时）起立 → 闭环走一小段 → 保持站立不动。

为什么要"一次会话"：SDK 是单客户端协议，客户端一断，运控就回安全姿态（狗会趴下去）。
所以不拆成多个脚本反复连，而是在同一进程里做完，最后持续发零速度保持站立。

用法：
    python3 imu_sdk_run.py 0.2 0.05      # 走 0.2 m，0.05 m/s
    python3 imu_sdk_run.py 0 0           # 不走，只起立并保持
"""
from __future__ import annotations

import math
import signal
import sys
import time

sys.path.insert(0, __import__('os').path.dirname(__import__('os').path.abspath(__file__)))
from imu_sdk_walk import Dog, Walk  # noqa: E402

_stop = False


def on_term(*_):
    global _stop
    _stop = True


def main() -> int:
    signal.signal(signal.SIGINT, on_term)
    signal.signal(signal.SIGTERM, on_term)

    dist = float(sys.argv[1]) if len(sys.argv) > 1 else 0.2
    speed = float(sys.argv[2]) if len(sys.argv) > 2 else 0.05

    d = Dog('192.168.234.234', '192.168.234.1')
    print('connected=%s ctrl=%s batt=%s yaw=%.1f'
          % (d.connected, d.ctrl_mode(), d.battery(), math.degrees(d.rpy()[2])), flush=True)
    if not d.connected:
        return 3

    if d.ctrl_mode() not in (1, 18):
        print('起立…', flush=True)
        d.stand(4.0)
    else:
        print('已经在站姿，跳过 standUp', flush=True)

    if dist > 0:
        w = Walk(d, speed=speed)
        res = w.run(dist, speed, timeout=40.0, brake=min(0.08, max(0.02, dist * 0.1)))
        print('walk:', res, flush=True)

    print('保持站立（Ctrl-C/kill 结束，不发趴下）', flush=True)
    t0 = time.time()
    last = t0
    while not _stop:
        d.move(0.0, 0.0)
        now = time.time()
        if now - last >= 1.0:
            last = now
            r = d.rpy()
            v = d.body_vel()
            print('hold t=%5.1f ctrl=%s yaw=%+6.2f roll=%+.2f pitch=%+.2f vx=%+.3f batt=%s'
                  % (now - t0, d.ctrl_mode(), math.degrees(r[2]),
                     math.degrees(r[0]), math.degrees(r[1]), v[0], d.battery()), flush=True)
        time.sleep(0.05)
    for _ in range(20):
        d.move(0.0, 0.0)
        time.sleep(0.05)
    print('ended', flush=True)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
