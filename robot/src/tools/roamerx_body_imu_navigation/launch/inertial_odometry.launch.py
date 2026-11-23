import os
from ament_index_python.packages import get_package_share_directory
from launch import LaunchDescription
from launch_ros.actions import Node


def generate_launch_description():
    share = get_package_share_directory('roamerx_body_imu_navigation')
    return LaunchDescription([
        Node(package='roamerx_body_imu_navigation', executable='inertial_input',
             name='body_imu_inertial_input', output='screen'),
        Node(package='robot_localization', executable='ekf_node', name='body_imu_filter',
             parameters=[os.path.join(share, 'config', 'body_imu_ekf.yaml')],
             remappings=[('odometry/filtered', '/odometry/body_imu_filter'),
                         ('set_pose', '/body_imu_filter/set_pose')], output='screen'),
    ])
