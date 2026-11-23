# 导航传感器说明

更新时间：2026-11-24
适用平台：NX_XG3588（NX 为 ROS 定位、导航和传感器计算板；3588 运行厂商运动控制镜像）

## 1. 结论与传感器清单

当前定位和导航的传感器链路如下：

| 传感器 | NX 驱动与 ROS 话题 | 定位/导航用途 |
| --- | --- | --- |
| Livox Mid-360 激光雷达 | `livox_lidar_publisher` → `/front_lidar` | NDT 地图匹配、短时 LiDAR 里程计、障碍物感知 |
| 3588 本体 IMU | `imu_daemon` → eCAL `attitude_data` → `body_imu_bridge` → `/imu/body` | 导航 FAST-LIO 的惯性输入，原生约 1 kHz |
| Mid-360 雷达内置 IMU | 同一 Livox 驱动 → `/front_lidar/imu` | 正式建图的惯性输入、导航时基交叉检查 |
| Sixents RTK（含双天线航向） | `sixents_gps_driver` → `/rtk_pvh` → `rtk_ntrip_bridge` → `/fix` | 有效 RTK 解时的位置与航向约束 |

`/laser_scan` 是 `/front_lidar` 点云转换并剔除机身点后的导航扫描。导航主里程计 `/odom/lio_odom` 由 Mid-360 点云和本体 IMU 紧耦合产生；独立的 `/odom/lidar_odom` 是点云帧间匹配结果。

核验时，Mid-360 点云和内置 IMU 均持续发布。RTK 驱动和桥接节点已运行，但读取到 `/fix.status=-1`、卫星数为 3、双天线基线为 0，尚无有效 RTK 解；定位会按质量门限拒绝该次 RTK 修正并使用 LiDAR+IMU 工作。

## 2. 调整前的链路与问题

调整前的导航里程计链如下：

```text
3588 运动控制器
  └─ /odom/mc_odom ──> odom_to_tf_broadcaster ──> /odom/nav2、odom→base_link

Mid-360 点云 + 内置 IMU
  └─ /front_lidar、/front_lidar/imu ──> localization ──> /odom/localization_odom（map→base_link）
```

`/odom/mc_odom` 的时间戳来自控制器启动后的单调时钟，且其航向会相对 LiDAR 地图漂移。它不应作为 Nav2 的主定位里程计。此前定位模块已经关闭了将 `mc_odom` 用作 NDT 初值预测，但仍用它维持 `map→odom` TF；这会让导航执行层仍依赖低精度控制器里程计。

## 3. 本次调整设计

Nav2 的 `/odom/nav2` 与 `odom→base_link` 来自 Mid-360 点云和本体 IMU 融合结果。3588 控制器里程计仍不参与导航位姿估计。

```text
Mid-360 点云 + 3588 本体 IMU
  └─ FAST-LIO → /odom/lio_odom → localization（NDT/VGICP 地图校正）
       └─ /odom/localization_odom（map→base_link）
            └─ odom_to_tf_broadcaster
                 ├─ /odom/nav2（odom→base_link，ROS 当前时间戳）
                 ├─ odom→base_link
                 └─ map→odom（恒等变换）
```

实现原则：

1. `odom_to_tf_broadcaster` 的输入切换为 `/odom/localization_odom`，输出保持 `/odom/nav2`。
2. 输入消息的 `map` 坐标被规范为 Nav2 使用的 `odom` 坐标；同时发布恒等 `map→odom`，因此位姿数值保持不变且坐标树连续。
3. 定位模块停止发布 TF，避免它与转换节点同时发布 `map→odom` 或 `odom→base_link`。
4. 定位模块在本配置下不再订阅 `mc_odom`；控制器里程计不参与定位、TF 或 Nav2 里程计链。
5. 传感器健康状态中的 `odometry` 监测目标改为 `/odom/localization_odom`，使平台展示的里程计与实际导航来源一致。

## 4. 修改范围

| 文件 | 修改内容 |
| --- | --- |
| `robot/src/localization/localization/config/config.yaml` | 关闭定位节点 TF 发布，说明 `mc_odom` 不属于定位和 Nav2 位姿链。 |
| `robot/src/localization/localization/apps/localization_nodelet.cpp` | 仅在需要 NDT 控制器预测或定位节点自有 TF 时订阅控制器里程计。 |
| `robot/src/navigation/src/robot_navigo/launch/navigation_bringup.launch.py` | 将 `/odom/nav2` 的输入改为 `/odom/localization_odom`，启用恒等 `map→odom`。 |
| `robot/src/navigation/src/robot_navigo/src/tf_publisher.cpp` | 规范 `/odom/nav2` 的 `odom`/`base_link` 帧并统一发布对应 TF。 |
| `robot/src/navigation/src/robot_navigo/src/sensor_health_monitor.cpp` | 监测定位里程计而不是控制器里程计。 |

## 5. 验收标准与回退

修改后应验证：

