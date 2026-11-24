"""Independent source adapters. RTK never subscribes to other pose sources."""

import json
import math
import time
from pathlib import Path

import numpy as np
import rclpy
import yaml
from geometry_msgs.msg import PoseWithCovarianceStamped
from rclpy.executors import ExternalShutdownException, SingleThreadedExecutor
from rclpy.node import Node
from rclpy.qos import qos_profile_sensor_data
from robots_dog_msgs.msg import UniRtkPvh
from rtabmap_msgs.msg import Info, OdomInfo
from std_msgs.msg import String

from .contracts import ClockMapping, RtkMapTransform, qualify_rtk, validate_visual_manifest, valid_covariance


def stamp_seconds(header):
    return header.stamp.sec+header.stamp.nanosec*1e-9


def yaw_of(q):
    values = np.array([q.x, q.y, q.z, q.w])
    norm = np.linalg.norm(values)
    if not np.isfinite(values).all() or abs(norm-1) > .01:
        raise ValueError('invalid_orientation')
    return math.atan2(2*(q.w*q.z+q.x*q.y), 1-2*(q.y*q.y+q.z*q.z))


class ObservationAdapter(Node):
    def __init__(self, source, domain):
        super().__init__(f'navigation_{source}_observation')
        self.source = source
        self.domain = self.declare_parameter('clock_domain', domain).value
        self.mapping, self.map_context = {}, {}
        self.reason, self.last, self.context_key = 'no_measurement', 0., None
        self.publisher = self.create_publisher(String, '/navigation/observations', 20)
        self.status = self.create_publisher(String, f'/navigation/sources/{source}', 10)
        self.create_subscription(String, '/navigation/clock_mapping', self.clock, 10)
        self.create_subscription(String, '/navigation/automatic_policy', self.policy, 10)
        self.create_timer(.5, self.report)

    def clock(self, message):
        try:
            self.mapping = json.loads(message.data)
        except (ValueError, TypeError):
            self.mapping = {}

    def policy(self, message):
        try:
            context = json.loads(message.data)
            key = (context['map_version'], context['map_dir'])
            if key != self.context_key:
                self.map_context = context
                self.context_key = key
                self.last = 0.
                self.load_map(Path(context['map_dir']).resolve())
        except (KeyError, ValueError, TypeError, OSError, yaml.YAMLError) as exc:
            self.reason = str(exc)
            self.context_key = None

    def load_map(self, directory):
        pass

    def measurement_time(self, header):
        now = time.time()
        if self.mapping.get('valid') is not True:
            raise ValueError('clock_mapping_unavailable')
        mapping = ClockMapping(self.mapping['offsets'][self.domain], self.mapping['error'],
                               self.mapping['updated'], self.mapping['generation'])
        stamp = mapping.convert(stamp_seconds(header), now)
        age = now-stamp
        if not -.005 <= age <= (.5 if self.source == 'rtk' else .3):
            raise ValueError('measurement_stale_or_future')
        if not self.context_key:
            raise ValueError('map_context_missing')
        return stamp

    def publish(self, header, position, yaw, covariance, *, antenna=False):
        stamp = self.measurement_time(header)
        if not valid_covariance(covariance) or not all(math.isfinite(v) for v in position):
            raise ValueError('invalid_observation')
        payload = dict(source=self.source, stamp=stamp, source_stamp=stamp_seconds(header),
                       clock_generation=self.mapping['generation'], map_version=self.map_context['map_version'],
                       position=position, yaw=yaw, covariance=np.asarray(covariance).reshape(-1).tolist(),
                       antenna=antenna, id=f'{self.source}:{stamp_seconds(header):.9f}',
                       inputs={'rtk': ['gnss'], 'lio': ['lidar', 'lidar_imu', 'lidar_map'],
                               'real': ['rgb', 'depth', 'visual_map']}[self.source])
        self.publisher.publish(String(data=json.dumps(payload, allow_nan=False)))
        self.reason, self.last = '', time.monotonic()
        return payload

    def report(self):
        age = time.monotonic()-self.last
        self.status.publish(String(data=json.dumps(dict(source=self.source,
            ready=not self.reason and age < .5, reason=self.reason or ('stale' if age >= .5 else ''),
            map_version=self.map_context.get('map_version'), reported_at_unix=time.time()), allow_nan=False)))


