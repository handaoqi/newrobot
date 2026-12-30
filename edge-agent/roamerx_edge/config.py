from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import yaml

from .imu_cross_check import ImuCrossCheckConfig


@dataclass
class RobotConfig:
    id: str
    agent_version: str = "0.1.0"
    current_map_id: str = ""
    current_map_version: str = ""


@dataclass
class MqttConfig:
    host: str
    port: int = 8883
    username: str = ""
    password: str = ""
    ca_file: str = ""
    cert_file: str = ""
    key_file: str = ""
    keepalive_seconds: int = 20
    session_expiry_seconds: int = 86400


@dataclass
class RosConfig:
    localization_topic: str = "/localization_info"
    scan_matching_status_topic: str = "/status"
    odometry_topic: str = "/odom/localization_odom"
    lio_odometry_topic: str = "/odom/lio_odom"
    lio_status_topic: str = "/lio_odometry/status"
    geographic_inertial_odometry_topic: str = "/odom/bmi088_ins"
    geographic_inertial_status_topic: str = "/bmi088_geolocation/status"
    battery_topic: str = ""
    follow_waypoints_action: str = "/follow_waypoints"
    navigate_through_poses_action: str = "/navigate_through_poses"
    scan_topic: str = "/laser_scan"
    cmd_vel_raw_topic: str = "/cmd_vel_raw"
    cmd_vel_topic: str = "/cmd_vel"


@dataclass
class RosCallbackOptimizationConfig:
    enabled: bool = True
    metrics_enabled: bool = True
    metrics_interval_seconds: float = 10.0
    imu_sample_rate_hz: float = 25.0
    odometry_telemetry_rate_hz: float = 10.0
    scan_processing_rate_hz: float = 10.0
    scan_matching_full_detail_interval_seconds: float = 10.0


@dataclass
class TelemetryConfig:
    status_interval_seconds: float = 2
    heartbeat_interval_seconds: float = 10
    trajectory_flush_seconds: float = 5
    trajectory_batch_size: int = 20
    trajectory_replay_batch_size: int = 20
    system_probe_interval_seconds: float = 10
    cooling_system_probe_interval_seconds: float = 15
    system_probe_stale_seconds: float = 30
    battery_ssh_host: str = "3588"
    modem_at_device: str = "/dev/ttyUSB2"
    modem_location_enabled: bool = False
    modem_location_poll_seconds: float = 1.0
    cellular_location_provider: str = "disabled"
    cellular_location_api_key_env: str = "ROAMERX_CELLULAR_LOCATION_API_KEY"
    cellular_location_api_key_file: str = "/home/dogrobot/runtime/nx-edge/conf/cellular-location.key"
    cellular_location_proxy_url: str = ""
    cellular_location_timeout_seconds: float = 3.0
    cellular_location_min_interval_seconds: float = 600.0
    cellular_location_cache_seconds: float = 86400.0
    cellular_inertial_enabled: bool = False
    location_description_enabled: bool = False
    charging_current_threshold_ma: int = 300
    charging_overheat_threshold_c: float = 49.0
    battery_rated_capacity_wh: float = 216.0
    legacy_charge_status_interval_seconds: float = 12.0
    charger_speaker_sink: str = "alsa_output.usb-SD_Audio_Device_2502171729-00.analog-stereo"
    nx_speaker_card: int = 0
    nx_speaker_control: str = "PCM"
    # The filesystem holding maps and rosbags, and where mapping_rosbag.sh
    # leaves its retention report. Both grow without an operator watching, so
    # occupancy and any deletion have to reach the platform.
    storage_probe_path: str = "/home/dogrobot/runtime/nx-edge/data"
    storage_retention_report_glob: str = "/home/dogrobot/runtime/nx-edge/data/rosbags/*/.retention.json"


