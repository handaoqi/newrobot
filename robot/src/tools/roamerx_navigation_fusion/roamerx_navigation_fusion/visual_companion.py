"""Offline calibration and version-bound RTAB-Map companion lifecycle."""

import argparse
import json
import math
import signal
import subprocess
import time
from pathlib import Path

import numpy as np

from .contracts import validate_camera_calibration, validate_visual_manifest


def calibrate(samples):
    import cv2
    body = np.asarray(samples['map_T_body'], dtype=float)
    camera = np.asarray(samples['visual_T_camera'], dtype=float)
    if body.shape != camera.shape or body.ndim != 3 or body.shape[1:] != (4, 4) or len(body) < 30:
        raise ValueError('at_least_30_synchronized_pose_pairs_required')
    if not np.isfinite(body).all() or not np.isfinite(camera).all():
        raise ValueError('nonfinite_calibration_samples')
    offsets = np.asarray(samples['time_errors_seconds'], dtype=float)
    if offsets.shape != (len(body),) or not np.isfinite(offsets).all() or abs(offsets).max() > .01:
        raise ValueError('calibration_time_alignment_invalid')
    rotation_vectors = np.array([cv2.Rodrigues(body[0, :3, :3].T @ p[:3, :3])[0].ravel() for p in body])
    singular = np.linalg.svd(rotation_vectors-rotation_vectors.mean(axis=0), compute_uv=False)
    if singular[1] < .2 or singular[2] < .05:
        raise ValueError('hand_eye_rotation_excitation_degenerate')
    train = [i for i in range(len(body)) if i % 5]
    test = [i for i in range(len(body)) if not i % 5]
    inverse_camera = np.linalg.inv(camera)
    rotation, translation = cv2.calibrateHandEye(
        [body[i,:3,:3] for i in train], [body[i,:3,3] for i in train],
        [inverse_camera[i,:3,:3] for i in train], [inverse_camera[i,:3,3] for i in train],
        method=cv2.CALIB_HAND_EYE_PARK)
    extrinsic = np.eye(4)
    extrinsic[:3,:3], extrinsic[:3,3] = rotation, translation.ravel()
    alignments = body @ extrinsic @ inverse_camera
    reference = alignments[train[0]]
    residuals = [np.linalg.inv(reference) @ alignments[i] for i in test]
    translation_error = max(np.linalg.norm(p[:3,3]) for p in residuals)
    rotation_error = max(math.degrees(np.linalg.norm(cv2.Rodrigues(p[:3,:3])[0])) for p in residuals)
    if not np.isfinite(extrinsic).all() or translation_error > .02 or rotation_error > 1:
        raise ValueError(f'held_out_calibration_failed:{translation_error:.4f}m,{rotation_error:.3f}deg')
    return dict(validated=True, excitation_valid=True, base_T_camera=extrinsic.tolist(),
                translation_error_m=float(translation_error), rotation_error_deg=float(rotation_error)), reference.tolist()


def prepare(directory, map_version, serial, calibration_file, supplement=False):
    directory = Path(directory).resolve()
    calibration = json.loads(Path(calibration_file).read_text())
    validate_camera_calibration(calibration, serial)
    manifest = dict(map_version=map_version, camera_serial=serial,
                    calibration=calibration['calibration'], alignment={'validated':False})
    visual = directory/'visual'
    visual.mkdir(parents=True, exist_ok=True)
    target = visual/'manifest.json'
    if target.exists():
        existing = json.loads(target.read_text())
        validate_camera_calibration(existing, serial)
        if existing.get('map_version') != map_version or existing.get('calibration') != manifest['calibration']:
            raise ValueError('visual_companion_calibration_changed_use_new_version')
        return visual
    elif supplement and not (directory/'map.pcd').is_file():
        raise ValueError('supplement_requires_existing_lidar_map')
    temporary = target.with_suffix('.tmp')
    temporary.write_text(json.dumps(manifest, indent=2, allow_nan=False)+'\n')
    temporary.replace(target)
    return visual


def align(visual, map_version, samples):
    import cv2
    visual = Path(visual)
    manifest = json.loads((visual/'manifest.json').read_text())
    if manifest['map_version'] != map_version and (manifest.get('alignment') or {}).get('validated') is True:
        raise ValueError('alignment_map_version_mismatch')
    manifest['map_version'] = map_version
    # Poses must be from the final LiDAR map and an independent visual map.
    body = np.asarray(samples['map_T_body'], dtype=float)
    visual_body = np.asarray(samples['visual_T_body'], dtype=float)
    offsets = np.asarray(samples['time_errors_seconds'], dtype=float)
    if (body.shape != visual_body.shape or body.ndim != 3 or body.shape[1:] != (4,4)
            or len(body) < 30 or offsets.shape != (len(body),)
            or not np.isfinite(body).all() or not np.isfinite(visual_body).all()
            or not np.isfinite(offsets).all() or abs(offsets).max() > .01):
        raise ValueError('invalid_visual_alignment_samples')
    if samples.get('map_version') != map_version or samples.get('final_map_verified') is not True:
        raise ValueError('alignment_requires_final_map_poses')
    transforms = body @ np.linalg.inv(visual_body)
    training = transforms[[i % 5 != 0 for i in range(len(body))]]
    rotation = training[:,:3,:3].sum(axis=0)
    u, _, vt = np.linalg.svd(rotation)
    rotation = u @ np.diag([1,1,np.linalg.det(u @ vt)]) @ vt
    transform = np.eye(4)
    transform[:3,:3] = rotation
    transform[:3,3] = np.median(training[:,:3,3], axis=0)
    residuals = np.linalg.inv(transform) @ transforms[::5]
    translation_error = max(np.linalg.norm(p[:3,3]) for p in residuals)
    rotation_error = max(math.degrees(np.linalg.norm(cv2.Rodrigues(p[:3,:3])[0])) for p in residuals)
    manifest.update(map_T_visual=transform.tolist(), alignment=dict(validated=True,
        map_version=map_version, translation_error_m=float(translation_error),
        rotation_error_deg=float(rotation_error), sample_count=len(body)))
    validate_visual_manifest(manifest, map_version, manifest['camera_serial'])
    temporary = visual/'manifest.tmp'
    temporary.write_text(json.dumps(manifest, indent=2, allow_nan=False)+'\n')
    temporary.replace(visual/'manifest.json')
    return manifest