1. `/odom/nav2` 的发布者是 `odom_to_tf_broadcaster`，其 `header.frame_id` 为 `odom`、`child_frame_id` 为 `base_link`，且时间戳为当前 ROS 系统时间。
2. `/odom/nav2` 的位姿与 `/odom/localization_odom` 一致（在 `map→odom` 恒等条件下数值相同）。
3. TF 树中仅由 `odom_to_tf_broadcaster` 发布 `map→odom` 和 `odom→base_link`，不存在多发布者冲突。
4. `/localization_info.status == 3`，且 Nav2 的 planner、controller、BT navigator 处于 `active [3]`。
5. 全程不发送导航目标或速度命令；验证仅检查话题、TF 和节点状态。

如需回退，可恢复导航启动参数为 `input_odom_topic: /odom/mc_odom`、`publish_map_to_odom: false`，并将定位配置 `send_tf_transforms` 恢复为 `true`，然后重建并重启导航。仅在确认 Mid-360+IMU 定位不可用时使用该回退方案。

## 6. 本次实施与验收记录

本次已在 NX 现役工作区完成与开发仓库一致的部署，并执行：

```bash
colcon build --packages-select localization robot_navigo --parallel-workers 4
```

构建和安装均成功。随后使用 `script/robot/start_navigation_real.sh` 依次停止 Nav2、重启定位、恢复地图并重新启动 Nav2；未下发导航目标或速度命令。

实际 ROS 核验结果：

| 核验项 | 结果 |
| --- | --- |
| 转换节点输入 | `/odom/localization_odom` |
| `/odom/localization_odom` | `localization` 唯一发布；由转换节点和健康监测订阅 |
| `/odom/nav2` | `odom_to_tf_broadcaster` 唯一发布；`controller_server` 与 `bt_navigator` 订阅 |
| `/odom/mc_odom` | `dog_task` 仍发布，但订阅数为 0，不参与定位和导航 |
| `/odom/nav2` 帧 | `header.frame_id=odom`、`child_frame_id=base_link` |
| `map→odom` | 恒等变换（零平移、单位四元数） |
| 定位状态 | `/localization_info.status = 3` |
| Nav2 生命周期 | `planner_server`、`controller_server`、`bt_navigator` 均为 `active [3]` |
| 传感器健康 | LiDAR、内置 IMU、`/laser_scan` 与 `/odom/localization_odom` 均在线 |

验收时 RTK 仍无有效解，因此运行中的定位源为 `ndt_imu`；这不影响本次将 Nav2 里程计切换为 Mid-360+IMU 融合结果。

## 7. 3588 本体 IMU 接入记录（2026-11-24）

- SSH 查询确认活动本体流由 `/dev/ttyS1`、921600 波特率的厂家 `imu_daemon` 产生；独立的 IIO BMI088 为 100 Hz，本次未修改它。
- 新服务 `roamerx-body-imu.service` 安装在 3588 并启用开机启动。C++ 逐帧发布 `/imu/body`，不使用定时器补帧或限频；实测源频率约 994 Hz，NX 接收约 995 Hz。
- 输出类型为 `sensor_msgs/msg/Imu`，frame 为 `base_link`，加速度单位 m/s²、角速度单位 rad/s，保留厂家纳秒时间戳。厂家四元数字段实际填充顺序与名称不符，桥接层已按实测修正。
- 雷达当前使用 TAI、本体流使用 UTC，两者相差 37 秒。导航配置 `navigation_body_imu.yaml` 使用 `common.time_offset_lidar_to_imu=-37.0`，由 FAST-LIO 内部对齐；NX 与 3588 系统时间另有约 2.24 秒差，未修改两台设备的系统授时。
- 本体流与雷达 IMU 的相对时差平均约 1.8 ms。导航启动前检查原生频率、单调时间戳及传感器相对时差；断流或不满足要求时不启动新导航。
- LiDAR→本体外参采用现役厂家 `base_link→livox_frame` 标定，静止初始化门限改为 3000 个样本。定位保持直接 `use_imu=false`，通过 LIO 使用本体 IMU，避免重复融合。
- 实机验证：LIO 确认订阅 `/imu/body`，3055 样本完成初始化；连续 10 秒定位状态均为 3，LIO 约 10 Hz，静止 XY 最大变化约 3.4 mm。Nav2 执行节点已恢复启用。
- 验证后 01:55:14，自动充电流程开始，随后按现有电源策略停止导航、雷达及厂家 IMU 源；桥接服务保持等待状态。未强制退出充电或重新启动被电源策略停止的进程。
- 原有雷达/NX 时基差仍会使 Nav2 的扫描 TF 过滤器报告时间不匹配。此次只对齐 LIO 的雷达和本体 IMU 输入，没有修改全局系统授时或完成移动导航验收。
- 本次仅做静止验证，没有发送运动指令或导航目标，也没有重新测量 IMU 安装杆臂。正式建图继续使用原来的雷达 IMU 配置。

详细构建和运行说明见 `robot/src/tools/roamerx_body_imu_bridge/README.md`。
