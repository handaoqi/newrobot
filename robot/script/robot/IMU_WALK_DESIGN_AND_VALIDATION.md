# IMU 闭环直线行走 — 实机验证与对接说明


> **阅读提示（2026-11-21 修订）**
> 本文中的独立程序（Python + SDK 直连）是**算法验证工具**，不是接入形态：它临时占用 SDK 的 43988，
> 因此需要停 `roamerx-teleop-bridge`。**正式接入复用平台已上线的 MQTT 边缘控制模块（roamerx-edge-agent）**：
> 网页 → MQTT `teleop.skill` → edge-agent → `/teleop_cmd_vel` → 桥接 → 狗，不需要停桥接、不影响物理遥控。
> 可交付的是控制算法与实测指标，接入方式见第 6 节。前文涉及“停桥接”的内容只适用于验证工具。

- 日期：2026-11-20 夜（实机：ZSL-1A-07 / NX_XG3588）
- 目标：**只靠 IMU 闭环**实现直线行走，作为老师融合定位方案里的"IMU 主里程/直线段执行"能力
- 结论：已实机跑通。5 m @0.30 m/s，路径横向偏差 4.6 cm（约 0.5°），机体航向变化 0.9°

---

## 1. 为什么绕开 `/cmd_vel`（现场桥接的 bug）

`vel_cmd_udp_publisher`（systemd 单元 `roamerx-teleop-bridge.service`）在 `initRobot()` 后 **3 ms** 就调用
`checkConnect()`，而 SDK 的 UDP 握手实际约 1 s 才完成，于是：

```
[vel_cmd_udp_publisher] SDK checkConnect=false
[vel_cmd_udp_publisher] Native SDK is unavailable; navigation will use the vendor virtual-remote transport
bind: Cannot assign requested address      ← 开机 40 s 时 192.168.234.234 还没挂到网卡
client bind fail
model is empty, please wait..
vendor remote protocol is ready
```

`checkConnect=false` 被**一次性锁存**，整个进程生命周期都走虚拟遥控；而虚拟遥控有最小摇杆抬升
（旧映射 `sdk_max_vx=0.5` + 无条件抬到 0.55），所以小速度指令全部变成同一个速度、yaw 被放大 2.2 倍。

**实测反证**：手动绑定 43988（先停桥接），`t=1 s` 就 `checkConnect=True`，电量/rpy/bodyVel/gyro 全部正常。
→ 修法只有 5 行（重试 checkConnect），但需要重编 `robot_navigo`；今晚选择**不重编**，直接 Python 绑 SDK。

---

## 2. SDK 直连的硬约束（都是实测报错原文）

| 约束 | 报错/现象 | 处理 |
|---|---|---|
| 单客户端 | 第二个客户端 `error async_receive_from`，数据全 0 | 先 `sudo systemctl stop roamerx-teleop-bridge` |
| 只能绑 **43988** | 绑别的端口收不到状态（3588 只往 43988 回） | `initRobot(local_ip, 43988, dog_ip)` |
| 非零 vx ≥ 0.05 | `invalid velocity in x-axi, expect -3~-0.05/0.05~3.0 m/s`(0x3013) | 死区内夹到 0.05 或 0 |
| 非零 wz ≥ 0.02 | `invalid yaw velocity, expect -3~-0.02/0.02~3.0 rad/s` | 死区内夹到 0.02 或 0 |
| 先起立 | `Cannot transition to 'move' state: must transition to 'standUp' first.` | 先 `standUp()`，等 4 s |
| 客户端断开 | 运控回安全姿态（狗会自己趴下） | 一次会话内做完全部动作，末尾保持站立 |

---

## 3. 控制结构（`imu_straight.py`）

```
航向环   θ = ∫(gyro_z − bias)dt，慢修正 0.002·wrap(yaw_sdk − θ)   （τ≈10 s）
         w_cmd = Kp_yaw·wrap(θ_ref − θ) − Kd_yaw·(gyro_z − bias)     Kp=1.2, Kd=0.08
速度环   vx_f = 低通(vx, τ≈0.4 s)
         v_cmd = v_ref + Kp·e + Ki·∫e − Kd·dvx_f/dt，再限斜率 0.15 m/s²   Kp=0.6, Ki=0.15, Kd=0.06
距离环   ∫vx dt ≥ D − brake 停；brake≈0.02–0.08 m
输出     SDK HighLevel.move(vx, 0, wz)，50 Hz
```

