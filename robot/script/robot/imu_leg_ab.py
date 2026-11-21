#!/usr/bin/env python3
"""IMU 航点行走 A/B 测试：有腿里程计 vs 没有腿里程计。

对同一段距离各跑一次，比较终点误差（对 LIO 真值）。

用法
----
    # 两组都跑，每次跑完提示你把狗搬回起点
    python3 imu_leg_ab.py --distance 10 --speed 0.2

    # 只跑其中一组
    python3 imu_leg_ab.py --distance 10 --mode leg
    python3 imu_leg_ab.py --distance 10 --mode noleg

笔记
----
* leg 组需要另一个终端先跑 `leg_still.py`（发 /leg/still）
* 每组结束后机器狗停在原地，脚本会等你按回车再跑下一组
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
import time

WP = '/home/dogrobot/robot/script/robot/imu_waypoint.py'


def run_case(mode: str, distance: float, speed: float, tag: str) -> dict:
    csv_path = '/tmp/ab_%s_%d.csv' % (mode, int(time.time()))
    cmd = [sys.executable, WP, '--forward', str(distance), '--speed', str(speed),
           '--csv', csv_path]
    if mode == 'noleg':
        cmd.append('--no-leg')

    print('\n=== 开始：%s 组（%.1f m，%.2f m/s）===' % (tag, distance, speed), flush=True)
    print('  命令：%s' % ' '.join(cmd[1:]), flush=True)
    proc = subprocess.run(cmd, capture_output=True, text=True)
    out = (proc.stdout or '') + (proc.stderr or '')
    print(out.rstrip())

    err = None
    m = re.search(r'终点误差（对 LIO 真值）：([\d.]+)', out)
    if m:
        err = float(m.group(1))
    reached = '全部完成' in out
    return {'mode': mode, 'tag': tag, 'error_m': err, 'reached': reached, 'csv': csv_path}


def main() -> int:
    ap = argparse.ArgumentParser(description='IMU 航点行走 A/B 测试')
    ap.add_argument('--distance', type=float, default=10.0, help='每段距离 m')
    ap.add_argument('--speed', type=float, default=0.2, help='速度 m/s')
    ap.add_argument('--mode', choices=['leg', 'noleg', 'both'], default='both')
    args = ap.parse_args()

    cases = []
    if args.mode in ('leg', 'both'):
        cases.append(('leg', '有腿里程计'))
    if args.mode in ('noleg', 'both'):
        cases.append(('noleg', '无腿里程计（仅速度阈值）'))

    if args.mode == 'both':
        print('=' * 60)
        print('A/B 测试：%d 组 × %.1f m @ %.2f m/s' % (len(cases), args.distance, args.speed))
        print('=' * 60)
        print('要求：')
        print('  1. 机器狗在 normal 模式（不在桩上）')
        print('  2. 周围空旷，正前方 %.0f 米无障碍' % (args.distance + 2))
        print('  3. 另一个终端已启动 leg_still.py（leg 组需要）')
        print('  4. 每组跑完你把狗搬回起点，再按回车')
        input('\n准备好了按回车开始...')

    results = []
    for i, (mode, tag) in enumerate(cases):
        if i > 0:
            input('\n>>> 请把机器狗搬回起点，按回车继续...')
        r = run_case(mode, args.distance, args.speed, tag)
        results.append(r)

    print('\n' + '=' * 60)
    print('结果汇总')
    print('=' * 60)
    print('%-28s %10s %10s' % ('组', '终点误差', '是否到达'))
    print('-' * 60)
    for r in results:
        err = '%.3f m' % r['error_m'] if r['error_m'] is not None else '无数据'
        print('%-28s %10s %10s' % (r['tag'], err, '是' if r['reached'] else '否'))
    print('-' * 60)

    ok = [r for r in results if r['error_m'] is not None]
    if len(ok) == 2:
        diff = ok[0]['error_m'] - ok[1]['error_m']
        better = ok[0]['tag'] if diff < 0 else ok[1]['tag']
        print('误差差值 %.3f m，更准的是：%s' % (abs(diff), better))
    return 0


if __name__ == '__main__':
    sys.exit(main())
