# BMI088 地理定位控件修复

## 朝向提示布局

“BMI088 X轴朝向（°，北为0）”原先与输入框位于同一个可压缩 flex 栏，右侧三个操作按钮占据宽度后标签会折行。现在标签独占完整一行，下方使用固定网格排列输入框及三个 34×34 操作按钮。局部尺寸覆盖平板样式的 44 像素最小尺寸，避免按钮超出网格。

1440、390、320 像素视口均验证标签只有一行，控件没有横向溢出，标签仍与朝向输入框保持无障碍关联。

## 等待配对与按钮状态

现网状态为 `anchor_unpaired`，BMI088 健康且连续静止，`can_reanchor=true`、`can_align=false`。此前静止重置清除了旧 INS 锚点配对；同一次缓存 Google 查询不能重新绑定新运行代次。朝向对齐需先获得与当前 INS 数据配对的新锚点。

前端补充重新锚定按钮的具体禁用原因，以及操作执行中的状态提示。成功反馈与最新阻塞状态同时显示，避免旧成功信息遮住锚点未配对、IMU 精度越限等新状态。设备离线，状态时间缺失、过期或明显超前时禁用操作。

2026-12-30 通过真实现网页面执行一次 `geo_location.reanchor`，命令 `f9730c71-4d14-4df8-a29b-18974bed961e` 成功，经平台 API、MQTT 和 Edge 取得新 Google 锚点并与当前 BMI088 配对。遥测从 `anchor_unpaired` 变为 `heading_unaligned`，`can_align=true`，传感器真实朝向仍为空。机器保持 `cooling_standby`、`charging=false`、`charging_requested=false`，未发送运动、重置或朝向对齐命令。

## 发布与验证

- 前端单元测试 232 项通过。
- Playwright 三个视口验证朝向编辑、命令等待、重置后的未配对状态、重新锚定后恢复对齐、精度越限及状态过期和离线时禁用。
- 真实现网页面三个视口均通过，控件没有脚本错误或横向溢出；重新锚定的真实恢复路径已验证。
- 使用最新现网源码构建，仅替换 `RobotGeoLocation.vue`，保留现网其他组件；入口为 `assets/index-dfcdb9df.js`。
- 云端备份为 `/opt/roamerx/shared/backups/geo-heading-controls-20261230/`；本机截图及报告位于 `.cache/geo-heading-controls-20261230/`。

BMI088 安装角、真实传感器 X 轴朝向及移动误差仍需现场标定验证，不能把未填写的朝向当作正北。静止重置的其他实现及验收见 [BMI088 静止重置与初始航向](IMU_STATIONARY_RESET_20261230.md)。