class RtkObservation(ObservationAdapter):
    def __init__(self):
        super().__init__('rtk', 'rk_utc')
        self.transform = None
        self.pose_publisher = self.create_publisher(PoseWithCovarianceStamped, '/localization/rtk_observation', 10)
        self.create_subscription(UniRtkPvh, '/rtk_pvh', self.receive, qos_profile_sensor_data)

    def load_map(self, directory):
        self.transform = None
        self.transform = RtkMapTransform.from_metadata(yaml.safe_load(
            (directory/'gnss_origin.yaml').read_text()))

    def receive(self, message):
        try:
            if self.transform is None:
                raise ValueError('gnss_map_alignment_missing')
            position_ok, heading_ok = qualify_rtk(message.bestnav, message.heading)
            if not position_ok:
                raise ValueError('rtk_not_fixed_or_uncertain')
            nav = message.bestnav
            position = self.transform.project(nav.latitude_deg, nav.longitude_deg, nav.altitude_m)
            yaw = self.transform.heading(message.heading.heading_deg) if heading_ok else None
            # Receiver std values are metres in north/east; rotate into map XY.
            angle = self.transform.enu_yaw
            rotation = np.array([[math.cos(angle), -math.sin(angle)], [math.sin(angle), math.cos(angle)]])
            covariance = np.diag([1., 1., math.radians(message.heading.heading_std)**2 if heading_ok else 1e6])
            covariance[:2, :2] = rotation @ np.diag([max(.02, nav.lon_std)**2,
                                                                    max(.02, nav.lat_std)**2]) @ rotation.T
            payload=self.publish(message.header, position, yaw, covariance, antenna=True)
            pose=PoseWithCovarianceStamped()
            pose.header.frame_id='map'
            pose.header.stamp.sec, pose.header.stamp.nanosec=divmod(round(payload['stamp']*1e9), 10**9)
            pose.pose.pose.position.x, pose.pose.pose.position.y, pose.pose.pose.position.z=position
            pose.pose.pose.orientation.z=math.sin(yaw/2) if yaw is not None else 0.
            pose.pose.pose.orientation.w=math.cos(yaw/2) if yaw is not None else 1.
            axes=[0,1,5]
            for i,row in enumerate(axes):
                for j,column in enumerate(axes):
                    pose.pose.covariance[6*row+column]=float(covariance[i,j])
            height_sigma=float(nav.hgt_std)
            pose.pose.covariance[14]=(max(.05,height_sigma) if math.isfinite(height_sigma) and height_sigma>0 else 1e3)**2
            pose.pose.covariance[21]=pose.pose.covariance[28]=1e6
            self.pose_publisher.publish(pose)
        except (ValueError, KeyError, TypeError) as exc:
            self.reason = str(exc)


class LioObservation(ObservationAdapter):
    def __init__(self):
        super().__init__('lio', 'rk_tai')
        self.create_subscription(PoseWithCovarianceStamped, '/localization/lio_observation', self.receive, 10)

    def receive(self, message):
        try:
            if message.header.frame_id != 'map':
                raise ValueError('lio_frame_mismatch')
            pose, cov = message.pose.pose, np.array(message.pose.covariance).reshape(6, 6)
            self.publish(message.header, [pose.position.x, pose.position.y, pose.position.z],
                         yaw_of(pose.orientation), cov[np.ix_([0, 1, 5], [0, 1, 5])])
        except (ValueError, KeyError, TypeError) as exc:
            self.reason = str(exc)


class RealObservation(ObservationAdapter):
    def __init__(self):
        super().__init__('real', 'nx_utc')
        self.serial = self.declare_parameter('camera_serial', '').value
        self.transform = None
        self.info = self.odom_info = None
        self.create_subscription(Info, '/real/info', lambda msg: setattr(self, 'info', msg), 10)
        self.create_subscription(OdomInfo, '/real/odom_info', lambda msg: setattr(self, 'odom_info', msg), 10)
        self.create_subscription(PoseWithCovarianceStamped, '/real/localization_pose', self.receive, 10)

    def load_map(self, directory):
        self.transform = None
        manifest = json.loads((directory/'visual'/'manifest.json').read_text())
        self.transform, _ = validate_visual_manifest(manifest, self.map_context['map_version'], self.serial)

    def receive(self, message):
        try:
            if self.transform is None:
                raise ValueError('visual_map_or_calibration_unavailable')
            if message.header.frame_id != 'visual_map':
                raise ValueError('visual_frame_mismatch')
            if (self.info is None or self.odom_info is None or self.odom_info.lost
                    or self.odom_info.inliers < 20
                    or abs(stamp_seconds(self.info.header)-stamp_seconds(message.header)) > .15
                    or abs(stamp_seconds(self.odom_info.header)-stamp_seconds(message.header)) > .15
                    or max(self.info.loop_closure_id, self.info.proximity_detection_id) <= 0):
                raise ValueError('visual_map_relocalization_unconfirmed')
            pose = message.pose.pose
            yaw = yaw_of(pose.orientation)+math.atan2(self.transform[1, 0], self.transform[0, 0])
            position = self.transform @ [pose.position.x, pose.position.y, pose.position.z, 1.]
            covariance = np.array(message.pose.covariance).reshape(6, 6)[np.ix_([0, 1, 5], [0, 1, 5])]
            rotation = np.eye(3)
            rotation[:2, :2] = self.transform[:2, :2]
            covariance = rotation @ covariance @ rotation.T
            self.publish(message.header, position[:3].tolist(), yaw, covariance)
        except (ValueError, KeyError, TypeError) as exc:
            self.reason = str(exc)


def main(args=None):
    rclpy.init(args=args)
    nodes = [RtkObservation(), LioObservation(), RealObservation()]
    executor = SingleThreadedExecutor()
    for node in nodes:
        executor.add_node(node)
    try:
        executor.spin()
    except (KeyboardInterrupt, ExternalShutdownException):
        pass
    finally:
        for node in nodes:
            node.destroy_node()
        rclpy.try_shutdown()
