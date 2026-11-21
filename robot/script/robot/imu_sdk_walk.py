#!/usr/bin/env python3
"""IMU 闭环行走（SDK 直连版）—— 不经过 /cmd_vel / vel_cmd_udp_pub，直接绑定 43988。

为什么要这样：桥接在 initRobot() 后 3 ms 就调 checkConnect()（必然 false），
于是整进程退到虚拟遥控（摇杆最小 0.55 → 小速度全部变成 ~0.7 m/s）。
实测：手动绑定 43988，t=1 s checkConnect=True，rpy / bodyVel / gyro / 电量都能读。

用法（必须先 sudo systemctl stop roamerx-teleop-bridge，单客户端协议）：
    python3 imu_sdk_walk.py --dry-run            # 只连、只读，不动
    python3 imu_sdk_walk.py --stand --yes        # 起立
    python3 imu_sdk_walk.py --walk 0.5 --speed 0.10 --yes   # 闭环走 0.5 m
    python3 imu_sdk_walk.py --calib --yes        # 速度/航向阶跃标定
    python3 imu_sdk_walk.py --lie --yes          # 趴下

安全：--yes 必须由现场人员显式给出；无 --yes 只做只读。
      Ctrl-C / 异常 / 超时都会连续发零速度；跌倒/卡死会中止。
"""
from __future__ import annotations

import argparse
import math
import signal
import sys
import time

SDK_LIB = '/home/dogrobot/runtime/nx-edge/install/genisom_l1_sdk/lib/zsl-1/aarch64'

# 安全阈值
MAX_ROLL = 0.45          # rad，约 26°
MAX_PITCH = 0.55         # rad，约 31°
MAX_V = 0.60             # m/s，指令上限（实测可用 0.10~0.30，再高未验证）
MAX_W = 0.35             # rad/s
STALL_V = 0.02           # m/s
BATT_MIN = 20            # %

_stop = False


def wrap(a: float) -> float:
    return (a + math.pi) % (2.0 * math.pi) - math.pi


class Dog:
    def __init__(self, local_ip: str, dog_ip: str, port: int = 43988):
        sys.path.insert(0, SDK_LIB)
        import mc_sdk_zsl_1_py as sdk
        self.sdk = sdk
        self.app = sdk.HighLevel()
        self.app.initRobot(local_ip, port, dog_ip)
        self.connected = False
        self._ret_log = 0
        for _ in range(20):
            if self.app.checkConnect():
                self.connected = True
                break
            time.sleep(0.2)

    # ---------- 状态 ----------
    def rpy(self):
        v = self.app.getRPY()
        return (v[0], v[1], v[2]) if v and len(v) >= 3 else (0.0, 0.0, 0.0)

    def body_vel(self):
        v = self.app.getBodyVelocity()
        return (v[0], v[1], v[2]) if v and len(v) >= 3 else (0.0, 0.0, 0.0)

    def gyro(self):
        v = self.app.getBodyGyro()
        return (v[0], v[1], v[2]) if v and len(v) >= 3 else (0.0, 0.0, 0.0)

    def position(self):
        v = self.app.getPosition()
        return (v[0], v[1], v[2]) if v and len(v) >= 3 else (0.0, 0.0, 0.0)

    def battery(self):
        try:
            return int(self.app.getBatteryPower())
        except Exception:
            return -1

    def ctrl_mode(self):
        try:
            return int(self.app.getCurrentCtrlmode())
        except Exception:
            return -1

    # ---------- 动作 ----------
    def move(self, vx: float, wz: float):
        vx = max(-MAX_V, min(MAX_V, vx))
        wz = max(-MAX_W, min(MAX_W, wz))
        # 3588 的 SDK 校验（实测报错原文）：
        #   "invalid velocity in x-axi, expect -3~-0.05/0.05~3.0 m/s"  (0x3013)
        #   "invalid yaw velocity, expect -3~-0.02/0.02~3.0 rad/s"
        # 非零值必须过这两个下限，否则整帧被丢；所以死区内按符号夹到下限，或直接 0。
        if abs(vx) < 0.05:
            vx = 0.0 if abs(vx) < 1e-6 else math.copysign(0.05, vx)
        if abs(wz) < 0.02:
            wz = 0.0
        ret = self.app.move(float(vx), 0.0, float(wz))
        if ret != 0 and self._ret_log < 6:
            print('    move(vx=%.3f, wz=%.3f) -> 0x%x' % (vx, wz, ret), flush=True)
            self._ret_log += 1
        return ret

    def stop(self, n: int = 15, period: float = 0.02):
        for _ in range(n):
            try:
                self.app.move(0.0, 0.0, 0.0)
            except Exception:
                pass
            time.sleep(period)

    def stand(self, settle: float = 4.0):
        ret = self.app.standUp()
        time.sleep(settle)
        return ret

    def lie(self, settle: float = 3.0):
        ret = self.app.lieDown()
        time.sleep(settle)
        return ret