@dataclass
class SafetyConfig:
    # Odom-based standstill detection.  The optional top-level ``standstill``
    # YAML section is flattened into these fields by EdgeConfig.load().
    standstill_linear_speed_threshold: float = 0.03
    standstill_angular_speed_threshold: float = 0.025
    standstill_hold_time: float = 1.0
    standstill_data_valid_delay: float = 1.2
    stop_speed_threshold_mps: float = 0.03
    stop_confirmation_seconds: float = 1.0
    localization_stable_seconds: float = 3.0
    localization_loss_samples: int = 5
    # One NDT admission threshold for initialization, relocalization and
    # recovery.  Keep this aligned with the operator-facing 0.40 contract.
    ndt_failure_score: float = 0.40
    ndt_failure_samples: int = 3
    # A candidate below this stricter score is already good enough to stop a
    # bounded initialization search.  The normal NDT health gate remains
    # ndt_failure_score so a usable map does not fail merely for missing the
    # optimal early-stop target.
    localization_optimal_ndt_score: float = 0.01
    localization_quick_search_seconds: float = 30.0
    localization_rtk_max_drift_m: float = 0.30
    localization_rtk_required_samples: int = 3
    localization_recovery_attempts: int = 3
    localization_recovery_retry_seconds: float = 5.0
    localization_recovery_cycle_seconds: float = 30.0
    # Number of full recovery cycles before the agent gives up and escalates.
    # 0 keeps the historical unbounded retry - sometimes standing still and waiting
    # for a human is the safest outcome - but the escalation alert still fires so the
    # situation is visible instead of a task silently paused forever.
    # A recovery worker must not remain alive forever while the centre waits
    # on the same five-second recovery episode.
    localization_recovery_max_cycles: int = 3
    # Reject persisted or in-memory trusted seeds that disagree with the live
    # published pose by more than this distance during automatic recovery.
    localization_trusted_seed_max_drift_m: float = 15.0
    # Wait briefly for RTK to return to fixed before falling back to NDT seeds.
    localization_rtk_float_retry_seconds: float = 5.0
    # After NDT commits a pose but LIO absolute handoff times out, wait this long
    # for absolute_stable / fixed RTK XY before starting another recovery cycle.
    localization_handoff_settle_seconds: float = 8.0
    # After localization recovery (or any dispatch), Nav2 may briefly reject
    # FollowWaypoints. Keep the task alive and retry instead of failing.
    navigation_dispatch_retry_seconds: float = 2.0
    navigation_dispatch_retry_budget_seconds: float = 300.0
    standup_confirmation_timeout_seconds: float = 12.0
    low_battery_percent: int = 20
    # Route speed tiers share the remote-monitoring page's three-axis values.
    # They remain upper bounds: the velocity envelope, boundary and Collision
    # Monitor can always lower the active command.
    navigation_speed_micro_mps: float = 0.30
    navigation_speed_low_mps: float = 1.50
    navigation_speed_medium_mps: float = 2.10
    navigation_speed_high_mps: float = 3.00
    navigation_lateral_micro_mps: float = 0.225
    navigation_lateral_low_mps: float = 1.125
    navigation_lateral_medium_mps: float = 1.575
    navigation_lateral_high_mps: float = 2.25
    navigation_turn_micro_rps: float = 0.525
    navigation_turn_low_rps: float = 2.625
    navigation_turn_medium_rps: float = 3.675
    navigation_turn_high_rps: float = 5.25
    navigation_sdk_max_vx_mps: float = 3.00
    navigation_sdk_max_vy_mps: float = 2.25
    navigation_sdk_max_yaw_rate_rps: float = 5.25
    navigation_boundary_speed_limit_max_mps: float = 3.00
    navigation_speed_accel_mps2: float = 0.80
    navigation_speed_decel_mps2: float = 1.00
    navigation_speed_final_mps: float = 0.15
    navigation_speed_update_seconds: float = 0.5
    # Every Nav2 leg first enters a coarse arrival circle. A normal stopping
    # waypoint is stationary-corrected and retried at the stricter tolerance;
    # after the configured re-approach budget it may continue only if fresh,
    # corrected poses remain in this coarse circle. Precision and dock points
    # always retain their stricter policy-specific tolerances below.
    coarse_goal_tolerance_m: float = 0.50
    normal_arrival_tolerance_m: float = 0.30
    precision_arrival_tolerance_m: float = 0.15
    arrival_reapproach_max_attempts: int = 1
    docking_goal_tolerance_m: float = 0.08
    docking_goal_yaw_tolerance_rad: float = 0.0872665
    # Arrival correction is split into bounded segments.  The legacy
    # max-distance is retained only as a fallback rolling clearance lookahead.
    arrival_adjust_max_distance_m: float = 0.50
    arrival_adjust_clearance_lookahead_m: float | None = None
    arrival_adjust_speed_mps: float = 0.08
    arrival_adjust_yaw_rate_rps: float = 0.10
    arrival_adjust_timeout_seconds: float = 30.0
    arrival_adjust_scan_max_age_seconds: float = 0.50
    arrival_adjust_safety_grace_seconds: float = 2.0
    arrival_micro_adjust_mode: str = "cmd_vel"
    # Compatibility/diagnostic value.  Post-yaw correction does not reject an
    # initial residual based on this legacy value; it is bounded by observed
    # travel, segment count, timeout, fresh localization and clearance.
    arrival_micro_adjust_max_initial_error_m: float = 0.45
    # Two bounded 0.30 m segments are allowed after the final heading.  The
    # ordinary 0.30 m business radius is enforced by the preceding fine
    # approach; post-yaw correction may finish in the 0.50 m coarse circle.
    arrival_micro_adjust_total_budget_m: float = 0.60
    arrival_micro_adjust_step_m: float = 0.30
    arrival_micro_adjust_max_steps: int = 2
    # Above this corrected residual, a normal Nav2 re-approach is no longer
    # trusted; stationary precision localization must recover first.
    arrival_nav2_reapproach_max_error_m: float = 1.50
    # While an off-click arrival waits for precise localization, retry the
    # self-heal request at this cadence without commanding motion.
    arrival_precision_recovery_retry_seconds: float = 5.0
    arrival_micro_goal_tolerance_m: float = 0.15
    arrival_ndt_max_fitness_score: float = 0.40
    arrival_convergence_samples: int = 3


