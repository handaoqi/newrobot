# 机器人位置与卫星地图

## 实机核实（2026-12-28）

| 项目 | 结果 |
| --- | --- |
| 现有模组 | Quectel RG255AA-CN，USB 2c7c:600b |
| AT+CGMM / AT+CGMR | RG255AA / RG255AACNAAR02A01M16 |
| 当前注册网络 | NR5G-SA，中国联通 MCC 460 / MNC 01，N78 |
| 当前服务小区 | 064C55101，TAC 63011；保留模组原始十六进制字符串 |
| 可用只读采集 | CSQ、QNWINFO、QENG servingcell、CGMM、CGMR |
| 专用 AT 口 | ttyUSB1，quectel-CM 占用；定位采集保留此口给拨号进程 |
| 实测查询口 | ttyUSB2，MODEM Interface，可返回上述查询结果 |
| GNSS / 内置免费 LBS | 尚未验证，不能视为支持，也不能以 ERROR 或同系列资料认定不支持 |
| 外部 LBS | 按用户要求禁用，不申请密钥、不调用第三方基站解析接口 |

只读 CLAC 查询返回定位相关命令名 MYGPSPOS，但在本次有界查询中未收到完整结束标记。
命令名不足以确认功能、参数、坐标系、天线要求或免费服务可用性；未尝试启动 GPS、网络定位或 Wi-Fi 扫描。
后续原生定位接入须取得当前型号/固件对应文档并验证真实输出，不能套用 RG255C 的 QGPS 指令。

资料核实入口：

- https://forumschinese.quectel.com/t/11419 （RG255AA-CN 型号与 AT 手册讨论）
- https://forums.quectel.com/t/42931 （RG255C GNSS 天线讨论，仅用于区分不同型号）

## 行为与接口

- 设备独立位置线程每秒更新，不依赖视觉检测或正常工作模式；服务基站查询沿用正常 10 秒、待机 15 秒周期。
- 采集使用进程锁、串口独占和命令超时；端口被占用则跳过，不停止拨号进程，不改 APN、频段或拨号模式。
- 基站多行解析区分 LTE、NR SA、NR NSA。NSA 附加行没有全局小区编号时保持缺失，不拼造 NR 编号。
- 来源优先级：RTK fixed/float、已标定且正常定位的 SLAM、模组 GNSS、普通 GNSS、免费内置基站定位、最后可信位置。
- 恢复高优先级来源需要 3 个不同的有效采样；原来源失效立即降级。同一份数据反复计算不算新采样。
- RTK/SLAM/GNSS 有效期 3 秒，基站定位 30 秒；历史位置保留原采样时间，不作为实时位置。
- 当前模组定位显示“能力待验证”，基站经纬度显示“暂无免费基站经纬度解析”。其他来源坐标不能填入这两栏。
- `GET /api/robots/{id}/geo-location/` 返回 module、cells、cells_sampled_at、sources、selected；同样数据通过机器人 status.geo_location 提供给页面。
- 各位置使用 WGS84，包含 source、status、sampled_at、accuracy_m。精度未知用 null；拟合残差不是定位精度。
- 现有 Esri 卫星瓦片保持使用。无经纬度时不加载地图；有精度时绘制范围圈，基站粗定位自动拉远缩放。

## 地图显示标定

地图管理的地图详情提供控制点编辑、保存、停用。标定单独存储于 MapDisplayGeoreference，绑定地图 ID 和地图版本，
不改地图描述、导航原点、RTK 锁定状态或导航坐标模式。设备在现有心跳同步响应中获取当前地图的标定，默认约 10 秒更新。
没有独立显示标定时，rtk_fixed 地图可以复用已锁定的有效 WGS84 原点；local_only 地图不走此回退。

- `GET /api/maps/{id}/display-georeference/?map_version=...`
- `PUT /api/maps/{id}/display-georeference/`，请求包含 map_version、anchors。
- `DELETE /api/maps/{id}/display-georeference/?map_version=...` 停用。
- anchors 为至少 3 个分散且不共线的控制点，每个包含米制 x/y 与 WGS84 latitude/longitude，最多 100 个。
- 使用固定比例旋转和平移；拒绝退化点集、超过局部地图范围的点集及最大残差超过 5 米的拟合。
- 每次保存生成独立 calibration_version；当前平台地图默认版本为 legacy-mapdata-{id}。
- 当前室内地图尚无真实控制点，保持未标定，不能自动生成或假定实际位置。

## 告警位置与断网

Edge 将最新位置原子缓存于 SQLite 目录旁的 geo-location.json。NX 视觉检测在告警入队时读取此本地文件，
将位置与 JPEG 一起持久化；不在检测循环中请求云端。缺失或过期缓存写入空 navigation_context。
非默认安装路径可通过视觉进程 ROAMERX_GEO_LOCATION_PATH 指定，两者需使用同一路径。

云端优先接收现场位置，即使延迟数小时上报也不替换；明确传入空现场信息时也不回填上传时的位置。
旧设备未传现场信息时保留原有严格时间窗口关联。事件卫星图异步生成，失败不影响告警或照片保存。
历史告警的坐标、采样时间、地图版本、标定版本及图片不随机器人移动或后续标定改变。
告警标记是机器人位置，不代表被检测车辆的精确地理坐标。

## 发布与回退

1. 发布后端并应用 migration 0102_map_display_georeference，再更新设备与前端。
2. 不唤醒待机机器人、不启动巡检或视觉检测，只验证定位采集、连接和页面。
3. 后端环境变量 GEO_LOCATION_ENABLED=false 隐藏位置面板；可回退前后端版本，新增标定表可保留。
4. 未接入任何需密钥的外部定位服务；当前硬件原生能力未确证前，室内实时绝对坐标依赖有效 RTK 或真实地图控制点标定。

## 验证

覆盖串口占用保护、LTE/NR 多行与完整编号、来源隔离、失效降级、不同采样恢复、版本隔离、旋转平移拟合、
断网持久化重试、照片/位置一致、影像生成失败，以及桌面/手机地图显示和空状态。