class Walk:
    """速度 PI + 航向 PD + 距离环；全部用 SDK 反馈（rpy / bodyVel / gyro）。"""

    def __init__(self, dog: Dog, speed=0.12, kp_yaw=1.2, ki_yaw=0.25, kd_yaw=0.08,
                 kp_v=0.6, ki_v=0.15, kd_v=0.06, log_every=0.5):
        self.dog = dog
        self.v_ref = speed
        self.kp_yaw = kp_yaw
        self.ki_yaw = ki_yaw
        self.kd_yaw = kd_yaw
        self.kp_v = kp_v
        self.ki_v = ki_v
        self.kd_v = kd_v
        self.log_every = log_every
        self.traveled = 0.0
        self.int_v = 0.0
        self.vx_f = 0.0          # 速度低通（步态速度纹波很大，不滤会把指令打爆）
        self.vx_prev = 0.0
        self.cmd_prev = speed    # 指令变化率限幅用
        self.int_yaw = 0.0       # 航向积分：吃掉站姿不对称带来的常值偏航率
        self.gyro_bias = 0.0     # 静止时标定的陀螺 yaw 零偏
        self.theta = 0.0         # 陀螺积分航向（主航向源）

    def run(self, distance: float, speed: float, timeout: float = 120.0,
            brake: float = 0.12, hold_yaw: bool = True, trace=None,
            dist_scale: float = 1.2) -> dict:
        d = self.dog
        rpy = d.rpy()
        yaw0 = rpy[2]
        v0 = d.body_vel()
        p0 = d.position()
        t0 = time.time()
        last = t0
        last_log = 0.0
        stall_t = None
        err_max = 0.0
        err_sq = 0.0
        err_n = 0
        result = {'ok': False, 'reason': '', 'traveled': 0.0, 'yaw_drift': 0.0}

        # 起步前确认站姿：pitch/roll 正常
        if abs(rpy[0]) > MAX_ROLL or abs(rpy[1]) > MAX_PITCH:
            result['reason'] = 'posture %.2f/%.2f rad out of range' % (rpy[0], rpy[1])
            return result

        # 陀螺零偏标定（站定 0.5 s）。
        # 实测 5 m @0.30：SDK 的融合 yaw 只报告漂 −1°，LIO 真值却是右偏 6°+，
        # 也就是说步态冲击下融合 yaw 会"看着没偏"。所以主航向改用陀螺积分，
        # 融合 yaw 只做 ~10 s 时间常数的慢修正。
        bsum, bn = 0.0, 0
        tb = time.time()
        while time.time() - tb < 0.5:
            bsum += d.gyro()[2]
            bn += 1
            time.sleep(0.02)
        self.gyro_bias = bsum / max(1, bn)
        self.theta = rpy[2]
        yaw_ref = rpy[2]
        print('  陀螺零偏 z = %+.4f rad/s，航向源=陀螺积分(慢修正 SDK yaw)'
              % self.gyro_bias, flush=True)

        while not _stop:
            now = time.time()
            dt = now - last
            last = now
            if dt <= 0 or dt > 0.5:
                dt = 0.0

            rpy = d.rpy()
            v = d.body_vel()
            g = d.gyro()
            vx = v[0]
            # SDK 的 bodyVel 比 LIO 真值少报约 20%（实测 4.92 m vs 5.93 m），
            # 距离环用 dist_scale 补上，否则会多走 1/6。
            self.traveled += max(0.0, vx) * dt * dist_scale

            remain = distance - self.traveled
            if remain <= brake:
                break
            if now - t0 > timeout:
                result['reason'] = 'timeout'
                break
            if abs(rpy[0]) > MAX_ROLL or abs(rpy[1]) > MAX_PITCH:
                result['reason'] = 'tilt roll=%.2f pitch=%.2f' % (rpy[0], rpy[1])
                break
            if d.battery() < BATT_MIN:
                result['reason'] = 'battery'
                break

            # 速度环 PID（前馈 + P + I + 测量微分），输入是低通后的 vx。
            # 实测：50 Hz 直接追 bodyVel 会被步态纹波带爆（vx 0.01~0.30 跳变），
            # 所以 vx 先低通 ~0.4 s，微分用测量值、输出再加斜率限幅。
            self.vx_f += 0.05 * (vx - self.vx_f)
            e_v = speed - self.vx_f
            # 微分（测量值微分，天然无设定值冲击）
            dv = (self.vx_f - self.vx_prev) / dt if dt > 1e-4 else 0.0
            self.vx_prev = self.vx_f
            self.int_v = max(-0.05, min(0.05, self.int_v + self.ki_v * e_v * dt))
            v_tgt = (speed + self.kp_v * e_v + self.int_v - self.kd_v * dv)
            step = 0.15 * dt          # 0.15 m/s^2 的指令斜率上限
            v_cmd = max(self.cmd_prev - step, min(self.cmd_prev + step, v_tgt))
            v_cmd = max(0.05, min(0.60, v_cmd))
            self.cmd_prev = v_cmd

            # 航向环：陀螺积分航向 + PD
            wz = g[2] - self.gyro_bias
            self.theta += wz * dt
            self.theta += 0.002 * wrap(rpy[2] - self.theta)
            err = wrap(yaw_ref - self.theta) if hold_yaw else 0.0
            if hold_yaw and dt > 0:
                err_max = max(err_max, abs(err))
                err_sq += err * err
                err_n += 1
            self.int_yaw = max(-0.05, min(0.05, self.int_yaw + self.ki_yaw * err * dt))
            w_cmd = self.kp_yaw * err + self.int_yaw - self.kd_yaw * wz

            d.move(v_cmd, w_cmd)

            # 卡死检测：有指令但不动
            if v_cmd > 0.03 and abs(vx) < STALL_V:
                stall_t = stall_t or now
                if now - stall_t > 2.5:
                    result['reason'] = 'stalled'
                    break
            else:
                stall_t = None

            if trace is not None:
                trace.append((now - t0, self.theta, rpy[2], vx, v_cmd, wz, w_cmd, self.traveled))
            time.sleep(0.02)   # 50 Hz；SDK/运控不需要更快，刷太快会让步态抖
            if now - last_log > self.log_every:
                last_log = now
                print('    t=%5.1f  s=%5.2f/%4.2f  vx=%+.3f (cmd %+.3f)  yaw=%+6.2f° (err %+5.2f°)  '
                      'roll/pitch=%+.2f/%+.2f°'
                      % (now - t0, self.traveled, distance, vx, v_cmd,
                         math.degrees(rpy[2]), math.degrees(err),
                         math.degrees(rpy[0]), math.degrees(rpy[1])), flush=True)

        d.stop()
        time.sleep(0.4)
        rpy = d.rpy()
        p1 = d.position()
        result['traveled'] = self.traveled
        result['yaw_drift'] = math.degrees(wrap(self.theta - yaw0))
        result['yaw_drift_sdk'] = math.degrees(wrap(d.rpy()[2] - yaw0))
        if err_n:
            result['heading_max_deg'] = math.degrees(err_max)
            result['heading_rms_deg'] = math.degrees(math.sqrt(err_sq / err_n))
        result['dt'] = time.time() - t0
        result['ok'] = self.traveled >= distance - max(0.15, brake + 0.05)
        if not result['reason']:
            result['reason'] = 'ok' if result['ok'] else 'short'
        print('  结果：%.2f m / 目标 %.2f m，用时 %.1f s，航向漂 %+.2f°，%s'
              % (result['traveled'], distance, result['dt'], result['yaw_drift'],
                 result['reason']), flush=True)
        if err_n:
            print('  IMU 自评航向：最大偏差 %.2f°，RMS %.2f°（不依赖 LIO/地图）'
                  % (result['heading_max_deg'], result['heading_rms_deg']), flush=True)
        # SDK 自己的位置增量（若可用，可与积分互校）
        if any(abs(x) > 1e-6 for x in p0) or any(abs(x) > 1e-6 for x in p1):
            print('  SDK position: %s -> %s' % (tuple(round(x, 3) for x in p0),
                                                tuple(round(x, 3) for x in p1)), flush=True)
        return result


