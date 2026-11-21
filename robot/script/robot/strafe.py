#!/usr/bin/env python3
"""侧向平移指定距离：linear.y 控制，按实测速度积分停止。"""
import argparse
import math
import time

import rclpy
from geometry_msgs.msg import Twist
from nav_msgs.msg import Odometry
from rclpy.node import Node


class Strafe(Node):
    def __init__(self):
        super().__init__('strafe')
        self.pub = self.create_publisher(Twist, '/cmd_vel', 10)
        self.create_subscription(Odometry, '/odom/mc_odom', self.on_mc, 50)
        self.speed = 0.0
        self.dist = 0.0
        self.last = None
        self.seen = False

    def on_mc(self, m):
        now = time.time()
        self.speed = math.hypot(m.twist.twist.linear.x, m.twist.twist.linear.y)
        if self.last is not None:
            dt = now - self.last
            if 0 < dt < 0.3 and self.speed > 0.05:
                self.dist += self.speed * dt
        self.last = now
        self.seen = True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--distance', type=float, default=0.5)
    ap.add_argument('--speed', type=float, default=0.4)
    ap.add_argument('--timeout', type=float, default=15.0)
    args = ap.parse_args()

    rclpy.init()
    n = Strafe()
    t = time.time()
    while time.time() - t < 5 and not n.seen:
        rclpy.spin_once(n, timeout_sec=0.1)
    if not n.seen:
        print('收不到 mc_odom'); return 2

    print('向左平移 %.2f m（linear.y = +%.2f）' % (args.distance, args.speed), flush=True)
    cmd = Twist()
    cmd.linear.y = args.speed
    t0 = time.time()
    still = None
    while rclpy.ok():
        rclpy.spin_once(n, timeout_sec=0.01)
        n.pub.publish(cmd)
        if n.dist >= args.distance:
            break
        if time.time() - t0 > args.timeout:
            print('  超时（%.2f m）' % n.dist, flush=True)
            break
        if n.speed < 0.05:
            still = still or time.time()
            if time.time() - still > 1.5:
                print('  没有移动（1.5 s 无速度）', flush=True)
                break
        else:
            still = None

    for _ in range(25):
        n.pub.publish(Twist())
        rclpy.spin_once(n, timeout_sec=0.02)
    time.sleep(0.4)
    for _ in range(10):
        rclpy.spin_once(n, timeout_sec=0.05)
    print('完成：实测侧移 %.2f m，用时 %.1f s' % (n.dist, time.time() - t0), flush=True)
    rclpy.shutdown()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
