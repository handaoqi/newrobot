"""Calibrate body IMU data for robot_localization; preserve raw /imu/body."""

import json
import math
import time

import rclpy
from rclpy.node import Node
from rclpy.qos import QoSProfile, ReliabilityPolicy
from nav_msgs.msg import Odometry
from geometry_msgs.msg import TwistWithCovarianceStamped
from robot_localization.srv import SetPose
from sensor_msgs.msg import Imu
from std_msgs.msg import String
from std_srvs.srv import Trigger

from .calibration import StationaryCalibration, gravity_in_body
from .stationary import StationaryWindow


class InertialInput(Node):
    def __init__(self, sensor='body'):
        bmi088 = sensor == 'bmi088'
        super().__init__('bmi088_geo_inertial_input' if bmi088 else 'body_imu_inertial_input')
        self.sensor = sensor
        self.source = 'bmi088_ins' if bmi088 else 'body_imu_ins'
        self.base_frame = 'bmi088_link' if bmi088 else 'base_link'
        self.odom_frame = 'bmi088_odom' if bmi088 else 'body_imu_odom'
        self.status_topic = '/bmi088_geolocation/status' if bmi088 else '/body_imu_navigation/status'
        self.mounting_calibrated = self.declare_parameter('mounting_calibrated', False).value if bmi088 else True
        self.mounting_yaw_deg = self.declare_parameter('mounting_yaw_deg', 0.0).value if bmi088 else 0.0
        self.calibration = StationaryCalibration(min_samples=240 if bmi088 else 540)
        self.stationary_window = StationaryWindow()
        self.stationary = False
        self.last_receive = 0.0
        self.activation_ns = 0
        self.active = False
        self.generation = 0
        self.reset_future = None
        self.input_count = 0
        self.last_report_count = 0
        self.last_report = time.monotonic()
        self.filtered_pub = self.create_publisher(Imu, '/imu/bmi088/inertial_input' if bmi088 else '/imu/body/inertial_input', 1000)
        self.odom_pub = self.create_publisher(Odometry, '/odom/bmi088_ins' if bmi088 else '/odom/body_imu_ins', 20)
        self.status_pub = self.create_publisher(String, self.status_topic, 10)
        self.zero_velocity_pub = self.create_publisher(
            TwistWithCovarianceStamped, '/bmi088_geolocation/zero_velocity', 10) if bmi088 else None
        self.reset_client = self.create_client(SetPose, '/bmi088_geo_filter/set_pose' if bmi088 else '/body_imu_filter/set_pose')
        qos = QoSProfile(depth=1000, reliability=ReliabilityPolicy.BEST_EFFORT)
        self.create_subscription(Imu, '/imu/bmi088/oriented' if bmi088 else '/imu/body/windowed', self.receive_imu, qos)
        self.create_subscription(Odometry, '/odometry/bmi088_geo_filter' if bmi088 else '/odometry/body_imu_filter', self.receive_odometry, 20)
        self.create_service(Trigger, '/bmi088_geolocation/reset' if bmi088 else '/body_imu_navigation/reset', self.request_reset)
        self.create_timer(1.0, self.report)

    def reset_calibration(self, reason='requested'):
        if self.active:
            self.get_logger().warning(f'{self.source} calibration reset: {reason}')
        self.calibration.reset()
        self.stationary_window.reset()
        self.stationary = False
        self.active = False
        if self.reset_future is not None:
            self.reset_future.cancel()
            self.reset_future = None

    def request_reset(self, request, response):
        if self.sensor == 'bmi088' and (
                not self.active or not self.stationary or time.monotonic()-self.last_receive > .2):
            response.success = False
            response.message = 'BMI088 reset requires fresh IMU data and a stationary robot for at least one second'
            return response
        if not self.reset_client.service_is_ready():
            response.success = False
            response.message = 'Inertial filter reset service is unavailable'
            return response
        self.reset_calibration()
        self.report()
        response.success = True
        response.message = f'{self.source} reset; keep stationary for three seconds before selection'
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
            if source.header.frame_id != self.base_frame or source.orientation_covariance[0] < 0:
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
                request.pose.header.frame_id = self.odom_frame
                request.pose.header.stamp = rclpy.time.Time(nanoseconds=mapped_ns).to_msg()
                request.pose.pose.pose.orientation.w = 1.0
                if self.sensor == 'bmi088':
                    # Preserve measured sensor tilt while defining a relative zero-yaw origin.
                    norm = math.sqrt(q.x*q.x+q.y*q.y+q.z*q.z+q.w*q.w)
                    x, y, z, w = q.x/norm, q.y/norm, q.z/norm, q.w/norm
                    yaw = math.atan2(2*(w*z+x*y), 1-2*(y*y+z*z))
                    c, s = math.cos(yaw/2), math.sin(yaw/2)
                    target = request.pose.pose.pose.orientation
                    target.x, target.y = c*x+s*y, c*y-s*x
                    target.z, target.w = c*z-s*w, c*w+s*z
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
                f'{self.source} calibrated with {self.calibration.count} samples; '
                f'local clock offset={self.calibration.offset_ns/1e9:.6f}s')
            self.report()
        gravity = gravity_in_body((q.x, q.y, q.z, q.w))
        values = ([a-g-b for a, g, b in zip(acceleration, gravity, self.calibration.mean[:3])]
                  + [v-b for v, b in zip(gyro, self.calibration.mean[3:])])
        message = Imu()
        message.header.frame_id = self.base_frame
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
        if self.zero_velocity_pub is not None:
            self.stationary = self.stationary_window.add(mapped_ns/1e9, values[:3], values[3:])
            if self.stationary:
                zero = TwistWithCovarianceStamped()
                zero.header = message.header
                for index in range(6):
                    zero.twist.covariance[index*7] = .0001 if index < 3 else 1.0
                self.zero_velocity_pub.publish(zero)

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
        payload = {'source': self.source, 'sensor': 'BMI088' if self.sensor == 'bmi088' else 'body', 'state': state,
                   'odometry_frame': self.odom_frame,
                   'heading_reference': 'sensor_x' if self.sensor == 'bmi088' and not self.mounting_calibrated else 'body',
                   'body_heading_offset_rad': math.radians(self.mounting_yaw_deg) if self.mounting_calibrated else None,
                   'generation': self.generation,
                   'stationary': self.stationary if self.sensor == 'bmi088' else None,
                   'samples': self.calibration.count,
                   'input_hz': round((self.input_count-self.last_report_count)/(now-self.last_report), 1),
                   'clock_offset_seconds': None if self.calibration.offset_ns is None
                   else self.calibration.offset_ns/1e9}
        self.status_pub.publish(String(data=json.dumps(payload)))
        self.last_report_count, self.last_report = self.input_count, now


def main(sensor='body'):
    rclpy.init()
    node = InertialInput(sensor=sensor)
    try:
        rclpy.spin(node)
    except (KeyboardInterrupt, rclpy.executors.ExternalShutdownException):
        pass
    finally:
        node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()


def bmi088_main():
    main(sensor='bmi088')
