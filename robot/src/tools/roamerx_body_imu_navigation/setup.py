from glob import glob
from setuptools import find_packages, setup

setup(
    name='roamerx_body_imu_navigation',
    version='0.1.0',
    packages=find_packages(exclude=['test']),
    data_files=[
        ('share/ament_index/resource_index/packages', ['resource/roamerx_body_imu_navigation']),
        ('share/roamerx_body_imu_navigation', ['package.xml']),
        ('share/roamerx_body_imu_navigation/launch', glob('launch/*.py')),
        ('share/roamerx_body_imu_navigation/config', glob('config/*.yaml')),
    ],
    install_requires=['setuptools'],
    zip_safe=True,
    entry_points={'console_scripts': [
        'inertial_input = roamerx_body_imu_navigation.inertial_input:main',
        'bmi088_geo_input = roamerx_body_imu_navigation.inertial_input:bmi088_main',
        'bmi088_geo_window = roamerx_body_imu_navigation.imu_window:main',
        'navigation_source = roamerx_body_imu_navigation.navigation_source:main',
    ]},
)
