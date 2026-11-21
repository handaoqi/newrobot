#!/usr/bin/env python3
"""腿关节静止检测：用 12 个关节的 |qd| 判"真静止"，给 ZUPT 用。

为什么需要它
------------
本体 IMU 有 1.23° 安装倾角，静止时重力泄漏 0.21 m/s² 到 x 轴。
单靠速度阈值判静止不可靠（低速时速度本来就接近零）；
腿关节速度在静止时中位 0.185 rad/s，运动时 1.006 rad/s，分离度好。

实测标定（对 LIO 速度当标签）
----------------------------
    阈值 0.3 rad/s → 静止召回 96.9%，误判运动为静止 2.2%
    阈值 0.4 rad/s → 静止召回 99.6%，误判 6.0%

输出
----
    /leg/still     std_msgs/Bool    真静止（可做零速更新）
    /leg/qd_max    std_msgs/Float32 当前 12 关节最大角速度（rad/s）

数据来源
--------
默认从 3588 走 ssh 读 eCAL：``ssh 3588 'ecal_mon_cli --proto leg_data --pause 0'``
也支持离线回放 CSV，便于没有机器人时验证：``--replay 文件.csv``

用法
----
    python3 leg_still.py                     # 实时
    python3 leg_still.py --replay /path/leg.csv --rate 2   # 回放
    python3 leg_still.py --threshold 0.35 --timeout 20
"""
from __future__ import annotations

import argparse
import csv
import math
import re
import signal
import subprocess
import sys
import threading
import time

import rclpy
from rclpy.node import Node
from std_msgs.msg import Bool, Float32

QD_RE = re.compile(r'^\s*(qd_(?:abad|hip|knee|foot))_\d\s*:\s*(-?[\d.eE+-]+)')


class LegStill(Node):
    def __init__(self, args):
        super().__init__('leg_still')
        self.args = args
        self.pub_still = self.create_publisher(Bool, '/leg/still', 10)
        self.pub_qd = self.create_publisher(Float32, '/leg/qd_max', 10)
        self.qd_max = float('inf')
        self.last_update = 0.0
        self.still_since = None
        self.hold_frames = 0
        self._stop = False

    # ---------- 数据源 ----------
    def _iter_live(self):
        cmd = ['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=8',
               self.args.host, 'ecal_mon_cli --proto leg_data --pause 0']
        self.get_logger().info('启动 eCAL 腿数据流：%s' % ' '.join(cmd))
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                text=True, bufsize=1)
        buf = {}
        try:
            for line in proc.stdout:
                if self._stop:
                    break
                m = QD_RE.match(line)
                if m:
                    buf[m.group(1)] = float(m.group(2))
                    continue
                s = line.strip()
                if s.startswith('timestamp') or s.startswith('---'):
                    if len(buf) >= 8:
                        yield max(abs(v) for v in buf.values())
                    buf = {}
        finally:
            proc.terminate()

    def _iter_replay(self, path):
        with open(path) as f:
            rd = csv.DictReader(f)
            names = [c for c in rd.fieldnames if c.startswith('qd_')]
            rows = list(rd)
        dt = 1.0 / self.args.rate
        for row in rows:
            if self._stop:
                break
            try:
                yield max(abs(float(row[n])) for n in names)
            except (KeyError, ValueError):
                continue
            time.sleep(dt)

    def run_source(self):
        it = (self._iter_replay(self.args.replay) if self.args.replay
              else self._iter_live())
        try:
            for qd in it:
                self.qd_max = qd
                self.last_update = time.time()
                self.evaluate()
        except Exception as exc:      # 数据源断了
            self.get_logger().error('腿数据中断：%s' % exc)

    # ---------- 判定 ----------
    def evaluate(self):
        now = time.time()
        fresh = (now - self.last_update) < 0.5
        raw_still = fresh and self.qd_max < self.args.threshold
        # 去抖：连续 N 帧都静止才算静止
        if raw_still:
            self.hold_frames += 1
        else:
            self.hold_frames = 0
        still = self.hold_frames >= self.args.debounce
        self.pub_still.publish(Bool(data=still))
        self.pub_qd.publish(Float32(data=float(min(self.qd_max, 99.0))))
        if still and self.still_since is None:
            self.still_since = now
        elif not still:
            self.still_since = None


def main():
    ap = argparse.ArgumentParser(description='腿关节静止检测（ZUPT 用）')
    ap.add_argument('--host', default='3588', help='3588 的 ssh 别名')
    ap.add_argument('--replay', default='', help='离线回放腿 CSV')
    ap.add_argument('--rate', type=float, default=10.0, help='回放速率 Hz')
    ap.add_argument('--threshold', type=float, default=0.35, help='|qd| 阈值 rad/s')
    ap.add_argument('--debounce', type=int, default=5, help='连续多少帧才算静止')
    ap.add_argument('--timeout', type=float, default=0.0, help='跑多久退出（0=一直跑）')
    args = ap.parse_args()

    rclpy.init()
    node = LegStill(args)
    th = threading.Thread(target=node.run_source, daemon=True)
    th.start()

    t0 = time.time()
    try:
        while rclpy.ok():
            rclpy.spin_once(node, timeout_sec=0.1)
            if args.timeout > 0 and time.time() - t0 > args.timeout:
                break
    except (KeyboardInterrupt, SystemExit):
        pass
    finally:
        node._stop = True
        rclpy.shutdown()
    return 0


if __name__ == '__main__':
    sys.exit(main())
