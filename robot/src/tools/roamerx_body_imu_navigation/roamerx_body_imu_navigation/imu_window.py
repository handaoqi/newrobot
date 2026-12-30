"""Bounded mean resampling before attitude filtering; no motion integration."""

from copy import deepcopy
import math


class ImuWindow:
    def __init__(self, duration_ns=10_000_000):
        self.duration_ns = duration_ns
        self.samples = []

    def add(self, message):
        stamp = message.header.stamp.sec*10**9+message.header.stamp.nanosec
        a, g = message.linear_acceleration, message.angular_velocity
        values = (a.x, a.y, a.z, g.x, g.y, g.z)
        if stamp <= 0 or not all(math.isfinite(value) for value in values):
            self.samples.clear()
            return None
        if self.samples and (stamp <= self.samples[-1][0] or stamp-self.samples[-1][0] > 200_000_000
                             or self.samples[-1][1].header.frame_id != message.header.frame_id):
            self.samples.clear()
        self.samples.append((stamp, message, values))
        if len(self.samples) > 64:
            self.samples = self.samples[-64:]
        if stamp-self.samples[0][0] < self.duration_ns or len(self.samples) < 2:
            return None
        samples, self.samples = self.samples, []
        result = deepcopy(message)
        middle = (samples[0][0]+stamp)//2
        result.header.stamp.sec, result.header.stamp.nanosec = divmod(middle, 10**9)
        count = len(samples)
        means = [sum(sample[2][axis] for sample in samples)/count for axis in range(6)]
        result.linear_acceleration.x, result.linear_acceleration.y, result.linear_acceleration.z = means[:3]
        result.angular_velocity.x, result.angular_velocity.y, result.angular_velocity.z = means[3:]
        for axis in range(6):
            variance = sum((sample[2][axis]-means[axis])**2 for sample in samples)/(count-1)
            covariance = result.linear_acceleration_covariance if axis < 3 else result.angular_velocity_covariance
            index = (axis % 3)*4
            covariance[index] = max(covariance[index], variance)/count
        return result


def main():
    import rclpy
    from rclpy.node import Node
    from rclpy.qos import qos_profile_sensor_data
    from sensor_msgs.msg import Imu

    rclpy.init()
    node = Node('bmi088_geo_window')
    window = ImuWindow()
    publisher = node.create_publisher(Imu, '/imu/bmi088/windowed', qos_profile_sensor_data)

    def receive(message):
        result = window.add(message)
        if result is not None:
            publisher.publish(result)

    node.create_subscription(Imu, '/imu/bmi088', receive, qos_profile_sensor_data)
    try:
        rclpy.spin(node)
    except (KeyboardInterrupt, rclpy.executors.ExternalShutdownException):
        pass
    finally:
        node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()