@dataclass
class ObstacleSpeechConfig:
    enabled: bool = True
    announce: bool = True
    obstacle_clear_seconds: float = 3.0
    no_progress_seconds: float = 5.0
    min_progress_m: float = 0.5
    obstacle_max_distance_m: float = 0.9
    collision_limit_ratio: float = 0.6
    minimum_blocked_task_seconds: float = 300.0
    navigation_retry_seconds: float = 5.0
    max_recovery_attempts: int = 3
    reverse_distance_m: float = 0.25
    lateral_distance_m: float = 0.20
    recovery_speed_mps: float = 0.06
    recovery_timeout_seconds: float = 6.0
    rear_clearance_m: float = 0.70
    side_clearance_m: float = 0.80
    scan_max_age_seconds: float = 0.50
    evidence_enabled: bool = True
    evidence_snapshot_url: str = "http://127.0.0.1:9101/v1/snapshot/latest"
    evidence_timeout_seconds: float = 2.0
    evidence_retry_seconds: float = 30.0
    evidence_spool_dir: str = "/home/dogrobot/runtime/nx-edge/data/edge-agent/obstacle-evidence"


@dataclass
class WaypointSpeechConfig:
    status_dir: str = "/home/dogrobot/runtime/nx-edge/data/audio-status"
    timeout_seconds: float = 120.0
    poll_interval_seconds: float = 0.2
    enabled: bool = True
    # Waypoint blocking/non_blocking flags are authoritative while speech is enabled.
    block_navigation: bool = True


