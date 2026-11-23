"""Exercise the real EKF and selector in an isolated ROS domain, without hardware."""

import math
import os
import signal
import subprocess
import time
import json
from types import SimpleNamespace

import pytest

rclpy = pytest.importorskip('rclpy')
from geometry_msgs.msg import PoseWithCovarianceStamped
from nav_msgs.msg import Odometry
from robots_dog_msgs.msg import Localization
from sensor_msgs.msg import Imu
from std_srvs.srv import SetBool
from rclpy.executors import SingleThreadedExecutor
from rclpy.node import Node

from roamerx_body_imu_navigation.inertial_input import InertialInput
from roamerx_body_imu_navigation.navigation_source import NavigationSource


def test_numpy_covariance_readiness_is_json_serializable():
    import numpy as np
    selector = object.__new__(NavigationSource)
    selector.body_state = 'ready'
    selector.body_status_time = selector.body_time = time.monotonic()
    selector.body_generation = 1
    selector.max_xy_sigma = 0.8
    selector.body_pose = SimpleNamespace(pose=SimpleNamespace(covariance=np.full(36, 0.01)))
    ready = selector.body_ready()
    assert type(ready) is bool
    assert json.loads(json.dumps({'ready': ready})) == {'ready': True}


def test_native_imu_independent_ekf_selection_and_outage(monkeypatch, tmp_path):
    monkeypatch.setenv('ROS_DOMAIN_ID', '124')
    monkeypatch.setenv('RMW_IMPLEMENTATION', 'rmw_zenoh_cpp')
    monkeypatch.setenv('ROS_LOG_DIR', str(tmp_path/'ros'))
    config = os.path.join(os.path.dirname(__file__), '..', 'config', 'body_imu_ekf.yaml')
    log = (tmp_path/'filter.log').open('w')
    process = subprocess.Popen(
        ['ros2', 'run', 'robot_localization', 'ekf_node', '--ros-args',
         '-r', '__node:=body_imu_filter', '--params-file', config,
         '-r', 'odometry/filtered:=/odometry/body_imu_filter',
         '-r', 'set_pose:=/body_imu_filter/set_pose'],
        stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
    rclpy.init(args=[])
    input_node = InertialInput()
    selector = NavigationSource()
    probe = Node('body_imu_integration_probe')
    executor = SingleThreadedExecutor()
    for node in (input_node, selector, probe):
        executor.add_node(node)
    body = []
    navigation = []
    statuses = []
    transforms = []
    from tf2_msgs.msg import TFMessage
    probe.create_subscription(TFMessage, '/tf', transforms.append, 10)
    probe.create_subscription(Odometry, '/odom/body_imu_ins', body.append, 100)
    probe.create_subscription(Odometry, '/odom/localization_odom', navigation.append, 100)
    probe.create_subscription(Localization, '/localization_info', statuses.append, 100)
    imu_pub = probe.create_publisher(Imu, '/imu/body/windowed', 200)
    lio_pub = probe.create_publisher(Odometry, '/odom/lio_localization', 10)
    info_pub = probe.create_publisher(Localization, '/localization/lio_info', 10)
    client = probe.create_client(SetBool, '/navigation/select_body_imu')
    state = {'publish': True, 'acceleration': 0.0, 'lio_x': 12.0}

    def send_imu():
        if not state['publish']:
            return
        msg = Imu()
        msg.header.frame_id = 'base_link'
        msg.header.stamp = rclpy.time.Time(nanoseconds=time.time_ns()+2_240_000_000).to_msg()
        msg.orientation.w = 1.0
        msg.linear_acceleration.x = 0.03+state['acceleration']
        msg.linear_acceleration.y, msg.linear_acceleration.z = -0.04, 9.93
        msg.angular_velocity.x, msg.angular_velocity.y, msg.angular_velocity.z = 0.003, -0.002, 0.004
        imu_pub.publish(msg)

    def send_lio():
        msg = Odometry()
        msg.header.frame_id, msg.child_frame_id = 'map', 'base_link'
        msg.header.stamp = rclpy.time.Time(nanoseconds=time.time_ns()+39_240_000_000).to_msg()
        msg.pose.pose.position.x, msg.pose.pose.position.y = state['lio_x'], -4.0
        msg.pose.pose.orientation.w = 1.0
        lio_pub.publish(msg)
        info = Localization()
        info.header, info.status, info.type = msg.header, 3, 'lio_imu'
        info_pub.publish(info)

    probe.create_timer(0.005, send_imu)
    probe.create_timer(0.1, send_lio)

    def spin(seconds):
        deadline = time.monotonic()+seconds
        while time.monotonic() < deadline:
            executor.spin_once(timeout_sec=0.01)

    def select(use_body):
        future = client.call_async(SetBool.Request(data=use_body))
        deadline = time.monotonic()+3
        while not future.done() and time.monotonic() < deadline:
            executor.spin_once(timeout_sec=0.01)
        assert future.done()
        return future.result()

    try:
        spin(1.5)
        assert not select(True).success
        assert navigation[-1].pose.pose.position.x == pytest.approx(12.0)
        deadline = time.monotonic()+10
        while not body and time.monotonic() < deadline:
            spin(0.1)
        assert body, (tmp_path/'filter.log').read_text()[-5000:]
        assert input_node.calibration.count >= 540
        assert body[-1].header.frame_id == 'body_imu_odom'
        assert abs(body[-1].pose.pose.position.x) < 0.02
        assert not transforms
        state['acceleration'] = 0.5
        start = time.monotonic()
        spin(2.0)
        elapsed = time.monotonic()-start
        assert body[-1].pose.pose.position.x == pytest.approx(0.25*elapsed*elapsed, abs=0.25)
        selection = select(True)
        assert selection.success, {'message': selection.message,
                                   'generation': selector.body_generation,
                                   'covariance': list(body[-1].pose.covariance),
                                   'age': time.monotonic()-selector.body_time}
        spin(0.2)
        assert navigation[-1].pose.pose.position.x == pytest.approx(12.0, abs=0.5)
        assert navigation[-1].header.frame_id == 'map'
        state['lio_x'] = 100.0
        spin(0.3)
        assert navigation[-1].pose.pose.position.x < 20.0
        assert statuses[-1].type == 'body_imu_ins'
        state['publish'] = False
        spin(0.7)
        assert statuses[-1].status == 4
        count = len(navigation)
        spin(0.2)
        assert len(navigation) == count
        state['acceleration'] = 0.0
        state['publish'] = True
        generation = input_node.generation
        deadline = time.monotonic()+8
        while input_node.generation == generation and time.monotonic() < deadline:
            spin(0.1)
        assert input_node.generation > generation
        spin(0.3)
        assert not selector.selected_body_ready()
        assert statuses[-1].status == 4
        assert select(True).success
        spin(0.2)
        assert statuses[-1].status == 3
        assert select(False).success
        spin(0.2)
        assert navigation[-1].pose.pose.position.x == pytest.approx(100.0)
        print({'calibration_samples': input_node.calibration.count,
               'independent_odometry_samples': len(body), 'selected_source': selector.source,
               'stationary_bias': input_node.calibration.mean,
               'tf_messages': len(transforms)})
    finally:
        executor.shutdown()
        for node in (input_node, selector, probe):
            node.destroy_node()
        rclpy.shutdown()
        os.killpg(process.pid, signal.SIGINT)
        try:
            process.wait(timeout=8)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait(timeout=3)
        log.close()
