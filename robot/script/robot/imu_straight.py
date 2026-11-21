#!/usr/bin/env python3
"""只靠 IMU 闭环的直线行走（SDK 直连，不依赖地图 / LIO / NDT / Nav2）。

控制结构
--------
    航向环（IMU yaw + gyro）: w_cmd = Kp·wrap(yaw0 − yaw) − Kd·wz
    速度环（IMU 速度 vx）   : v_cmd = v_ref + Kp_v·(v_ref − vx) + Ki_v·∫
    距离环                  : ∫vx dt ≥ D − brake 时停
    输出                    : SDK HighLevel.move(vx, 0, wz)  (50 Hz)

为什么不用 /cmd_vel：现场桥接在 initRobot() 后 3 ms 调 checkConnect()，必然 false，
                      于是整进程退回虚拟遥控（摇杆最小 0.55），小速度指令全变成一个速度。
本程序直接绑 43988 走 SDK，实测 0.05 m/s 起可分辨。

SDK 的硬约束（实测报错原文）：
    invalid velocity in x-axi, expect -3~-0.05/0.05~3.0 m/s      (0x3013)
    invalid yaw velocity, expect -3~-0.02/0.02~3.0 rad/s
非零速度必须 ≥ 下限；本程序在 Dog.move() 里做死区夹取。

安全：跌倒（roll/pitch）、卡死（有指令无速度）、超时、Ctrl-C 都会立即零速。
     脚本结束会让 SDK 客户端断开、运控回安全姿态；所以默认走完继续站立保持，
     用 kill / Ctrl-C 结束，不发送趴下指令。

用法：
    python3 imu_straight.py --distance 1.0 --speed 0.10 --csv /tmp/straight.csv
    python3 imu_straight.py --distance 1.0 --speed 0.10 --no-yaw-hold   # 开环对照
"""
from __future__ import annotations

import argparse
import csv
import math
import signal
import sys
import time

sys.path.insert(0, __import__('os').path.dirname(__import__('os').path.abspath(__file__)))
from imu_sdk_walk import Dog, Walk  # noqa: E402

_stop = False


def on_term(*_):
    global _stop
    _stop = True


def turn_to(d, target: float, timeout: float = 25.0) -> float:
    """原地转到 target（rad）。正 = 左转（yaw 增加，CCW）。

    SDK 的最小非零 yaw 是 0.02 rad/s（1.15°/s），所以用 P 控制 + 死区下限，
    误差小于 1.5° 停。返回转完后的 yaw。
    """
    t0 = time.time()
    tol = math.radians(1.5)
    while not _stop and time.time() - t0 < timeout:
        yaw = d.rpy()[2]
        err = math.atan2(math.sin(target - yaw), math.cos(target - yaw))
        if abs(err) < tol:
            break
        w = 1.2 * err - 0.05 * d.gyro()[2]
        w = max(-0.10, min(0.10, w))
        if abs(w) < 0.02:
            w = math.copysign(0.02, err)
        d.move(0.0, w)
        time.sleep(0.02)
    d.stop()
    return d.rpy()[2]


