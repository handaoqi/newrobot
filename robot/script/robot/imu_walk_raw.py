#!/usr/bin/env python3
"""纯 IMU 航点行走：只用 3588 的 IMU 数据（eCAL app_state），不依赖任何 ROS 节点。

数据：ssh 到 3588 读 eCAL app_state（acc / gyro / rpy）
      acc：机身系加速度（m/s²）
      rpy：IMU 融合出的姿态（rad）
航向：rpy.yaw
速度：acc 用 rpy 转到世界系，扣掉重力 → 水平加速度积分
      静止时 ZUPT 把速度归零，并用静止段标定残余零偏
输出：/cmd_vel

用法：
    python3 imu_walk_raw.py --forward 3            # 正前方 3 米
    python3 imu_walk_raw.py --forward 3 --dry-run  # 只推算不发指令
"""
from __future__ import annotations

import argparse
import math
import re
import statistics
import subprocess
import sys
import threading
import time

import rclpy
from geometry_msgs.msg import Twist
from rclpy.node import Node

G = 9.80665
FIELD_RE = re.compile(r'^([a-z_]+):\s*(-?[\d.eE+-]+)\s*$')
WANT = {'acc': 3, 'gyro': 3, 'rpy': 3, 'quat': 4}


def wrap(a):
    return (a + math.pi) % (2 * math.pi) - math.pi


class ImuSource:
    """后台线程：ssh 到 3588 读 eCAL app_state。"""

    def __init__(self, host='3588'):
        self.host = host
        self.lock = threading.Lock()
        self.acc = (0.0, 0.0, 0.0)
        self.gyro = (0.0, 0.0, 0.0)
        self.rpy = (0.0, 0.0, 0.0)
        self.stamp = 0.0
        self.count = 0
        self._stop = False
        self.thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self.thread.start()
        return self

    def _run(self):
        cmd = ['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=8',
               'ecal_mon_cli --proto app_state --pause 0']
        cmd = ['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=8', self.host,
               'ecal_mon_cli --proto app_state --pause 0']
        while not self._stop:
            try:
                p = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                                     stderr=subprocess.DEVNULL, text=True, bufsize=1)
                buf = {}
                for line in p.stdout:
                    if self._stop:
                        break
                    s = line.strip()
                    m = FIELD_RE.match(s)
                    if m:
                        k = m.group(1)
                        if k in WANT:
                            buf.setdefault(k, []).append(float(m.group(2)))
                        continue
                    if not s and buf:
                        if len(buf.get('acc', [])) == 3 and len(buf.get('rpy', [])) == 3:
                            with self.lock:
                                self.acc = tuple(buf['acc'])
                                self.rpy = tuple(buf['rpy'])
                                if len(buf.get('gyro', [])) == 3:
                                    self.gyro = tuple(buf['gyro'])
                                self.stamp = time.time()
                                self.count += 1
                        buf = {}
                p.terminate()
            except Exception as exc:
                print('IMU 源异常: %s' % exc, flush=True)
            if not self._stop:
                time.sleep(2)