@dataclass
class StorageConfig:
    sqlite_path: str = "data/edge.db"
    # At the default five-second flush interval this retains roughly one hour
    # of offline trajectory while preventing stale batches from growing
    # without bound or blocking control events behind them.
    trajectory_outbox_limit: int = 720
    system_log_outbox_limit: int = 500


@dataclass
class MediaConfig:
    upload_url: str = ""
    map_upload_url: str = ""
    device_id: str = ""
    device_key: str = ""
    map_upload_timeout_seconds: int = 1800


@dataclass
class SceneSemanticsConfig:
    """Offline static-scene inference settings.

    The model is deliberately optional: map saving and navigation must remain
    usable before a licensed, park-specific checkpoint is deployed.
    """

    enabled: bool = False
    backend: str = "autoware_tensorrt"
    model_path: str = "/home/dogrobot/runtime/nx-edge/install/models/scene/ptv3_park_v1.onnx"
    engine_path: str = "/home/dogrobot/runtime/nx-edge/install/models/scene/ptv3_park_v1_fp16.engine"
    asset_catalog_path: str = "/home/dogrobot/platform/frontend/public/scene-assets/catalog.json"
    bundle_path: str = "/home/dogrobot/runtime/nx-edge/install/models/scene/autoware-ptv3-v4"
    plugin_path: str = ""
    inference_binary_path: str = "/home/dogrobot/runtime/nx-edge/install/ptv3/bin/roamerx_ptv3_cli"
    enable_detection: bool = True
    model_version: str = "ptv3-park-v1"
    confidence_threshold: float = 0.80
    min_support_frames: int = 3
    voxel_size_m: float = 0.10
    tile_size_m: float = 20.0
    tile_overlap_m: float = 1.0
    # Keep the offline semantic pass inside the Orin memory budget. Navigation
    # continues to use the complete 2D/3D map; this only bounds PTv3 input.
    max_points: int = 50_000
    nice_level: int = 10


