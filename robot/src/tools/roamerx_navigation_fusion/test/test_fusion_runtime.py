"""Isolated ROS integration: synthetic sensors only, no motion interfaces."""

import json
import os
from pathlib import Path
import signal
import subprocess
import time

import pytest

pytestmark = pytest.mark.skipif(os.environ.get('ROAMERX_RUN_ROS_INTEGRATION') != '1',
                                reason='requires an isolated ROS domain')


def test_native_rate_fusion_arrival_and_anchor_timeout():
    import rclpy
    from nav_msgs.msg import Odometry
    from std_msgs.msg import String
    from robots_dog_msgs.msg import Localization
    from std_srvs.srv import SetBool

    assert os.environ.get('ROS_DOMAIN_ID') == '124', 'synthetic sensors must never enter the real robot domain'
    binary = Path(__file__).resolve().parents[4]/'install/roamerx_navigation_fusion/lib/roamerx_navigation_fusion/navigation_fusion'
    process = subprocess.Popen([str(binary)], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    install=Path(__file__).resolve().parents[4]/'install'
    mux=subprocess.Popen([str(install/'roamerx_body_imu_navigation/lib/roamerx_body_imu_navigation/navigation_source')],
                         stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    tf=subprocess.Popen([str(install/'robot_navigo/lib/robot_navigo/odom_to_tf_broadcaster')],
                        stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    generator=Path(__file__).resolve().parents[4]/'build/roamerx_navigation_fusion/fusion_test_imu'
    imu_process=subprocess.Popen([str(generator)],stdout=subprocess.DEVNULL,stderr=subprocess.PIPE,text=True)
    rclpy.init()
    node = rclpy.create_node('navigation_fusion_integration_probe')
    clock_pub = node.create_publisher(String, '/navigation/clock_mapping', 10)
    policy_pub = node.create_publisher(String, '/navigation/automatic_policy', 10)
    observation_pub = node.create_publisher(String, '/navigation/observations', 10)
    statuses, poses = [], []
    public_poses, infos=[], []
    selection=node.create_client(SetBool, '/navigation/select_automatic')
    selection_future=None
    node.create_subscription(String, '/navigation/automatic_status', lambda m: statuses.append(json.loads(m.data)), 10)
    node.create_subscription(Odometry, '/odom/navigation_fused', lambda m: poses.append(m), 100)
    node.create_subscription(Odometry, '/odom/nav2', lambda m: public_poses.append(m), 100)
    node.create_subscription(Localization, '/localization_info', lambda m: infos.append(m), 100)
    discovery_deadline=time.monotonic()+5
    while not selection.service_is_ready() and time.monotonic()<discovery_deadline:
        rclpy.spin_once(node, timeout_sec=.05)

    def stream(seconds, anchors=True, extra_real=False, acknowledge=False):
        nonlocal selection_future
        start = time.monotonic()
        next_observation, next_control = start, start
        while time.monotonic()-start < seconds:
            assert process.poll() is None, process.stderr.read()
            assert mux.poll() is None, mux.stderr.read()
            assert tf.poll() is None, tf.stderr.read()
            assert imu_process.poll() is None, imu_process.stderr.read()
            now = time.time()
            monotonic = time.monotonic()
            if monotonic >= next_control:
                if selection_future is None and statuses and statuses[-1].get('ready') and selection.service_is_ready():
                    selection_future=selection.call_async(SetBool.Request(data=True))
                clock_pub.publish(String(data=json.dumps(dict(valid=True, updated=now, generation=0,
                    error=.0001, offsets=dict(rk_utc=0., rk_tai=-37., nx_utc=0.)))))
                policy=dict(strategy='imu_waypoint_auto', enabled=True,
                    map_version='test-map', task_id='test-task', waypoint_id='0', target_x=0., target_y=0.,
                    target_yaw=0., require_yaw=True, stop=True, phase='moving', lease_seconds=1.5)
                if acknowledge and statuses and statuses[-1].get('handoff_id'):
                    policy['anchor_handoff_ack']=statuses[-1]['handoff_id']
                policy_pub.publish(String(data=json.dumps(policy)))
                next_control = monotonic+.1
            if anchors and monotonic >= next_observation:
                observation_pub.publish(String(data=json.dumps(dict(source='rtk', id=f'rtk:{now}',
                    stamp=now, source_stamp=now, clock_generation=0, map_version='test-map',
                    position=[-.05, 0., .15], yaw=0., covariance=[.0004,0,0,0,.0004,0,0,0,.000076],
                    antenna=True, inputs=['gnss']))))
                if extra_real:
                    observation_pub.publish(String(data=json.dumps(dict(source='real', id=f'real:{now}',
                        stamp=now, source_stamp=now, clock_generation=0, map_version='test-map',
                        position=[0.,0.,0.], yaw=0., covariance=[.000025,0,0,0,.000025,0,0,0,.000025],
                        antenna=False, inputs=['rgb','depth','visual_map']))))
                next_observation = monotonic+.05
            rclpy.spin_once(node, timeout_sec=.001)

    try:
        stream(12.)
        print('fusion_status', json.dumps(statuses[-1] if statuses else {}, sort_keys=True))
        print('fusion_generations', sorted({s['generation'] for s in statuses}), 'poses',len(poses))
        assert poses, statuses[-3:]
        assert any(s.get('arrival_ready') for s in statuses), statuses[-3:]
        assert len({s['generation'] for s in statuses if s.get('ready')}) == 1, statuses[-3:]
        assert statuses[-1]['calibration_samples']>=2700
        assert max(s['yaw_sigma'] for s in statuses if s.get('ready'))<.05
        assert max(abs(p.pose.pose.position.x) for p in poses) < .01
        assert len(poses) > 300
        assert selection_future is not None and selection_future.done() and selection_future.result().success
        assert len(public_poses)>100
        assert any(info.status==3 and info.type=='body_fused' for info in infos)
        assert all(p.header.frame_id=='odom' and abs(p.twist.twist.linear.x)<.02 for p in public_poses)
        stream(2., extra_real=True)
        assert statuses[-1]['pending_anchor']=='real', statuses[-3:]
        assert statuses[-1]['ready'] is False
        stream(2., extra_real=True, acknowledge=True)
        assert statuses[-1]['selected_anchor']=='real', statuses[-3:]
        assert statuses[-1]['ready'] is True, statuses[-3:]
        stream(2.7, anchors=False)
        assert statuses[-1]['ready'] is False, statuses[-3:]
        assert statuses[-1]['reason'] == 'external_anchor_timeout'
    finally:
        node.destroy_node()
        rclpy.shutdown()
        for child in (process,mux,tf,imu_process):
            child.send_signal(signal.SIGINT)
        for child in (process,mux,tf,imu_process):
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
        print('fusion_log',process.stderr.read())
