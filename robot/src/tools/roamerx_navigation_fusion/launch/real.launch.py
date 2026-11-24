import json
from pathlib import Path

import numpy as np
from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument, OpaqueFunction
from launch.substitutions import LaunchConfiguration
from launch_ros.actions import Node


def launch_nodes(context):
    from roamerx_navigation_fusion.contracts import validate_camera_calibration, validate_visual_manifest
    path = Path(LaunchConfiguration('calibration').perform(context))
    manifest = json.loads(path.read_text())
    localize = LaunchConfiguration('localization').perform(context).lower() == 'true'
    if localize:
        _, transform = validate_visual_manifest(manifest, manifest['map_version'], manifest['camera_serial'])
    else:
        transform = validate_camera_calibration(manifest, manifest['camera_serial'])
    import cv2
    vector = cv2.Rodrigues(transform[:3,:3])[0].ravel()
    angle = np.linalg.norm(vector)
    xyz = vector/angle*np.sin(angle/2) if angle > 1e-12 else np.zeros(3)
    quaternion = [*xyz, np.cos(angle/2)]
    common = dict(frame_id='base_link', odom_frame_id='real_odom', publish_tf=False,
                  subscribe_depth=True, subscribe_rgb=True, approx_sync=True, approx_sync_max_interval=.01)
    remappings = [('rgb/image', '/camera/color/image_raw'),
                  ('depth/image', '/camera/aligned_depth_to_color/image_raw'),
                  ('rgb/camera_info', '/camera/color/camera_info'), ('odom', '/real/odom'),
                  ('odom_info', '/real/odom_info'), ('info', '/real/info'),
                  ('localization_pose', '/real/localization_pose')]
    return [
        Node(package='tf2_ros', executable='static_transform_publisher', name='calibrated_camera_extrinsic',
             arguments=[str(v) for v in [*transform[:3,3], *quaternion]]+['base_link', 'camera_link']),
        Node(package='rtabmap_odom', executable='rgbd_odometry', name='real_rgbd_odometry',
             parameters=[common], remappings=remappings, output='screen'),
        Node(package='rtabmap_slam', executable='rtabmap', name='real_rtabmap',
             parameters=[common, dict(database_path=LaunchConfiguration('database').perform(context),
                 map_frame_id='visual_map', odom_frame_id='', **{'Mem/IncrementalMemory': 'false' if localize else 'true',
                 'Mem/InitWMWithAllNodes': 'true', 'RGBD/OptimizeFromGraphEnd': 'false',
                 'Rtabmap/DetectionRate': '5'})],
             remappings=remappings, output='screen'),
    ]


def generate_launch_description():
    return LaunchDescription([
        DeclareLaunchArgument('database'), DeclareLaunchArgument('calibration'),
        DeclareLaunchArgument('localization', default_value='true'), OpaqueFunction(function=launch_nodes),
    ])
