#!/usr/bin/env python3
"""Select the running navigation pose source without sending motion commands."""
import sys
import time
import rclpy
from std_srvs.srv import SetBool, Trigger


def main():
    rclpy.init(args=[])
    node = rclpy.create_node('select_navigation_source')
    client = node.create_client(SetBool, '/navigation/select_body_imu')
    try:
        if not client.wait_for_service(timeout_sec=8):
            raise RuntimeError('Navigation source selector is not running')
        use_body = sys.argv[1] == 'true'
        reset = False
        deadline = time.monotonic()+15
        while True:
            future = client.call_async(SetBool.Request(data=use_body))
            rclpy.spin_until_future_complete(node, future, timeout_sec=5)
            if not future.done():
                raise RuntimeError('Navigation source selection timed out')
            result = future.result()
            if result.success or not use_body or not result.message.startswith('Body INS'):
                print(result.message)
                return 0 if result.success else 1
            if not reset:
                reset_client = node.create_client(Trigger, '/body_imu_navigation/reset')
                if not reset_client.wait_for_service(timeout_sec=3):
                    raise RuntimeError('Independent body INS reset service unavailable')
                reset_future = reset_client.call_async(Trigger.Request())
                rclpy.spin_until_future_complete(node, reset_future, timeout_sec=3)
                if not reset_future.done() or not reset_future.result().success:
                    raise RuntimeError('Independent body INS could not be reset')
                print(reset_future.result().message, flush=True)
                reset = True
            if time.monotonic() >= deadline:
                print(result.message)
                return 1
            rclpy.spin_once(node, timeout_sec=0.2)
    except RuntimeError as exc:
        print(f'ERROR: {exc}', file=sys.stderr)
        return 1
    finally:
        node.destroy_node()
        rclpy.shutdown()


if __name__ == '__main__':
    raise SystemExit(main())