class ImuWalker(Node):
    def __init__(self, src, args):
        super().__init__('imu_walk_raw')
        self.src = src
        self.args = args
        self.pub = self.create_publisher(Twist, '/cmd_vel', 10)
        self.yaw = None
        self.raw_yaw = None
        self.v = [0.0, 0.0, 0.0]      # 世界系速度
        self.p = [0.0, 0.0, 0.0]      # 世界系位置
        self.bias = [0.0, 0.0]        # 水平加速度残余零偏
        self.last_t = None
        self.cmd_v = 0.0
        self.cmd_w = 0.0
        self.zupt_since = None

    # ---------- IMU 积分 ----------
    def step(self, now):
        with self.src.lock:
            acc = self.src.acc
            rpy = self.src.rpy
            stamp = self.src.stamp
        if now - stamp > 0.5:
            return False
        roll, pitch, yaw_raw = rpy
        if self.raw_yaw is None:
            self.yaw = 0.0
        else:
            self.yaw += wrap(yaw_raw - self.raw_yaw)
        self.raw_yaw = yaw_raw

        if self.last_t is None:
            self.last_t = now
            return True
        dt = now - self.last_t
        self.last_t = now
        if dt <= 0 or dt > 0.3:
            return True

        # 机身系加速度 → 世界系（用 roll/pitch 做小角度去重力，再扣重力）
        cr, sr = math.cos(roll), math.sin(roll)
        cp, sp = math.cos(pitch), math.sin(pitch)
        ax, ay, az = acc
        # 先绕 x 轴（roll）再绕 y 轴（pitch）转到水平
        ry = ay * cr - az * sr
        rz = ay * sr + az * cr
        wx = ax * cp + rz * sp
        wz = -ax * sp + rz * cp
        wy = ry
        # 世界系水平加速度：扣掉重力（rz 里含 +g）
        ax_world = wx - self.bias[0]
        ay_world = wy - self.bias[1]

        # ZUPT：没有速度指令且加速度很小 → 判定静止
        still = (abs(self.cmd_v) < 0.02 and
                 math.hypot(ax_world, ay_world) < 0.35)
        if still:
            self.v = [0.0, 0.0, 0.0]
            self.zupt_since = self.zupt_since or now
        else:
            self.zupt_since = None
            self.v[0] += ax_world * dt
            self.v[1] += ay_world * dt
            self.p[0] += self.v[0] * dt
            self.p[1] += self.v[1] * dt
        return True

    def traveled(self):
        return math.hypot(self.p[0], self.p[1])

    # ---------- 控制 ----------
    def publish(self, v, w):
        self.cmd_v, self.cmd_w = v, w
        t = Twist()
        t.linear.x = max(-0.6, min(0.6, v))
        t.angular.z = max(-0.6, min(0.6, w))
        self.pub.publish(t)

    def stop(self):
        for _ in range(12):
            self.publish(0.0, 0.0)
            time.sleep(0.03)

    def spin_for(self, seconds):
        end = time.time() + seconds
        while time.time() < end:
            rclpy.spin_once(self, timeout_sec=0.02)
            self.step(time.time())

    def wait_imu(self, timeout=10.0):
        end = time.time() + timeout
        while time.time() < end:
            if self.src.count > 5:
                return True
            time.sleep(0.1)
        return False

    def calibrate(self, seconds=2.0):
        """静止标定：此时真实加速度为 0，测到的水平分量就是残余零偏。"""
        samples = []
        end = time.time() + seconds
        while time.time() < end:
            with self.src.lock:
                acc = self.src.acc
                rpy = self.src.rpy
            roll, pitch, _ = rpy
            cr, sr = math.cos(roll), math.sin(roll)
            cp, sp = math.cos(pitch), math.sin(pitch)
            ax, ay, az = acc
            ry = ay * cr - az * sr
            rz = ay * sr + az * cr
            wx = ax * cp + rz * sp
            wy = ry
            samples.append((wx, wy))
            time.sleep(0.02)
        if samples:
            self.bias[0] = statistics.fmean(s[0] for s in samples)
            self.bias[1] = statistics.fmean(s[1] for s in samples)
        print('  静止标定：水平零偏 ax %+.4f  ay %+.4f m/s²（%d 样本）'
              % (self.bias[0], self.bias[1], len(samples)), flush=True)

    def align_to(self, target_yaw):
        t0 = time.time()
        while rclpy.ok() and time.time() - t0 < self.args.align_timeout:
            rclpy.spin_once(self, timeout_sec=0.02)
            self.step(time.time())
            err = wrap(target_yaw - self.yaw)
            if abs(err) < math.radians(self.args.heading_tol):
                self.stop()
                time.sleep(0.2)
                return True
            w = self.args.align_w * (1 if err > 0 else -1)
            if abs(err) < 0.5:
                w *= 0.5
            self.publish(0.0, w)
        self.stop()
        return False

    def go_forward(self, distance):
        target_yaw = 0.0          # 起始航向
        print('  对准起始航向…', flush=True)
        self.align_to(target_yaw)
        start_p = list(self.p)
        t0 = time.time()
        while rclpy.ok():
            rclpy.spin_once(self, timeout_sec=0.01)
            now = time.time()
            self.step(now)
            done = math.hypot(self.p[0] - start_p[0], self.p[1] - start_p[1])
            if done >= distance - self.args.brake:
                break
            if now - t0 > self.args.timeout:
                print('  超时', flush=True)
                break
            # 航向偏了就停下来转（转向才有效）
            err = wrap(target_yaw - self.yaw)
            if abs(err) > math.radians(self.args.heading_tol):
                self.stop()
                self.align_to(target_yaw)
                continue
            self.publish(self.args.speed, 0.0)
        self.stop()
        done = math.hypot(self.p[0] - start_p[0], self.p[1] - start_p[1])
        print('  走到：IMU 估算 %.2f m，用时 %.1f s' % (done, time.time() - t0), flush=True)
        return done


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--forward', type=float, default=3.0)
    ap.add_argument('--speed', type=float, default=0.5)
    ap.add_argument('--brake', type=float, default=0.35)
    ap.add_argument('--heading-tol', type=float, default=5.0, help='航向容差 度')
    ap.add_argument('--align-w', type=float, default=0.35)
    ap.add_argument('--align-timeout', type=float, default=10.0)
    ap.add_argument('--timeout', type=float, default=120.0)
    ap.add_argument('--settle', type=float, default=2.0)
    ap.add_argument('--dry-run', action='store_true')
    args = ap.parse_args()

    rclpy.init()
    src = ImuSource().start()
    node = ImuWalker(src, args)
    if not node.wait_imu():
        print('收不到 IMU 数据（检查 3588 的 eCAL）')
        return 2
    print('IMU 数据已连上（%d 帧）' % src.count, flush=True)

    print('静止标定 %.0f 秒，狗别动…' % args.settle, flush=True)
    node.calibrate(args.settle)

    if args.dry_run:
        node.spin_for(5)
        node.stop()
        return 0

    print('开始：目标前方 %.1f m' % args.forward, flush=True)
    node.go_forward(args.forward)
    src._stop = True
    rclpy.shutdown()
    return 0


if __name__ == '__main__':
    sys.exit(main())