def main() -> int:
    ap = argparse.ArgumentParser(description='IMU 闭环直线行走')
    ap.add_argument('--distance', type=float, default=1.0, help='走多少米')
    ap.add_argument('--speed', type=float, default=0.10,
                    help='速度 m/s（死区 0.05；实测 0.10=小碎步，0.30=正常步态）')
    ap.add_argument('--turn-deg', type=float, default=0.0,
                    help='先原地转多少度（正=左转），再走')
    ap.add_argument('--kp-v', type=float, default=0.6, help='速度环 P')
    ap.add_argument('--ki-v', type=float, default=0.15, help='速度环 I')
    ap.add_argument('--kd-v', type=float, default=0.06, help='速度环 D（测量微分）')
    ap.add_argument('--ki-yaw', type=float, default=0.25, help='航向环 I（吃常值偏航率）')
    ap.add_argument('--restake', action='store_true',
                    help='已经在站姿时也先 standUp 重新落足（默认不做，避免多余动作）')
    ap.add_argument('--kp-yaw', type=float, default=1.2, help='航向环 P')
    ap.add_argument('--kd-yaw', type=float, default=0.08, help='航向环 D')
    ap.add_argument('--no-yaw-hold', action='store_true', help='关掉航向闭环（开环对照）')
    ap.add_argument('--timeout', type=float, default=150.0)
    ap.add_argument('--dist-scale', type=float, default=1.2,
                    help='SDK 速度积分 → 真实距离的比例（LIO 标定约 1.2）')
    ap.add_argument('--csv', type=str, default='', help='轨迹 CSV 路径')
    ap.add_argument('--hold-after', action='store_true', default=True,
                    help='走完继续站立保持（默认开）')
    args = ap.parse_args()

    signal.signal(signal.SIGINT, on_term)
    signal.signal(signal.SIGTERM, on_term)

    d = Dog('192.168.234.234', '192.168.234.1')
    print('connected=%s ctrl=%s batt=%s yaw=%.1f'
          % (d.connected, d.ctrl_mode(), d.battery(), math.degrees(d.rpy()[2])), flush=True)
    if not d.connected:
        return 3
    if d.ctrl_mode() not in (1, 18):
        print('当前是趴姿，起立…', flush=True)
        d.stand(4.0)
    elif args.restake:
        print('--restake：重新落足（standUp）…', flush=True)
        d.stand(5.0)
    else:
        print('已在站姿，直接起步（不发 standUp、不趴下）', flush=True)

    if abs(args.turn_deg) > 0.05:
        y0 = d.rpy()[2]
        print('原地转 %+.0f°（起始 yaw %+.1f°）…' % (args.turn_deg, math.degrees(y0)), flush=True)
        y1 = turn_to(d, y0 + math.radians(args.turn_deg))
        print('转完：yaw %+.1f° → %+.1f°（实际 %+.1f°）'
              % (math.degrees(y0), math.degrees(y1), math.degrees(y1 - y0)), flush=True)

    walker = Walk(d, speed=args.speed, kp_v=args.kp_v, ki_v=args.ki_v,
                  kd_v=args.kd_v, kp_yaw=args.kp_yaw, ki_yaw=args.ki_yaw,
                  kd_yaw=args.kd_yaw)
    trace = []
    t_start = time.time()
    res = walker.run(args.distance, args.speed, timeout=args.timeout,
                     brake=min(0.10, max(0.02, args.distance * 0.03)),
                     hold_yaw=not args.no_yaw_hold, trace=trace,
                     dist_scale=args.dist_scale)
    print('walk result: %s' % res, flush=True)

    if args.csv and trace:
        with open(args.csv, 'w', newline='') as f:
            w = csv.writer(f)
            w.writerow(['t', 'theta_rad', 'yaw_sdk_rad', 'vx', 'cmd_v', 'wz', 'cmd_w', 'traveled'])
            w.writerows(trace)
        print('CSV: %s（%d 行）' % (args.csv, len(trace)), flush=True)

    if not args.hold_after:
        return 0

    print('保持站立（kill/Ctrl-C 结束，不发趴下）', flush=True)
    last = time.time()
    while not _stop:
        d.move(0.0, 0.0)
        now = time.time()
        if now - last >= 2.0:
            last = now
            r = d.rpy()
            print('hold t=%5.1f ctrl=%s yaw=%+6.2f roll=%+.2f pitch=%+.2f batt=%s'
                  % (now - t_start, d.ctrl_mode(), math.degrees(r[2]),
                     math.degrees(r[0]), math.degrees(r[1]), d.battery()), flush=True)
        time.sleep(0.05)
    for _ in range(20):
        d.move(0.0, 0.0)
        time.sleep(0.05)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
