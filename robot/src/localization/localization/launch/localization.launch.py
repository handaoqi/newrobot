import os
from ament_index_python.packages import get_package_share_directory

from launch import LaunchDescription
from launch_ros.actions import Node
from launch.actions import IncludeLaunchDescription
from launch.launch_description_sources import PythonLaunchDescriptionSource


def generate_launch_description():
    # 获取配置文件路径
    localization_dir = get_package_share_directory('localization')
    config_file = os.path.join(localization_dir, 'config', 'config.yaml')
    slam_dir = get_package_share_directory('robot_slam')

    return LaunchDescription([
        Node(
            package='localization',
            executable='localization_node',
            name='localization',
            output='screen',
            parameters=[config_file, {
                'odom_topic': '/odom/lio_localization',
                'localization_info_topic': '/localization/lio_info',
            }],
            remappings=[('/localization/decision', '/localization/lio_decision')],
        ),
        Node(
            package='roamerx_body_imu_navigation',
            executable='navigation_source',
            name='navigation_odometry_source',
            output='screen',
        ),
        IncludeLaunchDescription(
            PythonLaunchDescriptionSource(os.path.join(
                get_package_share_directory('roamerx_navigation_fusion'), 'launch', 'navigation_fusion.launch.py')),
        ),
        IncludeLaunchDescription(
            PythonLaunchDescriptionSource(
                os.path.join(slam_dir, 'launch', 'lio_odometry.launch.py')),
        ),

        # Node(
        #     package='localization',
        #     executable='localization_node',
        #     name='localization_map_server',
        #     output='screen',
        #     parameters=[config_file]
        # )
    ])
