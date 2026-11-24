from launch import LaunchDescription
from launch_ros.actions import Node


def generate_launch_description():
    config = os.environ.get('ROAMERX_NAVIGATION_FUSION_CONFIG', os.path.join(
        get_package_share_directory('roamerx_navigation_fusion'), 'config', 'navigation_fusion.yaml'))
    return LaunchDescription([
        Node(package='roamerx_navigation_fusion', executable='navigation_clock', parameters=[config], output='screen'),
        Node(package='roamerx_navigation_fusion', executable='navigation_observations', parameters=[config], output='screen'),
        Node(package='roamerx_navigation_fusion', executable='visual_companion', arguments=['serve'], parameters=[config], output='screen'),
        Node(package='roamerx_navigation_fusion', executable='navigation_fusion', parameters=[config], output='screen'),
    ])
import os
from ament_index_python.packages import get_package_share_directory