@dataclass
class MappingConfig:
    map_dir: str = "/home/dogrobot/runtime/nx-edge/data/jszr/map"
    log_dir: str = "/tmp/roamerx_mapping_logs"
    ros_setup: str = "/opt/ros/humble/setup.bash"
    workspace_setup: str = "/home/dogrobot/robot/install/setup.bash"
    slam_binary: str = "/home/dogrobot/robot/install/robot_slam/lib/robot_slam/mapping"
    enu_binary: str = "/home/dogrobot/robot/install/robot_slam/lib/robot_slam/slam_enu_converter"
    slam_params_file: str = "/home/dogrobot/robot/install/robot_slam/share/robot_slam/config/config.yaml"
    unified_launch_file: str = "/home/dogrobot/robot/install/robot_slam/share/robot_slam/launch/unified_mapping.launch.py"
    mapping_unit_file: str = "/etc/systemd/system/roamerx-mapping.service"
    mapping_session_params_file: str = "/home/dogrobot/runtime/nx-edge/conf/mapping-origin-session.yaml"
    mapping_environment_file: str = "/home/dogrobot/runtime/nx-edge/conf/mapping-session.env"
    slam_command: str = (
        "exec ros2 launch robot_slam unified_mapping.launch.py"
    )
    mapping_unit: str = "roamerx-mapping.service"
    deployment_manifest: str = "/home/dogrobot/runtime/nx-edge/conf/mapping-deployment.json"
    deployment_manifest_required: bool = False
    navigation_script: str = "/home/dogrobot/robot/script/robot/start_navigation_real.sh"
    service_name: str = "/slam_state_service"
    service_type: str = "robots_dog_msgs/srv/MapState"
    start_service: str = "/slam/start_mapping"
    start_service_type: str = "std_srvs/srv/Trigger"
    save_service: str = "/slam/save_map"
    save_service_type: str = "std_srvs/srv/Trigger"
    start_data: int = 3
    save_data: int = 5
    command_timeout_seconds: int = 15
    save_wait_seconds: int = 7200
    dynamic_filter_enabled: bool = False
    dynamic_filter_voxel_size_m: float = 0.12
    dynamic_filter_min_points_per_voxel: int = 3
    dynamic_filter_clear_radius_cells: int = 1
    visibility_filter_enabled: bool = False
    visibility_filter_voxel_size_m: float = 0.3
    visibility_filter_min_free_observations: int = 1
    visibility_filter_max_hit_observations: int = 10
    visibility_filter_max_source_bytes: int = 268435456
    visibility_filter_output_suffix: str = "keyframe_visibility_loose03x"
    # Scan Context detection and diagnostics always run after a save. Applying
    # accepted loop closures to the factor graph is an explicit policy choice;
    # keep it off until Map Management has reviewed the candidate thresholds.
    auto_loop_optimization_enabled: bool = False
    localization_scan_context_check_binary: str = (
        "/home/dogrobot/robot/install/localization/lib/localization/"
        "localization_scan_context_check"
    )
    pcd2grid_binary: str = (
        "/home/dogrobot/robot/install/robot_slam/lib/robot_slam/pcd2grid_streaming"
    )
    # Navigation projects only obstacles above the height a quadruped can
    # deliberately traverse.  Keep this in one Edge config so offline loop
    # optimization produces the same PGM semantics as a freshly saved map.
    navigation_grid_min_height_m: float = 0.50
    navigation_grid_max_height_m: float = 0.75
    navigation_grid_min_points_per_cell: int = 3
    navigation_grid_support_radius_cells: int = 1
    auto_activate_uploaded_map: bool = True
    # A cloud map must remain usable for 3D NDT localization on a robot that
    # does not already have the source session directory.
    upload_point_cloud: bool = True
    preview_max_size: int = 1200
    rosbag_script: str = "/home/dogrobot/robot/script/robot/mapping_rosbag.sh"
    rosbag_stop_timeout_seconds: int = 45
    divergence_post_record_seconds: float = 3.0
    sensor_start_script: str = "/home/dogrobot/robot/script/robot/ensure_mapping_sensors.sh"
    sensor_start_timeout_seconds: int = 40
    warmup_data: int = 6
    indoor_warmup_data: int = 7
    origin_file: str = ""
    origin_state_file: str = ""
    origin_lock_duration_seconds: float = 10.0
    origin_lock_max_spread_m: float = 0.02
    origin_lock_sample_interval_seconds: float = 1.0
    origin_lock_no_signal_timeout_seconds: float = 3.0
    origin_topic_timeout_seconds: float = 1.0
    origin_lock_ttl_seconds: int = 1800
    origin_fix_topic: str = "/fix"
    origin_rtk_topic: str = "/rtk_pvh"
    origin_ntrip_status_topic: str = "/rtk/ntrip_status"
    heading_min_baseline_m: float = 0.20
    heading_max_std_deg: float = 5.0
    heading_max_age_seconds: float = 1.5
    # The receiver reports the primary-to-secondary antenna baseline, which
    # points opposite base_link +X on the current robot installation.
    heading_offset_deg: float = 180.0


@dataclass
class NavigationStackConfig:
    script_path: str = "/home/dogrobot/robot/script/robot/start_navigation_real.sh"
    command_timeout_seconds: int = 45
    rosbag_script: str = "/home/dogrobot/robot/script/robot/navigation_rosbag.sh"
    rosbag_stop_timeout_seconds: int = 45
    boundary_filter_dir: str = "/home/dogrobot/runtime/nx-edge/data/navigation_boundary"


@dataclass
class TeleopControlConfig:
    script_path: str = "/home/dogrobot/robot/script/robot/start_teleop_control.sh"
    command_timeout_seconds: int = 20


@dataclass
class PersonFollowConfig:
    detection_snapshot_path: str = "/run/roamerx/person_detections.json"
    detection_stale_seconds: float = 1.0
    control_interval_seconds: float = 0.15
    obstacle_stop_distance_m: float = 0.8