def run_rtabmap(visual, localize):
    visual = Path(visual).resolve()
    manifest = json.loads((visual/'manifest.json').read_text())
    if localize:
        validate_visual_manifest(manifest, manifest['map_version'], manifest['camera_serial'])
    else:
        validate_camera_calibration(manifest, manifest['camera_serial'])
    if localize and not (visual/'rtabmap.db').is_file():
        raise ValueError('visual_database_missing')
    command = ['ros2', 'launch', 'roamerx_navigation_fusion', 'real.launch.py',
               f'database:={visual / "rtabmap.db"}', f'localization:={str(localize).lower()}',
               f'calibration:={visual / "manifest.json"}']
    process = subprocess.Popen(command, start_new_session=True)
    def stop(signum, frame):
        if process.poll() is None:
            process.send_signal(signal.SIGINT)
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        return process.wait()
    finally:
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=10)


def serve():
    import rclpy
    from rclpy.executors import ExternalShutdownException
    from rclpy.node import Node
    from std_msgs.msg import String

    class Manager(Node):
        def __init__(self):
            super().__init__('navigation_visual_manager')
            self.serial = self.declare_parameter('camera_serial', '').value
            self.process = None
            self.identity = None
            self.policy = {}
            self.received = 0.
            self.create_subscription(String, '/navigation/automatic_policy', self.receive, 10)
            self.create_timer(.5, self.tick)

        def receive(self, message):
            try:
                self.policy = json.loads(message.data)
                self.received = time.monotonic()
            except (ValueError, TypeError):
                self.policy = {}

        def stop(self):
            if self.process and self.process.poll() is None:
                self.process.send_signal(signal.SIGINT)
                try:
                    self.process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    self.process.terminate()
                    self.process.wait(timeout=5)
            self.process = None
            self.identity = None

        def tick(self):
            policy = self.policy
            if (not policy.get('enabled') or policy.get('strategy') != 'imu_waypoint_auto'
                    or time.monotonic()-self.received > 2):
                self.stop()
                return
            identity = (policy.get('map_dir'), policy.get('map_version'))
            if identity == self.identity:
                return
            self.stop()
            try:
                visual = Path(policy['map_dir'])/'visual'
                manifest = json.loads((visual/'manifest.json').read_text())
                validate_visual_manifest(manifest, policy['map_version'], self.serial)
                if not (visual/'rtabmap.db').is_file():
                    return
                self.process = subprocess.Popen(['ros2', 'launch', 'roamerx_navigation_fusion', 'real.launch.py',
                    f'database:={visual / "rtabmap.db"}', 'localization:=true',
                    f'calibration:={visual / "manifest.json"}'])
                self.identity = identity
            except (OSError, ValueError, KeyError):
                return

    rclpy.init()
    node = Manager()
    try:
        rclpy.spin(node)
    except (KeyboardInterrupt, ExternalShutdownException):
        pass
    finally:
        node.stop()
        node.destroy_node()
        rclpy.try_shutdown()


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest='action', required=True)
    sub.add_parser('serve')
    calibration = sub.add_parser('calibrate')
    calibration.add_argument('--samples', required=True)
    calibration.add_argument('--output', required=True)
    calibration.add_argument('--version', required=True)
    calibration.add_argument('--serial', required=True)
    alignment = sub.add_parser('align')
    alignment.add_argument('--visual-dir', required=True)
    alignment.add_argument('--map-version', required=True)
    alignment.add_argument('--samples', required=True)
    for action in ('create', 'supplement'):
        command = sub.add_parser(action)
        command.add_argument('--map-dir', required=True)
        command.add_argument('--map-version', required=True)
        command.add_argument('--serial', required=True)
        command.add_argument('--calibration', required=True)
    localize = sub.add_parser('localize')
    localize.add_argument('--visual-dir', required=True)
    args, ros_args = parser.parse_known_args()
    if args.action == 'serve':
        serve()
    elif ros_args:
        parser.error('unexpected arguments: '+' '.join(ros_args))
    elif args.action == 'calibrate':
        calibration, alignment = calibrate(json.loads(Path(args.samples).read_text()))
        calibration['version'] = args.version
        Path(args.output).write_text(json.dumps(dict(calibration=calibration, camera_serial=args.serial), indent=2)+'\n')
    elif args.action == 'align':
        align(args.visual_dir, args.map_version, json.loads(Path(args.samples).read_text()))
    elif args.action == 'localize':
        raise SystemExit(run_rtabmap(args.visual_dir, True))
    else:
        visual = prepare(args.map_dir, args.map_version, args.serial, args.calibration, args.action == 'supplement')
        raise SystemExit(run_rtabmap(visual, False))
