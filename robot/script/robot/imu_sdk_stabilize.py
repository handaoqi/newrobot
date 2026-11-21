#!/usr/bin/env python3
"""把狗切回静态站姿并保持（不再发 move，避免移动模式下的持续调整）。

背景：move(0,0,0) 让运控停在 move 模式（ctrl=18），零速时步态状态机仍在跑，
若落脚点不理想会一直调整重心/踏脚。standUp() 会切回站姿模式（ctrl=1）并重新落足。

用法：setsid nohup python3 imu_sdk_stabilize.py > /tmp/stab.log 2>&1 &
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
    ok = False
    for _ in range(25):
        if app.checkConnect():
            ok = True
            break
        time.sleep(0.2)
    print('connected=%s ctrl=%s' % (ok, app.getCurrentCtrlmode()), flush=True)
    if not ok:
        return 3

    # 先来一次 standUp，重新落足、切回静态站姿
    print('standUp（重新落足，切静态站姿）…', flush=True)
    app.standUp()
    time.sleep(5.0)

    t0 = time.time()
    last = t0
    while not _stop:
        now = time.time()
        if now - last >= 1.0:
            last = now
            r = app.getRPY()
            v = app.getBodyVelocity()
            g = app.getBodyGyro()
            print('t=%5.1f ctrl=%s yaw=%+7.2f roll=%+.2f pitch=%+.2f vx=%+.3f vy=%+.3f wz=%+.3f batt=%s'
                  % (now - t0, app.getCurrentCtrlmode(), math.degrees(r[2]),
                     math.degrees(r[0]), math.degrees(r[1]),
                     v[0], v[1], g[2], app.getBatteryPower()), flush=True)
        time.sleep(0.2)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
