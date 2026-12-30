import os

from ament_index_python.packages import get_package_share_directory
from launch import LaunchDescription
from launch_ros.actions import Node


def generate_launch_description():
    share = get_package_share_directory('roamerx_body_imu_navigation')
    noise = [0.0001]*3 + [0.00001]*3 + [0.001]*3 + [0.0001]*3 + [0.01]*3
    return LaunchDescription([
        Node(package='roamerx_body_imu_navigation', executable='bmi088_geo_window',
             name='bmi088_geo_window', output='screen'),
        Node(package='imu_filter_madgwick', executable='imu_filter_madgwick_node',
             name='bmi088_geo_attitude', output='screen',
             parameters=[{'use_mag': False, 'publish_tf': False, 'world_frame': 'enu',
                          'orientation_stddev': 0.03, 'gain': 0.1}],
             remappings=[('imu/data_raw', '/imu/bmi088/windowed'), ('imu/data', '/imu/bmi088/oriented')]),
        Node(package='roamerx_body_imu_navigation', executable='bmi088_geo_input',
             name='bmi088_geo_inertial_input', output='screen'),
        Node(package='robot_localization', executable='ekf_node', name='bmi088_geo_filter',
             parameters=[os.path.join(share, 'config', 'bmi088_geo_ekf.yaml'),
                         {'process_noise_covariance': [noise[i] if i == j else 0.0 for i in range(15) for j in range(15)]}],
             remappings=[('odometry/filtered', '/odometry/bmi088_geo_filter'),
                         ('set_pose', '/bmi088_geo_filter/set_pose')], output='screen'),
    ])