@dataclass
class SensorControlConfig:
    lidar_restart_script: str = "/home/dogrobot/robot/script/robot/restart_livox_sensor.sh"
    rtk_restart_script: str = "/home/dogrobot/robot/script/robot/start_rtk_ntrip.sh"
    command_timeout_seconds: int = 30
    lidar_settings_file: str = "/home/dogrobot/runtime/nx-edge/conf/lidar.yaml"
    lidar_device_config: str = "/opt/robot-driver/install/livox_driver/share/livox_driver/config/livox_config.json"
    imu_ssh_host: str = "3588"


@dataclass
class ChargeControlConfig:
    remote_host: str = "3588"
    service_name: str = "roamerx-charge-pile"
    working_directory: str = "/home/firefly/charge_pile_v1.0.3b/charge_pile_xg_lib_v1.0.3b/dog_send_three_states"
    executable: str = "/home/firefly/charge_pile_v1.0.3b/charge_pile_xg_lib_v1.0.3b/dog_send_three_states/dog_lying_down"
    return_executable: str = "/home/firefly/charge_pile_v1.0.3b/charge_pile_xg_lib_v1.0.3b/dog_send_three_states/dog_returning"
    controller_service_name: str = "robot-launch.service"
    arbiter_path: str = "/usr/local/sbin/roamerx-charge-pile-arbiter"
    arc_platform_egg: str = "arc_platform"
    ros_setup: str = "/opt/ros/humble/setup.bash"
    ros_domain_id: int = 24
    rmw_implementation: str = "rmw_zenoh_cpp"
    arc_state_topic: str = "/arc/arc_state"
    dock_state_topic: str = "/arc/dock_state"
    status_probe_path: str = "/usr/local/sbin/roamerx-charge-pile-status"
    pile_command_topic: str = "/arc/pile_ele_cmd"
    pile_result_topic: str = "/arc/pile_ele_result"
    arc_command_timeout_seconds: int = 18
    command_timeout_seconds: int = 90
    full_battery_percent: int = 95
    full_confirmation_samples: int = 3
    normal_restore_retry_seconds: float = 60.0
    normal_restore_max_attempts: int = 3
    thermal_recovery_delay_seconds: float = 10.0
    thermal_retry_cooldown_seconds: float = 60.0
    low_battery_start_percent: int = 20
    low_battery_rearm_percent: int = 25
    low_battery_confirmation_samples: int = 2
    low_battery_start_cooldown_seconds: float = 60.0
    manual_disconnect_auto_charge_pause_seconds: float = 300.0
    # Sitting on the dock slowly drains the battery.  When contact is already
    # confirmed there is nothing to drive, so charging can start by itself.
    # Off by default: enabling it makes the robot lie down and stop motion
    # without an operator pressing the charge button.
    auto_charge_on_dock_enabled: bool = False
    auto_charge_on_dock_percent: int = 20
    auto_charge_on_dock_confirmation_samples: int = 3
    auto_charge_on_dock_cooldown_seconds: float = 120.0
    auto_charge_idle_seconds: float = 600.0
    auto_charge_blind_attempt: bool = True
    # 接触是"狗身压住极片"的机械结果：盲试前先让机器人趴下，等姿态稳定再起桩。
    auto_charge_lie_down_settle_seconds: float = 12.0

    # Legacy configuration compatibility only; full charge never initiates posture changes.
    auto_charge_stand_up_after_full_charge: bool = False
    dock_status_poll_interval_seconds: float = 1.0
    dock_contact_wait_timeout_seconds: float = 300.0
    dock_probe_timeout_seconds: float = 20.0
    dock_current_wait_timeout_seconds: float = 30.0
    cooling_stop_eggs: tuple[str, ...] = (
        "push_image", "spline_daemon", "motion_control", "dog_task",
        "imu_daemon", "ecal2ros", "monitor", "zenoh_route",
    )
    normal_start_eggs: tuple[str, ...] = (
        "arc_platform", "monitor", "time_sync", "spline_daemon",
        "motion_control", "zenoh_route", "dog_task", "push_image",
        "ecal2ros", "imu_daemon",
    )
    cooling_stop_services: tuple[str, ...] = (
        "rkaiq_3A.service", "rknn_server.service", "lightdm.service",
    )
    normal_start_services: tuple[str, ...] = (
        "rkaiq_3A.service", "rknn_server.service", "lightdm.service",
    )


