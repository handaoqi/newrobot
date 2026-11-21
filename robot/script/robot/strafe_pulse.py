#!/usr/bin/env python3
"""侧向平移：定时发 linear.y（没有速度反馈，用短脉冲），前后用 LIO 测量实际位移。"""
import argparse
import math
import time

import rclpy
from geometry_msgs.msg import Twist
from nav_msgs.msg import Odometry
from rclpy.node import Node


class S(Node):
    def __init__(self):
        super().__init__('strafe_pulse')
        self.pub = self.create_publisher(Twist, '/cmd_vel', 10)
        self.lio = None
        self.create_subscription(Odometry, '/odom/lio_odom', self.on_lio, 20)

    def on_lio(self, m):
        p = m.pose.pose.position
        self.lio = (p.x, p.y)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--duration', type=float, default=1.0, help='侧移持续秒数')
    ap.add_argument('--speed', type=float, default=0.4, help='linear.y 大小')
    args = ap.parse_args()

    rclpy.init()
    n = S()
    t = time.time()
    while time.time() - t < 6 and n.lio is None:
        rclpy.spin_once(n, timeout_sec=0.1)
    if n.lio is None:
        print('收不到 LIO，无法测量，放弃')
        return 2
    start = n.lio

    cmd = Twist()
    cmd.linear.y = args.speed
    print('向左平移：linear.y=%+.2f，持续 %.1f s（约 %.2f m）'
          % (args.speed, args.duration, args.speed * args.duration), flush=True)
    t0 = time.time()
    while rclpy.ok() and time.time() - t0 < args.duration:
        rclpy.spin_once(n, timeout_sec=0.01)
        n.pub.publish(cmd)
    for _ in range(25):
        n.pub.publish(Twist())
        rclpy.spin_once(n, timeout_sec=0.02)
    time.sleep(0.6)
    for _ in range(10):
        rclpy.spin_once(n, timeout_sec=0.05)

    if n.lio:
        dx = n.lio[0] - start[0]
        dy = n.lio[1] - start[1]
        print('LIO 实测位移：Δx %+.2f  Δy %+.2f（合计 %.2f m）'
              % (dx, dy, math.hypot(dx, dy)), flush=True)
    rclpy.shutdown()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
