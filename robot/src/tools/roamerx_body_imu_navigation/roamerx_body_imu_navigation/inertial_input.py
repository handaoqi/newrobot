"""Calibrate body IMU data for robot_localization; preserve raw /imu/body."""

import json
import math
import time

import rclpy
from rclpy.node import Node
from rclpy.qos import QoSProfile, ReliabilityPolicy
from nav_msgs.msg import Odometry
from robot_localization.srv import SetPose
from sensor_msgs.msg import Imu
from std_msgs.msg import String
from std_srvs.srv import Trigger

from .calibration import StationaryCalibration, gravity_in_body


class InertialInput(Node):
    def __init__(self):
        super().__init__('body_imu_inertial_input')
        self.calibration = StationaryCalibration(min_samples=540)
        self.last_receive = 0.0
        self.activation_ns = 0
        self.active = False
        self.generation = 0
        self.reset_future = None
        self.input_count = 0
        self.last_report_count = 0
        self.last_report = time.monotonic()
        self.filtered_pub = self.create_publisher(Imu, '/imu/body/inertial_input', 1000)
        self.odom_pub = self.create_publisher(Odometry, '/odom/body_imu_ins', 20)
        self.status_pub = self.create_publisher(String, '/body_imu_navigation/status', 10)
        self.reset_client = self.create_client(SetPose, '/body_imu_filter/set_pose')
        qos = QoSProfile(depth=1000, reliability=ReliabilityPolicy.BEST_EFFORT)
        self.create_subscription(Imu, '/imu/body/windowed', self.receive_imu, qos)
        self.create_subscription(Odometry, '/odometry/body_imu_filter', self.receive_odometry, 20)
        self.create_service(Trigger, '/body_imu_navigation/reset', self.request_reset)
        self.create_timer(1.0, self.report)

    def reset_calibration(self, reason='requested'):
        if self.active:
            self.get_logger().warning(f'Body INS calibration reset: {reason}')
        self.calibration.reset()
        self.active = False
        if self.reset_future is not None:
            self.reset_future.cancel()
            self.reset_future = None

    def request_reset(self, request, response):
        self.reset_calibration()
        response.success = True
        response.message = 'Body INS reset; keep stationary for three seconds before selection'
        return response

    def receive_imu(self, source):
        received = time.monotonic()
        if self.last_receive and received-self.last_receive > 0.2:
            self.reset_calibration(f'receive gap {received-self.last_receive:.3f}s')
        stamp = source.header.stamp.sec*10**9+source.header.stamp.nanosec
        if self.calibration.last_stamp is not None and stamp <= self.calibration.last_stamp:
            return
        now_ns = self.get_clock().now().nanoseconds
        acceleration = (source.linear_acceleration.x, source.linear_acceleration.y,
                        source.linear_acceleration.z)
        gyro = (source.angular_velocity.x, source.angular_velocity.y, source.angular_velocity.z)
        q = source.orientation
        try:
            if source.header.frame_id != 'base_link' or source.orientation_covariance[0] < 0:
                return
            ready = self.calibration.add(stamp, now_ns, acceleration, gyro, (q.x, q.y, q.z, q.w))
        except ValueError:
            return
        self.last_receive = received
        self.input_count += 1
        if not ready:
            self.active = False
            return
        mapped_ns = stamp+self.calibration.offset_ns
        if abs(now_ns-mapped_ns) > 200_000_000:
            self.reset_calibration(f'clock residual {(now_ns-mapped_ns)/1e9:.3f}s')
            return
        if not self.active:
            if self.reset_future is None:
                if not self.reset_client.service_is_ready():
                    return
                request = SetPose.Request()
                request.pose.header.frame_id = 'body_imu_odom'
                request.pose.header.stamp = rclpy.time.Time(nanoseconds=mapped_ns).to_msg()
                request.pose.pose.pose.orientation.w = 1.0
                for index in range(6):
                    request.pose.pose.covariance[index*7] = 0.001
                self.reset_future = self.reset_client.call_async(request)
                return
            if not self.reset_future.done():
                return
            try:
                self.reset_future.result()
            except Exception as exc:
                self.get_logger().error(f'Cannot reset inertial filter: {exc}')
                self.reset_future = None
                return
            self.reset_future = None
            self.active = True
            self.generation += 1
            self.activation_ns = mapped_ns
            self.get_logger().info(
                f'Body INS calibrated with {self.calibration.count} samples; '
                f'local clock offset={self.calibration.offset_ns/1e9:.6f}s')
            self.report()
        gravity = gravity_in_body((q.x, q.y, q.z, q.w))
        values = ([a-g-b for a, g, b in zip(acceleration, gravity, self.calibration.mean[:3])]
                  + [v-b for v, b in zip(gyro, self.calibration.mean[3:])])
        message = Imu()
        message.header.frame_id = 'base_link'
        message.header.stamp = rclpy.time.Time(nanoseconds=mapped_ns).to_msg()
        norm = math.sqrt(q.x*q.x+q.y*q.y+q.z*q.z+q.w*q.w)
        message.orientation.x, message.orientation.y = q.x/norm, q.y/norm
        message.orientation.z, message.orientation.w = q.z/norm, q.w/norm
        message.linear_acceleration.x, message.linear_acceleration.y, message.linear_acceleration.z = values[:3]
        message.angular_velocity.x, message.angular_velocity.y, message.angular_velocity.z = values[3:]
        for index in range(3):
            message.orientation_covariance[index*4] = 0.001 if index < 2 else 0.05
            message.linear_acceleration_covariance[index*4] = max(0.0025, self.calibration.variance[index])
            message.angular_velocity_covariance[index*4] = max(0.00001, self.calibration.variance[index+3])
        self.filtered_pub.publish(message)

    def receive_odometry(self, message):
        if not self.active or time.monotonic()-self.last_receive > 0.2:
            return
        stamp = message.header.stamp.sec*10**9+message.header.stamp.nanosec
        if stamp < self.activation_ns or abs(self.get_clock().now().nanoseconds-stamp) > 200_000_000:
            return
        if not all(math.isfinite(v) for v in (
                message.pose.pose.position.x, message.pose.pose.position.y,
                message.pose.pose.orientation.z, message.pose.pose.orientation.w)):
            return
        # The filter uses NX time internally. Restore source UTC on its public output.
        message.header.stamp = rclpy.time.Time(
            nanoseconds=stamp-self.calibration.offset_ns).to_msg()
        self.odom_pub.publish(message)

    def report(self):
        now = time.monotonic()
        state = 'ready' if self.active else 'calibrating'
        if not self.last_receive or now-self.last_receive > 0.2:
            state = 'unavailable'
        payload = {'source': 'body_imu_ins', 'state': state,
                   'generation': self.generation,
                   'samples': self.calibration.count,
                   'input_hz': round((self.input_count-self.last_report_count)/(now-self.last_report), 1),
                   'clock_offset_seconds': None if self.calibration.offset_ns is None
                   else self.calibration.offset_ns/1e9}
        self.status_pub.publish(String(data=json.dumps(payload)))
        self.last_report_count, self.last_report = self.input_count, now


def main():
    rclpy.init()
    node = InertialInput()
    try:
        rclpy.spin(node)
    except (KeyboardInterrupt, rclpy.executors.ExternalShutdownException):
        pass
    finally:
        node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()
