"""Select LIO localization or independent body INS for the existing Nav2 interface."""

import copy
import json
import math
import time

import rclpy
from rclpy.node import Node
from rclpy.qos import QoSProfile, DurabilityPolicy
from geometry_msgs.msg import PoseWithCovarianceStamped
from nav_msgs.msg import Odometry
from robots_dog_msgs.msg import Localization
from std_msgs.msg import Bool, String
from std_srvs.srv import SetBool

from .source_alignment import apply_alignment, map_alignment, rotate_covariance


class NavigationSource(Node):
    def __init__(self):
        super().__init__('navigation_odometry_source')
        self.source = 'lio'
        self.fused_pose = None
        self.fused_time = self.automatic_status_time = 0.0
        self.automatic_status = {}
        self.alignment = None
        self.lio_pose = self.body_pose = self.lio_info = self.manual_pose = None
        self.lio_time = self.body_time = self.info_time = self.manual_time = 0.0
        self.last_info = 0.0
        self.lio_decision = {}
        self.body_generation = None
        self.body_state = 'unavailable'
        self.body_status_time = 0.0
        self.selected_generation = None
        self.body_time_offset = float(self.declare_parameter('body_time_offset_seconds', 37.0).value)
        self.max_xy_sigma = float(self.declare_parameter('max_xy_sigma', 0.8).value)
        self.odom_pub = self.create_publisher(Odometry, '/odom/localization_odom', 20)
        self.info_pub = self.create_publisher(Localization, '/localization_info', 20)
        self.decision_pub = self.create_publisher(String, '/localization/decision', 10)
        qos = QoSProfile(depth=1, durability=DurabilityPolicy.TRANSIENT_LOCAL)
        self.status_pub = self.create_publisher(String, '/navigation/odometry_source', qos)
        self.automatic_active_pub = self.create_publisher(Bool, '/navigation/automatic_active', qos)
        self.create_subscription(Odometry, '/odom/navigation_fused', self.receive_fused, 20)
        self.create_subscription(String, '/navigation/automatic_status', self.receive_automatic_status, 10)
        self.create_subscription(Odometry, '/odom/lio_localization', self.receive_lio, 20)
        self.create_subscription(Localization, '/localization/lio_info', self.receive_info, 20)
        self.create_subscription(String, '/localization/lio_decision', self.receive_decision, 10)
        self.create_subscription(Odometry, '/odom/body_imu_ins', self.receive_body, 20)
        self.create_subscription(String, '/body_imu_navigation/status', self.receive_body_status, 10)
        self.create_subscription(PoseWithCovarianceStamped, '/initialpose', self.receive_initial_pose, 10)
        self.create_service(SetBool, '/navigation/select_body_imu', self.select_source)
        self.create_service(SetBool, '/navigation/select_automatic', self.select_automatic)
        self.create_timer(0.1, self.watchdog)
        self.publish_status()

    def receive_lio(self, message):
        self.lio_pose, self.lio_time = message, time.monotonic()
        if self.source == 'lio':
            self.odom_pub.publish(message)

    def automatic_ready(self):
        now = time.monotonic()
        return bool(self.automatic_status.get('ready') is True
                    and now-self.automatic_status_time <= .3
                    and self.fused_pose is not None and now-self.fused_time <= .2)

    def receive_automatic_status(self, message):
        try:
            status = json.loads(message.data)
            if not isinstance(status, dict):
                return
            self.automatic_status = status
            self.automatic_status_time = time.monotonic()
        except (ValueError, TypeError):
            return

    def receive_fused(self, message):
        self.fused_pose, self.fused_time = message, time.monotonic()
        if self.source != 'automatic' or not self.automatic_ready():
            return
        self.odom_pub.publish(message)
        info = Localization()
        info.header = message.header
        info.type, info.status, info.coord_type = 'body_fused', 3, 0
        info.pos.x = message.pose.pose.position.x
        info.pos.y = message.pose.pose.position.y
        info.pos.z = message.pose.pose.position.z
        q = message.pose.pose.orientation
        info.rpy.z = math.atan2(2*(q.w*q.z+q.x*q.y), 1-2*(q.y*q.y+q.z*q.z))
        info.vel, info.gyro = message.twist.twist.linear, message.twist.twist.angular
        info.speed = math.hypot(info.vel.x, info.vel.y)
        self.info_pub.publish(info)

    def select_automatic(self, request, response):
        if request.data:
            if not self.automatic_ready():
                response.message = 'Automatic navigation is not calibrated, synchronized or anchored'
                return response
            self.source = 'automatic'
        else:
            self.source = 'lio'
        response.success = True
        response.message = f'Navigation odometry source: {self.source}'
        self.publish_status()
        return response

    def receive_info(self, message):
        self.lio_info, self.info_time = message, time.monotonic()
        if self.source == 'lio':
            self.info_pub.publish(message)

    def receive_decision(self, message):
        try:
            payload = json.loads(message.data)
            if not isinstance(payload, dict):
                return
            self.lio_decision = payload
        except (ValueError, TypeError):
            return
        if self.source == 'lio':
            self.decision_pub.publish(message)

    def body_ready(self):
        now = time.monotonic()
        if (self.body_state != 'ready' or now-self.body_status_time > 1.5
                or self.body_generation is None or self.body_pose is None
                or now-self.body_time > 0.2):
            return False
        cov = self.body_pose.pose.covariance
        return bool(all(math.isfinite(v) and v >= 0 for v in (cov[0], cov[7], cov[35]))
                and max(cov[0], cov[7]) <= self.max_xy_sigma**2
                    and cov[35] <= math.radians(15)**2)

    def receive_body_status(self, message):
        try:
            status = json.loads(message.data)
            self.body_generation = int(status['generation'])
            self.body_state = str(status['state'])
            self.body_status_time = time.monotonic()
        except (ValueError, KeyError, TypeError):
            return

    def selected_body_ready(self):
        return (self.body_ready() and self.alignment is not None
                and self.body_generation == self.selected_generation)

    def lio_ready(self):
        now = time.monotonic()
        return (self.lio_pose is not None and now-self.lio_time <= 0.3
                and self.lio_info is not None and self.lio_info.status == 3
                and now-self.info_time <= 1.0)

    def receive_initial_pose(self, message):
        pose = message.pose.pose
        if message.header.frame_id != 'map' or not all(math.isfinite(v) for v in (
                pose.position.x, pose.position.y, pose.orientation.x, pose.orientation.y,
                pose.orientation.z, pose.orientation.w)) or sum(
                v*v for v in (pose.orientation.x, pose.orientation.y,
                              pose.orientation.z, pose.orientation.w)) < 0.25:
            return
        self.manual_pose, self.manual_time = pose, time.monotonic()
        if self.source == 'body_imu' and self.body_ready():
            self.alignment = map_alignment(pose, self.body_pose.pose.pose)
            self.selected_generation = self.body_generation

    def select_source(self, request, response):
        if request.data:
            if not self.body_ready():
                response.message = 'Body INS unavailable, uncalibrated, or covariance exceeds the limit'
                return response
            if self.source != 'body_imu' or self.selected_generation != self.body_generation:
                if self.lio_ready():
                    seed = self.lio_pose.pose.pose
                elif self.manual_pose is not None and time.monotonic()-self.manual_time <= 30:
                    seed = self.manual_pose
                else:
                    response.message = 'A trusted map pose or a recent /initialpose is required'
                    return response
                self.alignment = map_alignment(seed, self.body_pose.pose.pose)
                self.selected_generation = self.body_generation
            self.source = 'body_imu'
        else:
            if not self.lio_ready():
                response.message = 'LIO localization is not ready'
                return response
            self.source = 'lio'
        response.success = True
        response.message = f'Navigation odometry source: {self.source}'
        self.publish_status()
        return response

    def receive_body(self, message):
        if self.source == 'body_imu' and time.monotonic()-self.body_time > 0.2:
            self.selected_generation = None
        self.body_pose, self.body_time = message, time.monotonic()
        if self.source != 'body_imu' or not self.selected_body_ready():
            return
        output = copy.deepcopy(message)
        x, y, yaw = apply_alignment(self.alignment, message.pose.pose)
        output.header.frame_id = 'map'
        stamp = message.header.stamp.sec*10**9+message.header.stamp.nanosec
        output.header.stamp = rclpy.time.Time(
            nanoseconds=stamp+round(self.body_time_offset*1e9)).to_msg()
        output.pose.pose.position.x, output.pose.pose.position.y = x, y
        output.pose.pose.position.z = 0.0
        output.pose.pose.orientation.x = output.pose.pose.orientation.y = 0.0
        output.pose.pose.orientation.z, output.pose.pose.orientation.w = math.sin(yaw/2), math.cos(yaw/2)
        # Rotate the planar pose covariance into map coordinates.
        output.pose.covariance = rotate_covariance(message.pose.covariance, self.alignment[2])
        self.odom_pub.publish(output)
        now = time.monotonic()
        if now-self.last_info >= 0.1:
            info = Localization()
            info.header = output.header
            info.type, info.status, info.coord_type = 'body_imu_ins', 3, 0
            info.pos.x, info.pos.y = x, y
            info.rpy.z = yaw
            info.vel = output.twist.twist.linear
            info.gyro = output.twist.twist.angular
            info.speed = math.hypot(info.vel.x, info.vel.y)
            self.info_pub.publish(info)
            self.last_info = now

    def publish_status(self):
        ready = (self.automatic_ready() if self.source == 'automatic' else
                 self.selected_body_ready() if self.source == 'body_imu' else self.lio_ready())
        self.automatic_active_pub.publish(Bool(data=self.source == 'automatic'))
        self.status_pub.publish(String(data=json.dumps(
            {'source': self.source, 'ready': ready,
             'odometry_topic': '/odom/localization_odom',
             'body_imu_topic': '/odom/body_imu_ins', 'automatic_fallback': False})))
        if self.source == 'automatic':
            decision = dict(self.automatic_status)
            decision.update(active_source='body_fused', continuous_source='body_fused',
                            navigation_strategy='imu_waypoint_auto', policy_source_ready=ready,
                            sample_age_seconds=time.monotonic()-self.fused_time,
                            lio_motion_anomaly=False, correction_smoothing_active=False)
            self.decision_pub.publish(String(data=json.dumps(decision)))
        if self.source == 'body_imu':
            # Inertial dead reckoning is not a new absolute map observation.
            decision = dict(self.lio_decision)
            decision.update(active_source='body_imu_ins', continuous_source='body_imu_ins',
                            body_imu_healthy=ready, body_imu_map_aligned=self.alignment is not None,
                            body_imu_sample_age_seconds=time.monotonic()-self.body_time,
                            body_imu_reported_at_unix=time.time(),
                            sample_age_seconds=time.monotonic()-self.body_time,
                            absolute_stable=False, lio_primary=False, policy_source_ready=ready,
                            correction_smoothing_active=False, lio_motion_anomaly=False,
                            rtk_usable=False, rtk_good_for_navigation=False,
                            rtk_position_good_for_navigation=False, ndt_healthy=False)
            self.decision_pub.publish(String(data=json.dumps(decision)))

    def watchdog(self):
        if self.source == 'automatic' and not self.automatic_ready():
            info = Localization()
            info.header.frame_id = 'map'
            info.header.stamp = self.get_clock().now().to_msg()
            info.type, info.status = 'body_fused', 2
            self.info_pub.publish(info)
        if self.source == 'body_imu' and not self.selected_body_ready():
            if time.monotonic()-self.body_time > 0.2:
                self.selected_generation = None
            info = Localization()
            info.header.frame_id = 'map'
            info.header.stamp = self.get_clock().now().to_msg()
            info.type, info.status = 'body_imu_ins', 4
            self.info_pub.publish(info)
        self.publish_status()


def main():
    rclpy.init()
    node = NavigationSource()
    try:
        rclpy.spin(node)
    except (KeyboardInterrupt, rclpy.executors.ExternalShutdownException):
        pass
    finally:
        node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()