def show_state(d: Dog, seconds=5.0):
    t0 = time.time()
    print('   t     yaw(deg)  vx     vy     wz     roll   pitch  batt ctrl')
    while time.time() - t0 < seconds:
        rpy = d.rpy()
        v = d.body_vel()
        g = d.gyro()
        print('  %5.1f  %+7.2f  %+.3f %+.3f %+.3f  %+5.2f %+5.2f  %3d  %d'
              % (time.time() - t0, math.degrees(rpy[2]), v[0], v[1], g[2],
                 math.degrees(rpy[0]), math.degrees(rpy[1]), d.battery(), d.ctrl_mode()),
              flush=True)
        time.sleep(0.5)


def calibrate(d: Dog, speed_list=(0.05, 0.10, 0.20), yaw_list=(0.10, 0.20)):
    print('== 速度阶跃（每档 2 s）==')
    for v in speed_list:
        d.stop()
        time.sleep(0.8)
        t0 = time.time()
        samples = []
        while time.time() - t0 < 2.0:
            d.move(v, 0.0)
            samples.append(d.body_vel()[0])
            time.sleep(0.02)
        d.stop()
        time.sleep(0.6)
        print('  cmd vx=%.2f -> mean %+.3f m/s  (max %+.3f, n=%d)'
              % (v, sum(samples) / len(samples), max(samples), len(samples)), flush=True)
    print('== 航向阶跃（每档 1 s）==')
    for w in yaw_list:
        d.stop()
        time.sleep(0.8)
        y0 = d.rpy()[2]
        t0 = time.time()
        while time.time() - t0 < 1.0:
            d.move(0.0, w)
            time.sleep(0.02)
        d.stop()
        time.sleep(0.8)
        dy = math.degrees(wrap(d.rpy()[2] - y0))
        print('  cmd wz=%.2f -> %+.1f° / 1 s  (期望 %+.1f°)' % (w, dy, math.degrees(w)), flush=True)


