"""Retain the vendor launch defaults and apply the site's saved parameters."""
import os
from pathlib import Path
import runpy

from ament_index_python.packages import get_package_share_directory
from launch import LaunchDescription
from launch_ros.actions import Node


def generate_launch_description():
    share = Path(get_package_share_directory("livox_driver"))
    vendor = runpy.run_path(str(share / "launch" / "lidar.launch.py"))
    parameters = list(vendor["livox_ros2_params"])
    override = Path(os.environ.get("LIVOX_RUNTIME_CONFIG_FILE", "/home/dogrobot/runtime/nx-edge/conf/lidar.yaml"))
    if override.is_file():
        parameters.append(str(override))
    return LaunchDescription([Node(
        package="livox_driver", executable="livox_driver_node",
        name="livox_lidar_publisher", output="screen", parameters=parameters,
    )])
