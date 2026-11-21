#!/usr/bin/env python3
"""eCAL app_state → ROS 桥：把 3588 运控的 IMU 速度/姿态接到 ROS。

数据源：3588 上 eCAL 主题 app_state（含 v_body / v_world / rpy / quat / gyro / acc）
输出：
    /odom/body_imu   nav_msgs/Odometry
                     twist.linear = v_body（机身系速度，运控的 IMU 里程）
                     pose.orientation = quat（注意原始顺序是 w,x,y,z）
    /imu/body_rpy    geometry_msgs/Vector3（调试用）

用法：
    python3 appstate_bridge.py            # 默认 ssh 别名 3588
    python3 appstate_bridge.py --host 3588 --rate-limit 100
"""
from __future__ import annotations

import argparse
import math
import re
import subprocess
import sys
import threading
import time

import rclpy
from geometry_msgs.msg import Quaternion, Vector3
from nav_msgs.msg import Odometry
from rclpy.node import Node

FIELD_RE = re.compile(r'^([a-z_]+):\s*(-?[\d.eE+-]+)\s*$')

# 每个字段有几个值（按 protobuf 展开顺序）
EXPECT = {
    'quat': 4, 'gyro': 3, 'acc': 3, 'rpy': 3,
    'v_world': 3, 'position': 3, 'omega_world': 3,
    'v_body': 3, 'omega_body': 3,
}


class Bridge(Node):
    def __init__(self, host, rate_limit):
        super().__init__('appstate_bridge')
        self.pub_odom = self.create_publisher(Odometry, '/odom/body_imu', 50)
        self.pub_rpy = self.create_publisher(Vector3, '/imu/body_rpy', 20)
        self.host = host
        self.min_interval = 1.0 / rate_limit if rate_limit > 0 else 0.0
        self.last_pub = 0.0
        self.count = 0
        self.started = time.time()
        self._stop = False

    # ---------- 解析 ----------
    def feed_block(self, fields: dict):
        """fields: {name: [values...]} 处理一帧。"""
        vb = fields.get('v_body')
        rpy = fields.get('rpy')
        quat = fields.get('quat')
        if not vb or not rpy:
            return
        now = time.time()
        if self.min_interval and (now - self.last_pub) < self.min_interval:
            return
        self.last_pub = now
        self.count += 1

        o = Odometry()
        o.header.stamp = self.get_clock().now().to_msg()
        o.header.frame_id = 'odom'
        o.child_frame_id = 'base_link'
        o.twist.twist.linear.x = float(vb[0])
        o.twist.twist.linear.y = float(vb[1])
        o.twist.twist.linear.z = float(vb[2])
        if fields.get('omega_body'):
            ob = fields['omega_body']
            o.twist.twist.angular.x = float(ob[0])
            o.twist.twist.angular.y = float(ob[1])
            o.twist.twist.angular.z = float(ob[2])
        if quat and len(quat) == 4:
            # 原始顺序 w, x, y, z
            w, x, y, z = (float(v) for v in quat)
            o.pose.pose.orientation = Quaternion(x=x, y=y, z=z, w=w)
        self.pub_odom.publish(o)

        v = Vector3(x=float(rpy[0]), y=float(rpy[1]), z=float(rpy[2]))
        self.pub_rpy.publish(v)

        if self.count % 200 == 1:
            yaw = math.degrees(v.z)
            print('  帧 %5d | v_body (%+.2f, %+.2f, %+.2f) | yaw %+.1f°'
                  % (self.count, o.twist.twist.linear.x, o.twist.twist.linear.y,
                     o.twist.twist.linear.z, yaw), flush=True)

    # ---------- 数据源 ----------
    def run_source(self):
        cmd = ['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=8',
               self.host, 'ecal_mon_cli --proto app_state --pause 0']
        print('启动：%s' % ' '.join(cmd), flush=True)
        while not self._stop:
            try:
                proc = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                                        stderr=subprocess.DEVNULL, text=True, bufsize=1)
                buf: dict[str, list[float]] = {}
                for line in proc.stdout:
                    if self._stop:
                        break
                    s = line.strip()
                    m = FIELD_RE.match(s)
                    if m:
                        name = m.group(1)
                        if name in EXPECT:
                            buf.setdefault(name, []).append(float(m.group(2)))
                        continue
                    if not s:                      # 空行 = 一帧结束
                        if buf:
                            self.feed_block(buf)
                            buf = {}
                proc.terminate()
            except Exception as exc:
                print('数据源异常：%s' % exc, flush=True)
            if not self._stop:
                print('数据源断开，3 秒后重连', flush=True)
                time.sleep(3)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--host', default='3588')
    ap.add_argument('--rate-limit', type=float, default=100.0,
                    help='最高发布频率 Hz（0=不限）')
    args = ap.parse_args()

    rclpy.init()
    node = Bridge(args.host, args.rate_limit)
    th = threading.Thread(target=node.run_source, daemon=True)
    th.start()
    try:
        while rclpy.ok():
            rclpy.spin_once(node, timeout_sec=0.1)
    except (KeyboardInterrupt, SystemExit):
        pass
    finally:
        node._stop = True
        rclpy.shutdown()
    return 0


if __name__ == '__main__':
    sys.exit(main())