**为什么航向用陀螺积分**：5 m 那段用 SDK 融合 yaw 做反馈时，环里误差一直 0.5–0.9°"看着没偏"，
而 LIO 真值机体 yaw 已经转了 −2.7°——融合 yaw 在步态冲击下跟不住真实转动。换陀螺后同一段只转 −0.9°。

---

## 4. 实测指标（LIO /odom/lio_odom 作真值，运动段按速度>0.08 m/s 切）

| 试验 | 路径长 | 终点横偏 | 最大横偏 | RMS | 机体 yaw 变化 |
|---|---|---|---|---|---|
| 2 m @0.10（慢速步态） | 1.92 m | +0.03 m | 0.036 m | 0.019 m | −0.4° |
| 5 m @0.30（SDK 融合 yaw 做航向） | 5.93 m | −0.046 m（−0.44°） | −0.050 m | 0.016 m | **−2.7°** |
| 5 m @0.30（**陀螺航向**） | 4.72 m | −0.046 m（−0.56°） | −0.047 m | 0.022 m | **−0.9°** |
| 1.5 m @0.30（陀螺航向） | 1.75 m | −0.006 m | 0.022 m | 0.009 m | −0.6° |

注："路径长"用 LIO 计；SDK 的 bodyVel 积分比 LIO 少约 20%（见 §5）。

---

## 5. 标定结论（下一版要写进配置）

| 项 | 实测 | 用途 |
|---|---|---|
| `k_dist` | **≈1.2**（SDK 速度积分 4.92 m ↔ LIO 5.93 m） | 距离环乘系数，或直接用 vx/1.2 积分 |
| 陀螺 yaw 零偏 | 站立 +0.004~0.006 rad/s（0.2~0.3°/s）；趴姿 0.08–0.10 °/s | 每次起步前 0.5 s 静止标定 |
| 速度死区 | 0.05 m/s | 指令夹取 |
| 角速度死区 | 0.02 rad/s（1.15°/s） | 小航向修正只能脉冲 |
| 起步延迟 | 约 0.5–1 s（从指令到 vx 起来） | 距离环用积分而不是时间 |
| 低速步态 | 0.10 m/s 时会切"小碎步"（步幅小、步频高） | 演示建议 ≥0.25 m/s |

---

## 6. 与老师方案的对接位置

老师的方案（`机器狗融合定位导航完整方案`）里，IMU（BMI085 + ZUPT）是**巡航段主里程**，输出
`imu_odom`（odom→base_link）送给 Autoware `ekf_localizer`。本程序对应的是更靠下的一层：

```
Autoware planner → (期望速度/航向)
        ↓
本程序：IMU 闭环直线行走（航向保持 + 速度 PID + 距离环）
        ↓
SDK HighLevel.move(vx, 0, wz)   或   /cmd_vel（修好桥接后）
```

对接要点：
1. **输入**：目标航向（绝对或相对当前）、速度、距离/持续时间；
2. **输出**：vx、wz；以及日志（θ、yaw_sdk、vx、wz、cmd），可直接喂给 EKF 做观测质量评估；
3. 若走 `/cmd_vel` 路线，**必须先修桥接的 checkConnect**（否则小速度全被虚拟遥控吃掉）；
4. SDK 单客户端：与 `roamerx-teleop-bridge` 互斥，不能同时开；
5. `/cmd_vel` 路线还有 localization `status==3` 闸门，SDK 直连没有这个约束（也不依赖地图）。

---

## 7. 未完成 / 风险

1. **距离标定 `k_dist`** 只跑了两段，需在 10–20 m 上复标；
2. 只在平直走廊验证，未测坡道/地毯/湿滑；
3. 没有避障（本程序不接激光）；融合方案里应由上层负责；
4. 陀螺航向的慢修正依赖 SDK yaw，若 SDK yaw 长时漂移，仍会带去几度误差；
5. 桥接 bug 未修（要重编 `robot_navigo`），标准 `/cmd_vel` 路径目前仍是虚拟遥控；
6. 会话交接：脚本退出会断 SDK 客户端，运控回安全姿态（趴下），所以测试要"一次会话做完、末尾保持站立"。