def on_sigint(*_):
    global _stop
    _stop = True
    print('\n收到中断，停止…', flush=True)


def main() -> int:
    ap = argparse.ArgumentParser(description='IMU 闭环行走（SDK 直连）')
    ap.add_argument('--dry-run', action='store_true', help='只连接、读状态，不发速度')
    ap.add_argument('--stand', action='store_true', help='起立')
    ap.add_argument('--lie', action='store_true', help='趴下')
    ap.add_argument('--walk', type=float, default=0.0, help='前进多少米（闭环）')
    ap.add_argument('--speed', type=float, default=0.12, help='巡航速度 m/s')
    ap.add_argument('--calib', action='store_true', help='速度/航向阶跃标定')
    ap.add_argument('--timeout', type=float, default=120.0)
    ap.add_argument('--yes', action='store_true', help='确认现场有人看护、可以运动')
    ap.add_argument('--local-ip', default='192.168.234.234')
    ap.add_argument('--dog-ip', default='192.168.234.1')
    args = ap.parse_args()

    signal.signal(signal.SIGINT, on_sigint)
    moving = args.walk > 0 or args.calib or args.stand or args.lie
    if moving and not args.yes:
        print('拒绝：运动类操作必须加 --yes（现场有人看护、前方净空）')
        return 2

    d = Dog(args.local_ip, args.dog_ip)
    print('SDK connected=%s  battery=%d%%  ctrl=%d  yaw=%.1f°  pos=%s'
          % (d.connected, d.battery(), d.ctrl_mode(), math.degrees(d.rpy()[2]),
             tuple(round(x, 3) for x in d.position())), flush=True)
    if not d.connected:
        print('SDK 没连上（43988 被占用？先 sudo systemctl stop roamerx-teleop-bridge）')
        return 3

    try:
        if args.dry_run or (not moving):
            show_state(d, 5.0)
            return 0

        if args.stand:
            print('起立…', flush=True)
            d.stand(4.0)
            show_state(d, 3.0)

        if args.calib:
            calibrate(d)

        if args.walk > 0:
            w = Walk(d, speed=args.speed)
            trace = []
            res = w.run(args.walk, args.speed, timeout=args.timeout, trace=trace)
            if trace:
                # 简单的"直线度"输出：横向偏差近似 = 航向漂移造成的偏移
                print('  轨迹点 %d（每 0.5 s 打印一行）' % len(trace))

        if args.lie:
            print('趴下…', flush=True)
            d.lie(3.0)
    finally:
        d.stop()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
