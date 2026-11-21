#!/usr/bin/env python3
"""记录 /odom/lio_odom 到 CSV，作为 IMU 直线行走的"真值"。

只读订阅，不参与控制；边采边落盘（跑一半也能取文件）。
用法：python3 lio_rec.py --duration 30 --out /tmp/lio_straight.csv
"""
from __future__ import annotations

import argparse
import csv
import math
import time

import rclpy
from nav_msgs.msg import Odometry
from rclpy.node import Node
from rclpy.qos import QoSProfile, ReliabilityPolicy, HistoryPolicy


def yaw_of(q):
    return math.atan2(2.0 * (q.w * q.z + q.x * q.y), 1.0 - 2.0 * (q.y * q.y + q.z * q.z))


class Rec(Node):
    def __init__(self, fh, writer):
        super().__init__('lio_rec')
        qos = QoSProfile(reliability=ReliabilityPolicy.BEST_EFFORT,
                         history=HistoryPolicy.KEEP_LAST, depth=20)
        self.writer = writer
        self.fh = fh
        self.count = 0
        self.t0 = time.time()
        self.create_subscription(Odometry, '/odom/lio_odom', self.cb, qos)

    def cb(self, m):
        p = m.pose.pose.position
        row = (time.time() - self.t0, p.x, p.y,
               math.degrees(yaw_of(m.pose.pose.orientation)))
        self.writer.writerow(row)
        self.fh.flush()
        self.count += 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--duration', type=float, default=30.0)
    ap.add_argument('--out', type=str, default='/tmp/lio_straight.csv')
    args = ap.parse_args()

    rclpy.init()
    fh = open(args.out, 'w', newline='')
    writer = csv.writer(fh)
    writer.writerow(['t', 'x', 'y', 'yaw_deg'])
    n = Rec(fh, writer)
    t = time.time()
    while time.time() - t < args.duration:
        rclpy.spin_once(n, timeout_sec=0.1)
    rclpy.shutdown()
    fh.close()
    print('LIO %d 帧 -> %s' % (n.count, args.out))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
