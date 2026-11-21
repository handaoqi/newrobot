#!/usr/bin/env python3
"""SDK 直连「站立保持」：起立后持续发零速度，不放倒、不走。

用途：只验证站姿与 SDK 会话稳定性，不做任何移动。
退出（Ctrl-C / kill）时最后再发 1 s 零速度；进程结束会让运控回安全姿态，
所以要保持站立就别结束它。

用法：
    setsid nohup python3 imu_sdk_hold.py > /tmp/imu_hold.log 2>&1 &
"""
from __future__ import annotations

import math
import signal
import sys
import time

SDK_LIB = '/home/dogrobot/runtime/nx-edge/install/genisom_l1_sdk/lib/zsl-1/aarch64'
_stop = False


def on_term(*_):
    global _stop
    _stop = True


def main() -> int:
    signal.signal(signal.SIGINT, on_term)
    signal.signal(signal.SIGTERM, on_term)

    sys.path.insert(0, SDK_LIB)
    import mc_sdk_zsl_1_py as sdk

    app = sdk.HighLevel()
    app.initRobot('192.168.234.234', 43988, '192.168.234.1')
    connected = False
    for _ in range(25):
        if app.checkConnect():
            connected = True
            break
        time.sleep(0.2)
    print('connected=%s ctrl=%s batt=%s' % (connected, app.getCurrentCtrlmode(),
                                            app.getBatteryPower()), flush=True)
    if not connected:
        return 3

    r = app.getRPY()
    z = app.getPosition()[2] if app.getPosition() else 0.0
    print('before: yaw=%.1f roll=%.2f pitch=%.2f z=%.3f'
          % (math.degrees(r[2]), math.degrees(r[0]), math.degrees(r[1]), z), flush=True)

    ret = app.standUp()
    print('standUp ret=0x%x' % ret, flush=True)
    time.sleep(4.0)

    t0 = time.time()
    last = t0
    while not _stop:
        app.move(0.0, 0.0, 0.0)
        now = time.time()
        if now - last >= 1.0:
            last = now
            r = app.getRPY()
            v = app.getBodyVelocity()
            g = app.getBodyGyro()
            z = app.getPosition()[2] if app.getPosition() else 0.0
            print('t=%5.1f ctrl=%s yaw=%+6.2f roll=%+.2f pitch=%+.2f z=%.3f '
                  'vx=%+.3f vy=%+.3f wz=%+.3f batt=%s'
                  % (now - t0, app.getCurrentCtrlmode(), math.degrees(r[2]),
                     math.degrees(r[0]), math.degrees(r[1]), z,
                     v[0], v[1], g[2], app.getBatteryPower()), flush=True)
        time.sleep(0.05)

    for _ in range(25):
        app.move(0.0, 0.0, 0.0)
        time.sleep(0.04)
    print('hold ended', flush=True)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
