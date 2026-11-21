#!/usr/bin/env python3
"""定时前进（最朴素的走法）：按时间发速度，前后用 LIO 量实际距离。

用法：walk_time.py --seconds 3.3 --speed 0.5
"""
import argparse
import math
import time

import rclpy
from geometry_msgs.msg import Twist
from nav_msgs.msg import Odometry
from rclpy.node import Node


class W(Node):
    def __init__(self):
        super().__init__('walk_time')
        self.pub = self.create_publisher(Twist, '/cmd_vel', 10)
        self.lio = None
        self.create_subscription(Odometry, '/odom/lio_odom', self.on_lio, 20)

    def on_lio(self, m):
        p = m.pose.pose.position
        self.lio = (p.x, p.y)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--seconds', type=float, default=3.3)
    ap.add_argument('--speed', type=float, default=0.5)
    args = ap.parse_args()

    rclpy.init()
    n = W()
    t = time.time()
    while time.time() - t < 6 and n.lio is None:
        rclpy.spin_once(n, timeout_sec=0.1)
    if n.lio is None:
        print('收不到 LIO'); return 2
    start = n.lio

    cmd = Twist(); cmd.linear.x = args.speed
    print('前进：%.1f s @ %.2f m/s（约 %.2f m）' % (args.seconds, args.speed,
                                                  args.seconds * args.speed), flush=True)
    t0 = time.time()
    while rclpy.ok() and time.time() - t0 < args.seconds:
        rclpy.spin_once(n, timeout_sec=0.01)
        n.pub.publish(cmd)
    for _ in range(25):
        n.pub.publish(Twist())
        rclpy.spin_once(n, timeout_sec=0.02)
    time.sleep(0.6)
    for _ in range(10):
        rclpy.spin_once(n, timeout_sec=0.05)

    if n.lio:
        dx = n.lio[0]-start[0]; dy = n.lio[1]-start[1]
        print('LIO 实测位移 %.2f m（Δx %+.2f, Δy %+.2f）'
              % (math.hypot(dx, dy), dx, dy), flush=True)
    rclpy.shutdown()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
