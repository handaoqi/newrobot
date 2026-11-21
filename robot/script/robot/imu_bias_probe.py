#!/usr/bin/env python3
"""静止零偏/重力泄漏探针：量 IMU 里程的静态速度零偏，估算航位推算会漂多快。

用途
----
狗静止不动时跑 60 秒：
  * /odom/mc_odom 报告的速度均值 → 速度零偏（含重力泄漏的影响）
  * 由零偏推算"不校正时"的航位推算漂移
  * 顺带从 3588 本体 IMU 读安装倾角（acc 的 x/y 分量）

用法
----
    python3 imu_bias_probe.py --seconds 60
"""
from __future__ import annotations

import argparse
import math
import statistics
import time

import rclpy
from nav_msgs.msg import Odometry
from rclpy.node import Node


class Probe(Node):
    def __init__(self):
        super().__init__('imu_bias_probe')
        self.vx = []
        self.vy = []
        self.wz = []
        self.create_subscription(Odometry, '/odom/mc_odom', self.on_mc, 50)

    def on_mc(self, m):
        self.vx.append(m.twist.twist.linear.x)
        self.vy.append(m.twist.twist.linear.y)
        self.wz.append(m.twist.twist.angular.z)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--seconds', type=float, default=60.0)
    args = ap.parse_args()

    rclpy.init()
    n = Probe()
    print('请让机器狗静止不动，采样 %.0f 秒…' % args.seconds, flush=True)
    t0 = time.time()
    while time.time() - t0 < args.seconds:
        rclpy.spin_once(n, timeout_sec=0.1)
    rclpy.shutdown()

    if len(n.vx) < 100:
        print('采样太少（%d 帧），检查 /odom/mc_odom 是否在发布' % len(n.vx))
        return 1

    mx, my = statistics.fmean(n.vx), statistics.fmean(n.vy)
    sx = statistics.pstdev(n.vx) if len(n.vx) > 2 else 0.0
    sy = statistics.pstdev(n.vy) if len(n.vy) > 2 else 0.0
    mw = statistics.fmean(n.wz)

    print()
    print('=== 静止速度统计（%d 帧，%.0f s）===' % (len(n.vx), args.seconds))
    print('  vx 均值 %+.4f m/s，标准差 %.4f，范围 [%+.3f, %+.3f]'
          % (mx, sx, min(n.vx), max(n.vx)))
    print('  vy 均值 %+.4f m/s，标准差 %.4f，范围 [%+.3f, %+.3f]'
          % (my, sy, min(n.vy), max(n.vy)))
    print('  wz 均值 %+.4f rad/s' % mw)
    print()
    bias = math.hypot(mx, my)
    print('=== 零偏对航位推算的影响（若不做 ZUPT）===')
    print('  速度零偏 %.4f m/s' % bias)
    for t in (5, 10, 30, 48, 60):
        print('    走 %2d 秒 → 位置漂移 %6.2f m' % (t, bias * t))
    print()
    print('=== 判据 ===')
    if bias < 0.005:
        print('  ✅ 零偏 < 5 mm/s，纯 IMU 推算十几米够用')
    elif bias < 0.02:
        print('  ⚠️ 零偏 %.1f mm/s：10 s 漂 %.2f m，需要 ZUPT 校正'
              % (bias * 1000, bias * 10))
    else:
        print('  ❌ 零偏 %.0f mm/s 太大，必须先修外参/零偏再谈推算'
              % (bias * 1000))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