@dataclass
class PowerModeConfig:
    state_path: str = "/home/dogrobot/runtime/nx-edge/data/edge-agent/power_mode.json"
    cooling_marker_path: str = "/home/dogrobot/runtime/nx-edge/data/edge-agent/cooling_standby"
    monitoring_service: str = "roamerx-bike-bot.service"
    standby_audio_service: str = "roamerx-standby-audio.service"
    teleop_bridge_service: str = "roamerx-teleop-bridge.service"
    navigation_script: str = "/home/dogrobot/robot/script/robot/start_navigation_real.sh"
    normal_start_timeout_seconds: int = 240
    always_on_services: tuple[str, ...] = (
        "roamerx-dev-agent.service", "roamerx-robot-mcp.service",
        "roamerx-zenoh.service", "roamerx-5g-share.service",
    )
    controller_host: str = "3588"
    charge_arbiter_path: str = "/usr/local/sbin/roamerx-charge-pile-arbiter"
    controller_always_eggs: tuple[str, ...] = (
        # Keep only battery telemetry alive while charging. All sensor and
        # motion related eggs are stopped in cooling standby.
        "power_daemon",
    )
    controller_runtime_eggs: tuple[str, ...] = (
        "time_sync", "arc_platform", "monitor", "spline_daemon", "motion_control",
        "zenoh_route", "dog_task", "push_image", "ecal2ros", "imu_daemon",
    )
    controller_always_services: tuple[str, ...] = (
        "robot-launch.service",
    )
    controller_runtime_services: tuple[str, ...] = (
        "rkaiq_3A.service", "rknn_server.service", "lightdm.service",
    )


@dataclass
class AudioControlConfig:
    remote_host: str = "3588"
    remote_sink: str = "alsa_output.usb-SD_Audio_Device_2502171729-00.analog-stereo"
    nx_card: int = 2
    nx_control: str = "PCM"
    command_timeout_seconds: int = 10
    bluetooth_helper: str = "/home/firefly/dogrobot-runtime/bin/bluetooth-audio"
    bluetooth_timeout_seconds: int = 75


@dataclass
class CameraControlConfig:
    camera_service: str = "roamerx-bike-bot.service"
    camera_ssh_host: str = "3588"
    camera_device: str = "/dev/video11"
    camera_sensor_device: str = "/dev/v4l-subdev2"
    realsense_service: str = "roamerx-realsense.service"
    realsense_script: str = "/home/dogrobot/robot/script/robot/ensure_realsense_sensors.sh"
    realsense_enumerate_tool: str = "/opt/ros/humble/bin/rs-enumerate-devices"
    video_source: str = "rtsp://192.168.234.1:8554/test"
    camera_probe_host: str = "3588"
    command_timeout_seconds: int = 30
    realsense_settings_file: str = "/home/dogrobot/runtime/nx-edge/conf/realsense.yaml"
    realsense_base_config: str = "/home/dogrobot/robot/config/realsense.yaml"