---

## 8. 文件与用法（都已落到 `/home/dogrobot/robot/script/robot/`）

| 文件 | 作用 |
|---|---|
| `imu_sdk_walk.py` | SDK 封装（连接、状态、move 死区夹取）+ Walk 控制类 |
| `imu_straight.py` | 主程序：起立 →（可选转向）→ 直线行走 →保持站立 |
| `imu_sdk_hold.py` | 只起立并保持（不移动） |
| `imu_sdk_run.py` | 一次会话内：起立 → 走一段 → 保持 |
| `lio_rec.py` | 只读记录 `/odom/lio_odom` 作真值 |
| `imu_walk_diag.sh` | 只读诊断（SDK 连接/桥接版本/定位闸门/话题频率/运控模式） |

```bash
# 先停桥接（SDK 单客户端）
sudo systemctl stop roamerx-teleop-bridge

# 直线走 5 m，速度 0.30 m/s
python3 /home/dogrobot/robot/script/robot/imu_straight.py --distance 5.0 --speed 0.30

# 先左转 5° 再走 2 m
python3 .../imu_straight.py --turn-deg 5 --distance 2.0 --speed 0.25

# 只起立保持
python3 .../imu_sdk_hold.py

# 恢复平台遥控
sudo systemctl start roamerx-teleop-bridge
```


---

## 9. 15 m 长距离实机结果（2026-11-21 00:15）

| 项 | 值 |
|---|---|
| 指令 | 15.0 m @ 0.30 m/s，dist_scale=1.2 |
| SDK 积分距离 | 14.91 m（标定后） |
| 用时 | 42.6 s（平均 0.35 m/s） |
| 航向（陀螺积分） | 漂 **−0.04°**，全程最大偏差 0.81° |
| 航向（SDK 融合 yaw） | 漂 +2.23°（与陀螺差 2.3°，再次说明融合 yaw 不可作为航向真值） |
| 航向环输出 | cmd_w 均值 **+0.0144 rad/s（+0.83°/s）**，max 0.036 —— 闭环在持续抵消狗的右偏趋势 |
| 速度 | cmd_v 恒 0.300，vx 均值 0.300（std 0.053） |
| LIO 真值 | **本趟 LIO 发散**（`/localization_info.status=4`、`/odom/lio_odom` 中断），横向偏差未能取到 |

结论：15 m 内航向保持住了（±0.8°），且能看出闭环在做"常值偏航率"的对抗——这正是加航向积分项的目的。
下一步若要给出 15 m 的横向偏差数字，需要先解决 LIO 在长距离/多次转向后的发散问题。

## 10. 封装与速度

- 已封装成独立 CLI：`imu_straight.py`（主程序）+ `imu_sdk_walk.py`（SDK/控制类）+ `imu_sdk_hold.py` / `imu_sdk_run.py` / `imu_sdk_stabilize.py` / `lio_rec.py` / `imu_walk_diag.sh`；
- 使用说明：`/home/dogrobot/robot/script/robot/IMU_WALK_README.md`；
- 速度可调：`--speed`，死区 0.05 m/s，实测 0.10（小碎步）/ 0.30（正常步态），代码上限已放到 0.60；高速需同步调 `--timeout` 与 `brake`。


---

## 11. 现场操作补充：物理遥控器与桥接互斥（2026-11-21 实测）

- `roamerx-teleop-bridge.service` 运行时会持有厂商的**虚拟遥控会话**（unit 注释原文 "owns the sole virtual-remote session"），
  此时**物理遥控器被锁住**——今晚出现过"只有视频流、遥控器无反应"，停掉桥接后遥控器立即恢复。
- 结论：现场两种操作方式互斥：
  - 用**物理遥控器** → `sudo systemctl stop roamerx-teleop-bridge`；
  - 用**平台远控/导航** → `sudo systemctl start roamerx-teleop-bridge`。
- 该服务 enabled，开机自启；收工时要按现场需要选择保留哪一种。
