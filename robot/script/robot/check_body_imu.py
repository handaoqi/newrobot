#!/usr/bin/env python3
"""Check the native-rate body IMU stream without commanding robot motion."""

import argparse
import json
import math
import statistics
import time

import rclpy
from rclpy.qos import QoSProfile, ReliabilityPolicy
from sensor_msgs.msg import Imu


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--duration', type=float, default=3.0)
    parser.add_argument('--timeout', type=float, default=15.0)
    parser.add_argument('--min-rate', type=float, default=900.0)
    parser.add_argument('--max-age', type=float, default=0.20)
    parser.add_argument('--reference-topic', default='')
    parser.add_argument('--reference-offset', type=float, default=0.0,
                        help='Seconds the reference clock is ahead of the body clock')
    args = parser.parse_args()
    rclpy.init()
    node = rclpy.create_node('body_imu_check')
    samples = []
    reference = []

    def receive_reference(msg):
        stamp = msg.header.stamp.sec * 10**9 + msg.header.stamp.nanosec
        reference[:] = [(time.monotonic(), stamp)]

    def receive(msg):
        stamp = msg.header.stamp.sec * 10**9 + msg.header.stamp.nanosec
        values = [msg.linear_acceleration.x, msg.linear_acceleration.y,
                  msg.linear_acceleration.z, msg.angular_velocity.x,
                  msg.angular_velocity.y, msg.angular_velocity.z]
        received = time.monotonic()
        system_age = (time.time_ns() - stamp) / 1e9
        age = system_age
        if args.reference_topic:
            if not reference or received - reference[0][0] > args.max_age:
                return
            reference_received, reference_stamp = reference[0]
            age = ((reference_stamp - stamp) / 1e9 - args.reference_offset
                   + received - reference_received)
        samples.append((received, stamp, age,
                        msg.header.frame_id, all(math.isfinite(x) for x in values),
                        math.sqrt(sum(x*x for x in values[:3])), system_age))

    qos = QoSProfile(depth=1000, reliability=ReliabilityPolicy.BEST_EFFORT)
    node.create_subscription(Imu, '/imu/body', receive, qos)
    if args.reference_topic:
        node.create_subscription(Imu, args.reference_topic, receive_reference, qos)
    deadline = time.monotonic() + args.timeout
    try:
        while time.monotonic() < deadline:
            rclpy.spin_once(node, timeout_sec=0.1)
            if len(samples) > 1 and samples[-1][0] - samples[0][0] >= args.duration:
                break
    finally:
        node.destroy_node()
        rclpy.shutdown()

    result = {'topic': '/imu/body', 'samples': len(samples), 'ok': False}
    if len(samples) > 1:
        intervals = [(b[1] - a[1]) / 1e9 for a, b in zip(samples, samples[1:])]
        receive_span = samples[-1][0] - samples[0][0]
        source_span = (samples[-1][1] - samples[0][1]) / 1e9
        receive_hz = (len(samples) - 1) / receive_span
        source_hz = (len(samples) - 1) / source_span if source_span > 0 else 0.0
        ages = [row[2] for row in samples]
        monotonic = all(dt > 0 for dt in intervals)
        fresh = all(-args.max_age <= age <= args.max_age for age in ages)
        valid = all(row[3] == 'base_link' and row[4] for row in samples)
        ok = (receive_span >= args.duration and receive_hz >= args.min_rate
              and source_hz >= args.min_rate and monotonic and fresh and valid)
        result.update(ok=ok, receive_hz=round(receive_hz, 2),
                      source_hz=round(source_hz, 2), monotonic=monotonic,
                      interval_ms_median=round(statistics.median(intervals)*1000, 3),
                      interval_ms_max=round(max(intervals)*1000, 3),
                      age_ms_mean=round(statistics.mean(ages)*1000, 3),
                      age_ms_max=round(max(ages)*1000, 3),
                      system_age_ms_mean=round(statistics.mean(row[6] for row in samples)*1000, 3),
                      reference_topic=args.reference_topic or 'system_clock',
                      reference_offset_seconds=args.reference_offset,
                      acceleration_norm_mean=round(statistics.mean(row[5] for row in samples), 4))
    print(json.dumps(result, sort_keys=True))
    return 0 if result['ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