@dataclass
class EdgeConfig:
    robot: RobotConfig
    mqtt: MqttConfig
    ros: RosConfig
    telemetry: TelemetryConfig
    safety: SafetyConfig
    obstacle_speech: ObstacleSpeechConfig
    waypoint_speech: WaypointSpeechConfig
    storage: StorageConfig
    media: MediaConfig
    mapping: MappingConfig
    navigation_stack: NavigationStackConfig
    teleop_control: TeleopControlConfig
    person_follow: PersonFollowConfig
    sensor_control: SensorControlConfig
    charge_control: ChargeControlConfig
    power_mode: PowerModeConfig
    audio_control: AudioControlConfig
    camera_control: CameraControlConfig = field(default_factory=CameraControlConfig)
    # Defaulted so existing constructions of EdgeConfig keep working; the
    # cross-check is pure monitoring and has no required configuration.
    imu_cross_check: ImuCrossCheckConfig = field(default_factory=ImuCrossCheckConfig)
    ros_callback_optimization: RosCallbackOptimizationConfig = field(
        default_factory=RosCallbackOptimizationConfig
    )
    scene_semantics: SceneSemanticsConfig = field(default_factory=SceneSemanticsConfig)

    @classmethod
    def load(cls, path: str | Path) -> "EdgeConfig":
        raw = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
        safety_raw = dict(raw.get("safety", {}))
        # Translate deployed legacy names instead of making an older robot
        # config fail to boot during a rolling Edge upgrade.
        if "normal_arrival_tolerance_m" not in safety_raw:
            legacy_normal = safety_raw.pop("final_waypoint_tolerance_m", None)
            if legacy_normal is not None:
                safety_raw["normal_arrival_tolerance_m"] = legacy_normal
        else:
            safety_raw.pop("final_waypoint_tolerance_m", None)
        safety_raw.pop("arrival_degraded_tolerance_m", None)
        standstill_raw = dict(raw.get("standstill", {}))
        if "linear_speed_threshold" in standstill_raw:
            safety_raw["standstill_linear_speed_threshold"] = standstill_raw["linear_speed_threshold"]
        if "angular_speed_threshold" in standstill_raw:
            safety_raw["standstill_angular_speed_threshold"] = standstill_raw["angular_speed_threshold"]
        if "standstill_hold_time" in standstill_raw:
            safety_raw["standstill_hold_time"] = standstill_raw["standstill_hold_time"]
        if "data_valid_delay" in standstill_raw:
            safety_raw["standstill_data_valid_delay"] = standstill_raw["data_valid_delay"]
        return cls(
            robot=RobotConfig(**raw["robot"]),
            mqtt=MqttConfig(**raw["mqtt"]),
            ros=RosConfig(**raw.get("ros", {})),
            telemetry=TelemetryConfig(**raw.get("telemetry", {})),
            safety=SafetyConfig(**safety_raw),
            obstacle_speech=ObstacleSpeechConfig(**raw.get("obstacle_speech", {})),
            waypoint_speech=WaypointSpeechConfig(**raw.get("waypoint_speech", {})),
            storage=StorageConfig(**raw.get("storage", {})),
            media=MediaConfig(**raw.get("media", {})),
            mapping=MappingConfig(**raw.get("mapping", {})),
            navigation_stack=NavigationStackConfig(**raw.get("navigation_stack", {})),
            teleop_control=TeleopControlConfig(**raw.get("teleop_control", {})),
            person_follow=PersonFollowConfig(**raw.get("person_follow", {})),
            sensor_control=SensorControlConfig(**raw.get("sensor_control", {})),
            charge_control=ChargeControlConfig(**raw.get("charge_control", {})),
            power_mode=PowerModeConfig(**raw.get("power_mode", {})),
            audio_control=AudioControlConfig(**raw.get("audio_control", {})),
            camera_control=CameraControlConfig(**raw.get("camera_control", {})),
            imu_cross_check=ImuCrossCheckConfig(**raw.get("imu_cross_check", {})),
            ros_callback_optimization=RosCallbackOptimizationConfig(
                **raw.get("ros_callback_optimization", {})
            ),
            scene_semantics=SceneSemanticsConfig(**raw.get("scene_semantics", {})),
        )
