# IMU 闭环直线行走（SDK 直连版）— 使用说明

只靠 IMU（陀螺航向 + 速度反馈）走直线/定距，**运行时不依赖 LIO、地图、NDT、Nav2**。
（`lio_rec.py` 只是可选的"尺子"，用来事后核对直线度；不跑它也照常走。）

实机验证：5 m 横偏 4.6 cm；15 m 航向最大偏差 0.81°、42.6 s。程序结束时会打印
**IMU 自评**（航向最大偏差/RMS），不需要任何外部真值。

---

## 1. 前置（每次测试都要）

```bash
# SDK 是单客户端协议，必须先让出 43988
sudo systemctl stop roamerx-teleop-bridge
```

- 狗在地面、前方净空；
- **物理遥控器与桥接互斥**：桥接运行时它持有厂商虚拟遥控会话，物理遥控器会被锁住（实测）。
  要让遥控器接管，先 `sudo systemctl stop roamerx-teleop-bridge`；要让平台远控，再 start。
- 趴姿/站姿都可以：**趴着会自动起立**，已经站着就直接走（不发任何姿态指令）；
- 结束测试后恢复平台遥控：

```bash
sudo systemctl start roamerx-teleop-bridge
```

> 注意：脚本退出 = SDK 客户端断开，运控会自己回安全姿态（趴下）。
> 想让它站着，就别结束进程（`imu_sdk_hold.py` 或 `imu_straight.py` 走完会保持站立）。

---

## 2. 用法

```bash
cd /home/dogrobot/robot/script/robot

# 只起立并保持（不移动）
python3 imu_sdk_hold.py

# 直线走 5 m，速度 0.30 m/s
python3 imu_straight.py --distance 5.0 --speed 0.30

# 先原地左转 5°，再走 2 m
python3 imu_straight.py --turn-deg 5 --distance 2.0 --speed 0.25

# 开环对照（关掉航向闭环，用来证明闭环有效）
python3 imu_straight.py --distance 3 --speed 0.30 --no-yaw-hold

# 只做原地转向
python3 imu_straight.py --distance 0 --turn-deg 15

# 可选：记录 LIO 做事后核对（不跑也不影响行走）
python3 lio_rec.py --duration 60 --out /tmp/lio.csv

# 只读诊断（SDK 连接状态 / 桥接版本 / 定位闸门 / 话题频率）
bash imu_walk_diag.sh
```

### 参数

| 参数 | 默认 | 说明 |
|---|---|---|
| `--distance` | 1.0 | 走多少米（0 = 只转向/只保持） |
| `--speed` | 0.10 | 速度 m/s。死区 0.05；**实测 0.10=小碎步，0.30=正常步态**；可到 0.5（未充分验证） |
| `--turn-deg` | 0 | 起步前原地转多少度（正=左转） |
| `--dist-scale` | 1.2 | SDK 速度积分 → 真实距离的比例（LIO 标定值） |
| `--timeout` | 150 | 单段超时 s |
| `--kp-v/--ki-v/--kd-v` | 0.6/0.15/0.06 | 速度环 PID |
| `--kp-yaw/--ki-yaw/--kd-yaw` | 1.2/0.25/0.08 | 航向环 PID（I 用来吃常值偏航率） |
| `--no-yaw-hold` | 关 | 关航向闭环（开环对照） |
| `--restake` | 关 | 已站姿时也先 standUp 重新落足（默认不做，避免多余动作） |
| `--csv` | 空 | 轨迹 CSV 路径 |

---

## 3. 控制结构

```
航向  θ = ∫(gyro_z − bias)dt ，慢修正 0.002·wrap(yaw_sdk − θ)（τ≈10 s）
      w = Kp·err + Ki·∫err − Kd·gyro_z
速度  vx 低通 τ≈0.4 s → PID → 斜率限幅 0.15 m/s² → 夹到 [0.05, 0.60]
距离  ∫vx·dist_scale dt ≥ D − brake 停
输出  SDK HighLevel.move(vx, 0, wz)，50 Hz
```

