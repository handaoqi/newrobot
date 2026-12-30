"""Exercise BMI088 display odometry with the real filters in an isolated domain."""

import json
import math
import os
import signal
import subprocess
import time

import pytest

rclpy = pytest.importorskip('rclpy')
from nav_msgs.msg import Odometry
from geometry_msgs.msg import TwistWithCovarianceStamped
from rclpy.node import Node
from rclpy.qos import qos_profile_sensor_data
from sensor_msgs.msg import Imu
from std_msgs.msg import String
from std_srvs.srv import Trigger
from tf2_msgs.msg import TFMessage


def test_bmi088_raw_imu_to_display_odometry_never_publishes_navigation_or_tf(monkeypatch, tmp_path):
    monkeypatch.setenv('ROS_DOMAIN_ID', '125')
    monkeypatch.setenv('RMW_IMPLEMENTATION', 'rmw_zenoh_cpp')
    monkeypatch.setenv('ROS_LOG_DIR', str(tmp_path/'ros'))
    log = (tmp_path/'bmi088.log').open('w')
    process = subprocess.Popen(
        ['ros2', 'launch', 'roamerx_body_imu_navigation', 'bmi088_geolocation.launch.py'],
        stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
    rclpy.init(args=[])
    probe = Node('bmi088_geolocation_test')
    poses, statuses, navigation, transforms, zeros = [], [], [], [], []
    probe.create_subscription(TwistWithCovarianceStamped, '/bmi088_geolocation/zero_velocity', zeros.append, 100)
    probe.create_subscription(Odometry, '/odom/bmi088_ins', poses.append, 100)
    probe.create_subscription(String, '/bmi088_geolocation/status', lambda msg: statuses.append(json.loads(msg.data)), 10)
    probe.create_subscription(Odometry, '/odom/localization_odom', navigation.append, 10)
    probe.create_subscription(TFMessage, '/tf', transforms.append, 10)
    publisher = probe.create_publisher(Imu, '/imu/bmi088', qos_profile_sensor_data)
    reset = probe.create_client(Trigger, '/bmi088_geolocation/reset')
    state = {'publish': True, 'yaw_rate': 0.0}

    def publish():
        if not state['publish']:
            return
        msg = Imu()
        msg.header.frame_id = 'bmi088_link'
        msg.header.stamp = rclpy.time.Time(nanoseconds=probe.get_clock().now().nanoseconds+4_000_000_000).to_msg()
        msg.orientation_covariance[0] = -1.0
        msg.linear_acceleration.z = 9.85
        msg.linear_acceleration.x = .02
        msg.angular_velocity.z = state['yaw_rate']
        for index in range(3):
            msg.linear_acceleration_covariance[index*4] = .01
            msg.angular_velocity_covariance[index*4] = .0001
        publisher.publish(msg)

    probe.create_timer(.00125, publish)

    def spin(seconds):
        deadline = time.monotonic()+seconds
        while time.monotonic() < deadline:
            rclpy.spin_once(probe, timeout_sec=.01)

    try:
        deadline = time.monotonic()+18
        while time.monotonic() < deadline and not poses:
            spin(.2)
        assert poses, (tmp_path/'bmi088.log').read_text()[-5000:]
        assert statuses[-1]['source'] == 'bmi088_ins'
        assert statuses[-1]['sensor'] == 'BMI088'
        assert statuses[-1]['heading_reference'] == 'sensor_x'
        assert statuses[-1]['body_heading_offset_rad'] is None
        assert poses[-1].header.frame_id == 'bmi088_odom'
        assert poses[-1].child_frame_id == 'bmi088_link'
        assert abs(poses[-1].pose.pose.position.x) < .05
        spin(8)
        assert zeros
        assert statuses[-1]['stationary'] is True
        assert max(poses[-1].pose.covariance[0], poses[-1].pose.covariance[7]) < .64
        assert abs(poses[-1].twist.twist.linear.x) < .03
        generation = statuses[-1]['generation']
        request = reset.call_async(Trigger.Request())
        spin(.3)
        assert request.done() and request.result().success
        assert statuses[-1]['state'] == 'calibrating'
        deadline = time.monotonic()+8
        while time.monotonic() < deadline and statuses[-1]['generation'] == generation:
            spin(.2)
        assert statuses[-1]['generation'] == generation+1
        assert statuses[-1]['state'] == 'ready'
        assert abs(poses[-1].pose.pose.position.x) < .05
        state['yaw_rate'] = .2
        spin(1)
        assert statuses[-1]['stationary'] is False
        request = reset.call_async(Trigger.Request())
        spin(.2)
        assert request.done() and not request.result().success
        assert statuses[-1]['generation'] == generation+1
        zero_count = len(zeros)
        spin(.3)
        assert len(zeros) == zero_count
        q = poses[-1].pose.pose.orientation
        yaw = math.atan2(2*(q.w*q.z+q.x*q.y), 1-2*(q.y*q.y+q.z*q.z))
        assert yaw > .05
        state['publish'] = False
        spin(.5)
        before = len(poses)
        spin(1.1)
        assert len(poses) == before
        assert statuses[-1]['state'] == 'unavailable'
        assert navigation == []
        assert transforms == []
    finally:
        probe.destroy_node()
        rclpy.shutdown()
        os.killpg(process.pid, signal.SIGINT)
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait(timeout=3)
        log.close()
