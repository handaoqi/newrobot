#!/usr/bin/env python3
"""验证 mc_odom 的 twist 是机身系还是世界系：走 2 米，同时记 yaw/vx/vy/LIO。"""
import math
import re
import time

import rclpy
from geometry_msgs.msg import Twist
from nav_msgs.msg import Odometry
from rclpy.node import Node


def yaw_of(q):
    return math.atan2(2 * (q.w * q.z + q.x * q.y), 1 - 2 * (q.y * q.y + q.z * q.z))


class Probe(Node):
    def __init__(self):
        super().__init__('frame_check')
        self.pub = self.create_publisher(Twist, '/cmd_vel', 10)
        self.samples = []
        self.lio = None
        self.lio0 = None
        self.create_subscription(Odometry, '/odom/mc_odom', self.on_mc, 50)
        self.create_subscription(Odometry, '/odom/lio_odom', self.on_lio, 20)
        self.mc_seen = False

    def on_mc(self, m):
        q = m.pose.pose.orientation
        self.samples.append((yaw_of(q), m.twist.twist.linear.x,
                             m.twist.twist.linear.y, m.twist.twist.angular.z))
        self.mc_seen = True

    def on_lio(self, m):
        p = m.pose.pose.position
        self.lio = (p.x, p.y)
        if self.lio0 is None:
            self.lio0 = self.lio


def main():
    rclpy.init()
    n = Probe()
    t = time.time()
    while time.time() - t < 5 and not n.mc_seen:
        rclpy.spin_once(n, timeout_sec=0.1)
    if not n.mc_seen:
        print('无 mc_odom'); return 2

    t = time.time()
    while time.time() - t < 1.5:
        rclpy.spin_once(n, timeout_sec=0.02)
        n.pub.publish(Twist())
    lio0 = n.lio
    n.samples.clear()

    print('走 2 米…', flush=True)
    cmd = Twist(); cmd.linear.x = 0.5
    t = time.time()
    while rclpy.ok() and time.time() - t < 20:
        rclpy.spin_once(n, timeout_sec=0.01)
        n.pub.publish(cmd)
        if n.lio and lio0:
            if math.hypot(n.lio[0]-lio0[0], n.lio[1]-lio0[1]) >= 2.0:
                break
    for _ in range(25):
        n.pub.publish(Twist())
        rclpy.spin_once(n, timeout_sec=0.02)
    time.sleep(0.5)
    for _ in range(15):
        rclpy.spin_once(n, timeout_sec=0.05)

    dx = n.lio[0]-lio0[0]; dy = n.lio[1]-lio0[1]
    dist = math.hypot(dx, dy)
    moving = [s for s in n.samples if math.hypot(s[1], s[2]) > 0.15]
    print()
    print('LIO 位移 %.2f m，方向 %.1f°（LIO 系）' % (dist, math.degrees(math.atan2(dy, dx))))
    if not moving:
        print('运动中无有效速度样本'); return 1
    # 平均值
    yaw_m = sum(s[0] for s in moving)/len(moving)
    vx_m = sum(s[1] for s in moving)/len(moving)
    vy_m = sum(s[2] for s in moving)/len(moving)
    spd = math.hypot(vx_m, vy_m)
    print('运动中平均：mc_yaw %.1f°，vx %+.3f，vy %+.3f（幅值 %.3f）'
          % (math.degrees(yaw_m), vx_m, vy_m, spd))
    print('原始速度方向 %.1f°（相对 odom 系 x 轴）'
          % math.degrees(math.atan2(vy_m, vx_m)))
    # 假设是机身系 → 直接幅值即前向速度
    print()
    print('假设 A：twist 是机身系 → 前向 %.3f，横向 %.3f' % (spd, 0.0))
    # 假设是世界系 → 用 yaw 转回机身系
    c, s = math.cos(yaw_m), math.sin(yaw_m)
    fwd = vx_m*c + vy_m*s
    lat = -vx_m*s + vy_m*c
    print('假设 B：twist 是世界系 → 转回机身系得 前向 %+.3f，横向 %+.3f' % (fwd, lat))
    print()
    print('判据：谁的前向分量 ≈ 实际速度 %.2f m/s 且横向≈0，谁就对' % (dist/ (time.time()-t) if False else spd))
    rclpy.shutdown()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