**为什么航向用陀螺而不是 SDK 的融合 yaw**：5 m @0.30 实测，SDK 融合 yaw 只报 −1.0°，
LIO 真值机体实际转了 −2.7°——融合 yaw 在步态冲击下跟不住。换陀螺后同一段只转 −0.9°。

---

## 4. SDK 的硬约束（实测报错原文）

| 约束 | 报错 | 处理 |
|---|---|---|
| 单客户端，只能绑 **43988** | 第二个客户端数据全 0 / `error async_receive_from` | 先停桥接 |
| 非零 vx ≥ 0.05 | `invalid velocity in x-axi, expect -3~-0.05/0.05~3.0 m/s`(0x3013) | 死区夹取到 0.05 或 0 |
| 非零 wz ≥ 0.02 | `invalid yaw velocity, expect -3~-0.02/0.02~3.0 rad/s` | 死区夹取到 0.02 或 0 |
| 先起立 | `Cannot transition to 'move' state: must transition to 'standUp' first.` | 趴姿时先 standUp |
| 不支持侧移 | `linear.y` 无效（实测） | 左右只能用转向+直走近似 |

---

## 5. 实测指标

程序每次结束会打印 **IMU 自评**（航向最大偏差 / RMS），这是运行自带的指标，不需要 LIO。
下表里的横向偏差是**事后**用 LIO 量的（仅验证用；那几趟 LIO 正常时才有数）。

| 试验 | 路径长 | 终点横偏 | 机体 yaw 变化 |
|---|---|---|---|
| 2 m @0.10 | 1.92 m | +0.03 m | −0.4° |
| 5 m @0.30（SDK yaw 做航向） | 5.93 m | −0.046 m | **−2.7°** |
| 5 m @0.30（陀螺航向） | 4.72 m | −0.046 m | **−0.9°** |
| 15 m @0.30（陀螺航向） | 14.9 m（标定后） | LIO 本趟发散，未取到 | 陀螺 −0.04° / SDK +2.2°（两者差 2.3°） |

15 m 那趟航向环一直在给 +0.83°/s 的常值修正（cmd_w 均值 +0.0144 rad/s），
说明狗本身有右偏趋势，闭环在持续把它拉回来。

---

## 6. 已知限制

1. 距离系数 `dist_scale≈1.2` 只标了两段，长距离需复标；
2. 15 m 那趟 LIO 发散（`/localization_info.status=4`、`/odom/lio_odom` 中断），**只影响事后核对**，不影响程序运行；
3. 陀螺航向长时会有零偏/温漂累积（0.1–0.3°/s 量级），靠慢修正 SDK yaw 拉；
4. 无避障（不接激光）；上层负责；
5. 桥接 bug（`checkConnect` 调用过早）未修，标准 `/cmd_vel` 路径仍是虚拟遥控，需要重编 `robot_navigo` 才能用；
6. 高速（>0.35 m/s）未验证，`brake`/超时需要按速度调。

---

## 7. 与融合定位方案的对接

本程序是"IMU 闭环执行层"：输入目标航向/速度/距离，输出 `vx, wz`。
老师的 Autoware 方案里它对应"IMU 主里程 + 直线段执行"，可以：
- 作为独立 demo（当前形态）；
- 或把航向/速度环接到 `/cmd_vel`（需先修桥接的 checkConnect，否则小速度被虚拟遥控吃掉）；
- 日志（θ、yaw_sdk、vx、wz、cmd）可直接作为 EKF 观测质量的评估输入。

---

## 8. 文件

| 文件 | 作用 |
|---|---|
| `imu_straight.py` | 主程序（转向/直线/保持） |
| `imu_sdk_walk.py` | SDK 封装（连接、死区夹取、状态）+ Walk 控制类 |
| `imu_sdk_hold.py` | 只起立并保持 |
| `imu_sdk_run.py` | 一次会话：起立→走→保持 |
| `imu_sdk_stabilize.py` | 切回静态站姿（standUp）并保持 |
| `lio_rec.py` | 只读记录 LIO 真值 |
| `imu_walk_diag.sh` | 只读诊断 |
