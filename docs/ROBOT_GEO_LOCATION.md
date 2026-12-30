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
| 原生位置查询 | `AT$MYGPSPOS=?` 返回 `$MYGPSPOS` 和 OK；`AT$MYGPSPOS?` 返回 OK，但没有坐标；无参数执行返回 ERROR |
| GNSS / 内置免费 LBS | 尚未取得可验证坐标，不能仅凭命令名或 OK 认定支持 GNSS，也不能仅凭执行 ERROR 认定硬件不支持 |
| 第三方基站解析 | OpenCellID 返回当前 NR 小区未收录；2026-12-29 使用独立 Google Key 认证查询成功，返回基站粗定位及约 104.5 米精度半径 |

CLAC 实测列出的命令是 `AT$MYGPSPOS`，不是 `AT+QGPS`。追加验证了测试、读取和无参数执行三种形式，结果见上表。
命令名和空 OK 不足以确认定位功能、坐标系或天线要求；没有据此填写任何经纬度。
原生采集仅在收到校验和有效、状态有效且时间新鲜的标准 NMEA RMC 时接收坐标，使用 pynmea2 解析，未知精度保持 null。
未验证的数值响应不会自动解释为 WGS84。当前型号/固件的非 NMEA 位置格式仍需厂商对应文档和实际输出确认，不能套用 RG255C 的 QGPS 指令。

资料核实入口：

- https://forumschinese.quectel.com/t/11419 （RG255AA-CN 型号与 AT 手册讨论）
- https://forums.quectel.com/t/42931 （RG255C GNSS 天线讨论，仅用于区分不同型号）

## 行为与接口

- 设备独立位置融合线程每秒更新，不依赖视觉检测或正常工作模式。原生位置查询与第三方 HTTP 查询分别运行在独立线程中，原生查询默认每秒一次；服务基站查询沿用正常 10 秒、待机 15 秒周期。
- 采集使用进程锁、串口独占和命令超时；端口被占用则跳过，不停止拨号进程，不改 APN、频段或拨号模式。
- 基站多行解析区分 LTE、NR SA、NR NSA。NSA 附加行没有全局小区编号时保持缺失，不拼造 NR 编号。
- 来源优先级：RTK fixed/float、已标定且正常定位的 SLAM、模组 GNSS、普通 GNSS、基站锚点加 BMI088 INS 推算、基站粗定位、最后可信位置。
- 恢复高优先级来源需要 3 个不同的有效采样；原来源失效立即降级。同一份数据反复计算不算新采样。
- RTK/SLAM/GNSS 有效期 3 秒，基站定位 30 秒；历史位置保留原采样时间，不作为实时位置。
- 当前原生查询结果显示“模组查询已响应，未返回坐标”；OpenCellID 认证查询结果为“定位服务未收录该基站”，Google 已认证返回基站粗定位。未启用解析器时显示“未启用”；其他来源坐标不能填入这两栏。
- `GET /api/robots/{id}/geo-location/` 返回 module、cells、cells_sampled_at、sources、selected 和 description；同样数据通过机器人 status.geo_location 提供给页面。
- 各位置使用 WGS84，包含 source、status、sampled_at、accuracy_m。精度未知用 null；拟合残差不是定位精度。
- 现有 Esri 卫星瓦片保持使用。无经纬度时不加载地图；有精度时绘制范围圈，基站粗定位自动拉远缩放。
- 地图显示坐标对应的国家、城市和区县说明，当前实测为“中国 · 北京市 · 海淀区”；全屏按钮复用现有 FullscreenButton，进入全屏后保留位置说明、缩放和回到定位位置控制。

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
4. 第三方解析必须明确选择 provider 并提供有效密钥；缺少密钥时不发起后台查询。当前原生能力和基站覆盖未确证前，室内实时绝对坐标仍依赖有效 RTK 或真实地图控制点标定。

## 第三方基站解析接入

最新用户要求已授权核实第三方服务，覆盖此前不接外部 LBS 的限制。默认软件配置仍禁用外部解析；OpenCellID 实测未收录当前 NR 小区后，本机运行配置已按用户要求选择 `google`。

| 服务 | 官方 NR 支持 | 本次实际结果 | 仍需条件 |
| --- | --- | --- | --- |
| OpenCellID | `radio=NR`，完整 cellid 和 TAC | 2026-12-29 使用用户提供的 Key，HTTP 200，返回 `{"error":"Cell not found","code":1}`，没有坐标 | 当前 NR 小区须被数据库收录；此次已不再是缺少 Key 的问题 |
| Google Geolocation | `radioType=nr`，`newRadioCellId` 为完整 36 位 NCI | 2026-12-29 使用用户提供的独立 Key，HTTP 200，WGS84 纬度 39.9616055、经度 116.3520713，accuracy 104.499 米 | 当前小区覆盖已验证；设备需配置可用的请求网络路径 |

OpenCellID 当前官方文档说明每用户每日有 1,000 次 API 请求额度，仍然必须使用有效 Key。
其 JSON 错误码 1/2/7 分别按“未收录（明确 Cell not found）”“Key 不识别”“每日额度耗尽”处理，不能把 HTTP 200 当作已取得位置。

官方接口资料：

- https://docs.opencellid.org/docs/api/cell-position
- https://docs.opencellid.org/docs/api/errors
- https://docs.opencellid.org/docs/getting-started/first-lookup
- https://developers.google.com/maps/documentation/geolocation/requests-geolocation

当前小区为 460/01、NR5G-SA、NCI `064C55103`、TAC `63011`。QENG 编号按十六进制转换；不能将 NR 编号截成 LTE Cell ID。
Google 请求使用 `newRadioCellId=1690652931`、`locationAreaCode=405521`，并固定 `considerIp=false`，禁止把出口 IP 所在地当作机器人位置。
OpenCellID 请求明确指定 `radio=NR`。只有 NR NSA 附加行而没有完整 NR 标识时不拼造编号；有有效 LTE 伴随小区时可以按 LTE 正确类型查询。

解析器采用固定 HTTPS 端点，不跟随重定向，默认超时 3 秒。最新策略为：同一服务小区每 86,400 秒刷新一次，移动本身不缩短间隔；服务小区改变后，在全局 600 秒最短间隔允许时尽快查询最新小区。正常网络和有效凭据下，从检测到变化至发起查询不超过十分钟，网络/鉴权失败不保证取得新坐标。
服务小区完整身份包含 provider、radio、MCC、MNC、TAC 和完整 Cell ID。连续切换或切回缓存中的旧小区不会重置最初的变化时间，也不会用旧缓存抵消本次刷新。缓存、待刷新标记和真实请求时间持久化至 Edge SQLite，重启不会重置日刷新或十分钟限速。
普通网络失败按至少十分钟退避；鉴权失败、额度耗尽和未收录按一天退避。IMU 失效、漂移或重启不会触发额外 Google 请求。仅用户显式点击重新获取锚点可越过日缓存，但仍遵守十分钟全局限速。
缓存命中必须匹配同一 provider 和完整小区身份，并仍使用设备最新的小区观测时间；过期小区不能通过缓存变成实时位置。
`lookup_at` 保留真实第三方请求时间，`refresh_policy` 为 `same_cell_daily`、`cell_changed` 或 `manual`；`next_lookup_at` 为下次允许查询时间，缓存命中不会改写实际请求时间。
返回精度直接来自服务结果，未知时保留 null。基站估计单独标为 cellular，不作为 GNSS 或导航位姿。
页面显示 provider 及其归属链接，并区分无密钥、鉴权失败、额度耗尽、未收录、网络失败和无效结果。

## 设备配置与诊断

`telemetry` 新增以下设置，API Key 本身不写入仓库配置或遥测：

```yaml
modem_at_device: /dev/ttyUSB2
modem_location_enabled: true
modem_location_poll_seconds: 1
cellular_location_provider: opencellid # disabled / opencellid / google
cellular_location_api_key_env: ROAMERX_CELLULAR_LOCATION_API_KEY
cellular_location_api_key_file: /home/dogrobot/runtime/nx-edge/conf/cellular-location.key
cellular_location_proxy_url: ""
cellular_location_timeout_seconds: 3
cellular_location_min_interval_seconds: 600
cellular_location_cache_seconds: 86400
cellular_inertial_enabled: true
location_description_enabled: false
```

密钥从指定环境变量或私密文件读取，环境变量优先；文件由 Edge 运行用户读取，应限制为 0600。
私密文件默认位于不提交 Git 的 runtime/conf。密钥文件每次解析前重读，可在运行中补齐；provider 或密钥变化时清除旧缓存，全局最短请求间隔仍然生效。
HTTP 异常可能包含带 key 的 URL，因此仅上报固定错误状态，不回传原始异常文本。
可选 `cellular_location_proxy_url` 仅用于基站及位置说明解析器的 HTTPS 请求，不修改进程环境或其他云端请求的代理设置；默认为空，沿用 requests 环境配置。

### Google Geolocation 切换

2026-12-29 按用户要求改用 Google 基站定位。Google 与 OpenCellID 使用各自的服务密钥，不能混用。
最初设备及云端未配置 Google Key，状态为 `credentials_required`。用户随后提供独立 Key，已写入 Git 忽略的私密文件，权限 0600；认证查询成功。
本机运行配置使用独立变量和文件，密钥由后台自动重读；通过现有本机代理访问 Google：

```yaml
cellular_location_provider: google
cellular_location_api_key_env: ROAMERX_GOOGLE_GEOLOCATION_API_KEY
cellular_location_api_key_file: /home/dogrobot/runtime/nx-edge/conf/google-geolocation.key
cellular_location_proxy_url: http://127.0.0.1:7890
cellular_location_timeout_seconds: 8
cellular_location_min_interval_seconds: 600
cellular_location_cache_seconds: 86400
cellular_inertial_enabled: true
location_description_enabled: true
```

Google Cloud 项目须启用 Geolocation API 并关联结算账号；Key 的限制须允许设备服务端调用该 API。
官方申请说明：https://developers.google.com/maps/documentation/geolocation/get-api-key
当前 NR 小区请求保持 `radioType=nr`、完整 `newRadioCellId=1690652931`、`locationAreaCode=405521` 和 `considerIp=false`；实际查询前使用最新小区观测。
Google 已确认收录本次实际 NR 小区；其他小区仍需独立查询，不能从支持 NR 推断其覆盖情况。
首次后台尝试因 Edge 服务未继承终端代理而返回 `network_error`。有界诊断通过现有本机代理取得真实 HTTP 200 响应，因此增加定位请求专用代理配置，并将本机定位请求超时调至 8 秒。

### 国家和城市说明

现有独立 Google Key 已实测具有 Geocoding API 使用权限。位置说明在独立线程解析当前采用位置的 WGS84 坐标，固定使用中文结果，不阻塞原生采集、基站查询和每秒位置融合。
只提取真实 country、locality/行政城市、区县；直辖市没有 locality 时使用行政区域名称，不把海淀区当作北京市。界面不把最近门牌号当作基站粗定位的精确地址。
国家城市说明按约 0.001 度坐标网格缓存一小时，新网格查询至少间隔十分钟，最多缓存 128 个网格；无坐标或缺少密钥不发请求。仅 Google provider 可以使用该密钥调用 Geocoding，OpenCellID 密钥不会发往 Google。
`description` 包含 status、country、country_code、city、region、district、provider、coordinate_key 和 queried_at。只有位置坐标与说明网格匹配时才显示名称；缺失、鉴权失败和网络失败保留明确状态，不填入猜测地点。
说明使用与定位相同的私密密钥文件和独立代理，不将 Key 下发浏览器或写入遥测。来源链接：https://developers.google.com/maps/documentation/geocoding

### BMI088 地理位置推算

2026-12-30 按用户要求指定 RK3588 SPI3 BMI088。订阅既有约 800 Hz `/imu/bmi088`，经 10 毫秒有界均值重采样、现成 `imu_filter_madgwick` 姿态滤波、静止零偏标定和 `robot_localization` 三维 EKF，生成 `/odom/bmi088_ins` 与 `/bmi088_geolocation/status`。由独立服务 `roamerx-bmi088-geolocation.service` 管理，保留原机身惯导和导航链路，不改硬件采样率，不唤醒已停止的硬件，不发布 TF。

Edge 只接收 `source=bmi088_ins`、`sensor=BMI088`、`frame_id=bmi088_odom`，不回退使用另一颗机身 IMU。Google 请求时刻与健康 INS 缓冲采样配对（最多相差 0.5 秒），以锚点为原点投影相对位移。结果只供地理地图显示，绝不写入导航定位、控制或 RTK 原点。

BMI088 实际安装方位尚未标定，因此不能把机身 RTK/地图航向直接套到 BMI088。当前需静止至少一秒后手动输入传感器 X 轴正向的水平朝向（正北 0°、顺时针）；页面按 `heading_reference=sensor_x` 明示。将来有真实安装标定，才可配置独立输入节点的 `mounting_calibrated=true` 与 `mounting_yaw_deg`，结合可信 RTK 或同版显示地图自动对齐。手动重锚同样要求静止且 INS 健康，取得 Google 坐标但无法配对 INS 时会报告失败。

采样时效不超过 0.2 秒，状态时效不超过 1.5 秒，XY 方差不超过 0.64 平方米，航向方差不超过 15° 的平方。发布端身份、INS generation、坐标系、时钟和协方差均需有效；同代位姿突跳或时间倒退会锁定为历史位置，直到取得新配对锚点。Edge 重启可恢复同代锚点和朝向；INS 重启需重新配对、对齐，不会沿旧原点继续计算。

`source=cellular_imu`、`estimated=true` 明确标记推算。`anchor_accuracy_m` 保留 Google 原始精度，`relative_uncertainty_m` 单独显示相对误差，绝对 `accuracy_m` 保持 null，不能将约 104.5 米的基站精度宣传成厘米精度。INS 失效后保留最后推算位置和原采样时间，不回跳到旧基站中心。

`POST /api/robots/{id}/geo-location/` 通过现有命令通道发送 `{"action":"align_heading","heading_deg":90}` 或 `{"action":"reanchor"}`，需要平台登录。页面等待设备最终执行结果，不将排队成功当作完成。

### 地图引擎、三种模式和详细地址

`public/scene-map-config.json` 的 `amap` 需配置 `enabled=true`、浏览器 JS API `key` 和 `serviceHost="/api/amap-service"`。安全码仅存云端 `AMAP_SECURITY_JS_CODE` 或 `AMAP_SECURITY_JS_CODE_FILE` 指向的私密文件（默认 `/opt/roamerx/shared/amap-security.key`，0600）；不得写入公开 JSON。Google 和 OpenCellID Key 均不能替代高德 Key。

默认引擎为 Esri，模式默认卫星加路网。地图工具栏独立选择 Esri/高德引擎，以及标准道路、纯卫星、卫星加路网；选择写入浏览器偏好，切换引擎保留中心、缩放与跟随状态。实图核对发现旧 `World_Street_Map` 在当前北京位置的高层级返回占位图，旧参考图层也没有当地路网，不能只依据 HTTP 200 认定地图可用。道路模式改用有真实道路、建筑和中文路名的 `Canvas/World_Light_Gray_Base`；纯卫星使用 `World_Imagery`；混合模式将灰色底图的实际线条/文字以反色、对比和 screen 混合叠加到影像。道路原生最高 16 级，继续放大时放大已有瓦片，避免请求空层级。Esri 保留 WGS84；高德显示使用统一 WGS84→GCJ-02 转换，原始定位和导航坐标保持 WGS84。

工具栏问号入口进入 `/dashboard/map-services/amap`，提供官方注册、应用/Key 创建、Web端（JS API）平台选择、域名限制和安全码部署说明，以及已配置/未配置状态。状态接口 `GET /api/map-services/amap/` 需登录，仅返回安全码是否存在，不返回密钥本身。

Esri 下也使用既有 Google Geocoding 返回的完整参考地址、道路、门牌和真实返回的单位；单位按定位点周边 500 米筛选、去重，不补造缺失单位。高德逆地理编码与周边检索提供街道、附近 500 米内最多五个单位；点击地图单位可查看名称、类别、地址和距离。地址均明确标为附近参考地址，保留定位精度，不能把约百米的基站位置描述成已确认的门牌。结果按约 100 米网格缓存一小时，新网格查询最少间隔十分钟。

Google 成功地址单独持久化至 `geo_location.description.v1`，不包含密钥。重启优先复用一小时内的成功结果；相同网格刷新遇到网络错误时保留已取得地址，标记 `stale=true` 和 `refresh_error=network_error`，不伪造新的查询时间。实测参考地址为“中国北京市海淀区西土城路31-13号 邮政编码:100088”，另返回约 169 米的“明光桥北”参考地点；定位自身精度仍约 104.5 米。

缺少高德配置或 SDK 加载失败时，明确显示 Esri 卫星影像和高德不可用原因，不能将 Esri 标注为高德。缩放、拖动、回到当前位置以及原生或 CSS 全屏可用；CSS 全屏支持 Escape。真实高德显示、单位检索和安全代理需配置凭据后联调，当前仅通过模拟 SDK 验证交互。

Esri 影像通过 `/map-tiles/esri/{z}/{y}/{x}`，道路/交通/地名分别通过 `/map-tiles/esri/streets/{z}/{y}/{x}`、`transportation`、`places` 转发至固定 Esri 上游，保留来源标记与上游缓存信息，不接受自定义远程 URL。这样客户端网络拒绝 Esri 域名时仍可使用影像。部署须同时包含四类 Nginx 瓦片规则与公开地图配置。开发服务器使用 `VITE_MAP_TILE_PROXY_TARGET`（默认现网云端）转发瓦片。高德安全代理须转发完整 Host（`$http_host`，含端口），否则 8088 同源请求会被拒绝。

可独立进行有界诊断，不需要启动运动或视觉：

```bash
PYTHONPATH=/home/dogrobot/edge-agent python3 -m roamerx_edge.modem_probe /dev/ttyUSB2 --location-capabilities
PYTHONPATH=/home/dogrobot/edge-agent python3 -m roamerx_edge.modem_location --provider opencellid
```

第二条命令会读取原生查询和服务小区，并在配置了密钥时执行真实的第三方查询。没有密钥时返回 `credentials_required`，不能将其解读为服务已返回定位。
采集保留给拨号进程的 AT Interface；占用检查、进程锁、串口独占、超时和查询后恢复串口参数共同约束访问。
一条查询没有收到结束标记时，停止本批后续指令，避免把延迟应答错配给下一条命令。

## 验证

覆盖串口占用保护、LTE/NR 多行与完整编号、来源隔离、失效降级、不同采样恢复、版本隔离、旋转平移拟合、
断网持久化重试、照片/位置一致、影像生成失败，以及桌面/手机地图显示和空状态。

追加接入验证：70 项设备端相关测试、10 项后端位置测试、216 项前端单元测试和桌面/手机浏览器定位测试通过。
Key 启用后的缓存退避修改通过 54 项设备端定位相关测试，包含未收录/额度/鉴权错误的重试、密钥文件替换后清除旧错误缓存及保持请求限速。
原生位置解析使用带校验和和实际测量时间的 NMEA 测试数据；第三方成功、缓存、限速和错误路径使用模拟响应验证，未把测试坐标写入实机。
设备已加载新采集线程，Edge 与 quectel-CM 都保持 active，拨号进程 PID 未变化。
2026-12-29 00:11（北京时间）追加认证实测：用户 Key 已写入 Git 忽略的私密文件，权限 0600，未写入遥测或仓库配置。
使用 5.5 秒前观测到的实际 NR 小区 460/01、NCI 1690652931、TAC 405521 请求 OpenCellID，HTTP 200，响应为 `{"error":"Cell not found","code":1}`。
云端实机遥测同步确认 `module_query.responding=true`、`module_gnss.status=no_coordinates` 和 `cellular.status=cell_not_found`，`selected.status=unavailable`。
该次 OpenCellID 验证未取得坐标；后续 Google 认证查询已取得上述真实基站经纬度。模组原生 GNSS 仍未取得坐标，基站粗定位不作为导航输入。

2026-12-29 23:48（北京时间）Google 后台查询及云端上报验证通过：`sources.cellular.status=valid`、`selected.status=valid`、`selected.source=cellular`、`provider=google`。
设备与云端均为 WGS84 纬度 39.9616055、经度 116.3520713、精度半径 104.499 米；后续缓存命中仍保留最新实际小区观测时间。
定位代理、来源融合、串口保护及媒体直连相关 58 项测试通过。Edge 已重启加载定位专用代理，quectel-CM 和 mihomo 保持原 PID 1077 / 1063，均为 active。
Google Key 仅位于权限 0600、Git 忽略的设备私密文件，未写入仓库配置或遥测。

定位页面于 2026-12-28 23:53:38 发布到实际云端，保留其他页面源码和旧静态资源。
入口为 `assets/index-9d3192c0.js`，机器人页为 `assets/RobotsPage-0ae40f5b.js`；两项桌面/手机定位测试也对该线上版本通过。
云端原入口与两个修改源文件的备份位于 `/opt/roamerx/shared/backups/modem-location-20261228-235338/`。

2026-12-30 国家城市说明、地图全屏和自适应刷新追加验证：73 项设备端相关测试、11 项后端位置测试、217 项前端单元测试通过，桌面 1440px / 手机 390px 验证了说明、全屏进入/退出、地图瓦片、标记与空位置状态。
设备与云端实机遥测均确认 `description.country=中国`、`description.city=北京市`、`description.district=海淀区`，静止时 `refresh_policy=stationary`、`refresh_interval_seconds=3600`，实际 `lookup_at` 在缓存期间保持不变。
使用现网源码的隔离构建，仅替换 RobotGeoLocation.vue 和 geoLocation.js，保留其他现网源文件和旧哈希静态资源。本次备份：`/opt/roamerx/shared/backups/geo-map-20261230-0920/`。
新入口为 `assets/index-b2695bf4.js`，机器人页为 `assets/RobotsPage-2b00b886.js`；现网桌面、手机浏览器测试均通过。

2026-12-30 日刷新与 INS 推算策略发布：264 项设备端相关测试、17 项后端接口测试、220 项前端单元测试通过；高德模拟 SDK 和 Esri 回退的四项桌面/手机交互测试对线上构建通过。已验证三种模式、坐标转换、街道/单位说明、缩放/拖动/回中、原生与 CSS 全屏、命令等待/失败和地图销毁。高德真实凭据尚未提供，未声称通过真实高德联调。

实机与云端 API 均报告 `refresh_policy=same_cell_daily`、`refresh_interval_seconds=86400`，旧 `lookup_at=1798597115.9481056` 在升级与两次 Edge 重启后保持不变，未因升级额外调用 Google。机身 INS 当前未稳定就绪，或缺少配对锚点时，明确报告 `imu_unavailable`/`anchor_unpaired`；未唤醒传感器、发送运动或主动重锚，移动中的实际推算误差尚未实测。拨号与定位代理仍保持 PID 1077 / 1063。

云端按最新源码快照构建，仅发布相关文件；RobotsPage 仅增加 robot-id，保留其他页面变更、运行配置和旧哈希资源。入口为 `assets/index-63fbe2d5.js`，机器人页为 `assets/RobotsPage-735930c5.js`。备份与发布材料位于 `/opt/roamerx/shared/backups/geo-policy-20261230-1048/`，包含原源码/入口归档 `before.tgz` 和两份原 Nginx 配置。Nginx 已通过配置校验并重载；同源高德代理正确返回未配置，固定 Esri 瓦片代理实测返回真实 JPEG。

## 2026-12-30 现网补齐与实机验收

本节更新上文“高德未配置”“仅模拟 SDK”和“IMU 未就绪”的历史状态。

### 已发布与验证

- 高德配置页已提供启用开关、JS Key、安全密钥和保存操作。沿用平台现有登录权限，未改变账号角色。真实配置保存在云端 `/opt/roamerx/shared/amap-configuration.json`，权限 0600；安全密钥不回传浏览器。使用现有 operator 身份通过真实 PUT 接口保存、公开配置读取和安全密钥保留验证已通过。
- HTTP/HTTPS Nginx 的 `/scene-map-config.json` 已转发动态配置接口，避免静态文件遮蔽平台配置。容器模板已有对应规则。后续更新 legacy Nginx 时需保留该精确路径规则。
- 修复高德 JSONP 被代理标为 JSON 的问题：仅当合法 callback 与响应包装匹配时返回 JavaScript MIME，保留 `nosniff`。真实逆地理编码和周边搜索已成功返回；缺少 WebGL 时明确回退 Esri，地址查询仍可独立使用。
- 高德 SDK 在当前自动化浏览器中报告不支持其 WebGL 渲染，采用 Esri 回退；地图模式与工具的高德分支通过模拟 SDK 验证，真实高德底图尚需在 SDK 支持的浏览器中验收。不能把回退地图的截图当作高德底图验收。高德地图须收到实际加载完成事件后才显示就绪，加载超时会明确回退。
- 高德真实参考地址为“北京市海淀区北太平庄街道北京邮电大学北京邮电大学(海淀校区)”，街道为西土城路 10 号。周边搜索返回海淀校区档案馆约 16 米、图书馆约 43 米、学生发展中心约 63 米、科研楼约 66 米、网络技术研究院约 98 米。以上距离均相对基站估计点，定位半径仍约 104.499 米，不能据此确认所在建筑。
- 告警后端已发布完整地址字段保存逻辑。现网使用最新真实遥测位置执行入库、序列化、重复上报不改写地址的事务验证；事务回滚后无测试告警残留，告警计数不变。设备位置缓存包含详细地址、附近地点及精度说明；视觉进程读取该缓存，保持事件发生时的快照。
- BMI088 原始流与独立滤波链路已打通。实机发现长时间纯积分导致协方差和位移发散；增加一秒安静窗口的零速度约束，检测到加速度、角速度或采样中断即停止约束。使用既有 robot_localization 融合零速度，不重置地图或导航原点，不放宽有效性门限。原机身 IMU 导航链路保持原逻辑。
- 修复后的 BMI088 在静止实机上恢复健康采样，输入约 83 Hz、输出约 50 Hz；通过云平台 API、MQTT、Edge 完成一次真实 reanchor，命令 `0aff9969-1b0f-4d61-8430-2a25997957b5` 最终为 succeeded。Google 新锚点已与同代 INS 配对，当前状态为 heading_unaligned，等待真实传感器朝向。纯惯导误差仍随时间增长，超过质量门限将停止实时推算。
- 地图显示 IMU 失效的具体原因及位移标准差；滤波服务启动前等待有效系统时间，避免开机 1970 年时钟及后续跳变污染启动过程。
- 日刷新、全局十分钟限速、小区切换、反复切换、断网退避、缓存持久化和重启保持实际请求时间已有自动化验证；此次人工重锚是显式操作，不属于 IMU 失效触发的自动刷新。

### 需要现场或厂商信息的验收

1. BMI088 传感器 X 轴的真实水平朝向尚未提供，不能填入假定角度。安装角和当前朝向确认后，经页面对齐，再在已确认净空的路线验证实际移动距离、转弯和误差。该项未执行机器人运动。
2. RG255AA-CN / RG255AACNAAR02A01M16 的 `$MYGPSPOS` 测试和读取仍只有 OK、无坐标。最新 CLAC 中未找到该固件的其他卫星定位命令；`C5GNSSAI` 属于 5G 网络切片命令，不是 GNSS。仍需厂商提供该型号的定位能力、对应 AT 手册、天线连接要求及一次有效原生坐标输出。未修改拨号参数、固件或模组供电。
3. 当前只取得一个服务 NR 小区及 RSRP，没有已标定的传播模型、测距时延或阵列角度观测。不能从该信号强度唯一解出距离和方向，也不能把更多附近建筑名称当作定位精度提升。更高绝对精度需要有效 RTK/GNSS 或有真实控制点的地图标定。
4. 真机换站和连续一天运行尚未发生，不能用模拟时间测试冒充现场观察。已有策略与持久化可继续正常运行，实际变站和次日刷新可由 lookup_at、cell_identity、refresh_policy 核对。

本次云端发布备份位于 `/opt/roamerx/shared/backups/location-completion-20261230/`；桌面/手机截图、验证脚本和构建快照位于本机 `runtime/platform/artifacts/location-completion-20261230/`，不包含安全密钥。

最终构建重新取入现网 15:03 的机器人页充电状态更新，保留其源码哈希 `370261a2112d8752634884a656f89793058a58c78700db39475aa22f45e2df08`，入口为 `assets/index-1c59d0c2.js`。最终桌面 1440px / 手机 390px 实测均无页面脚本异常和横向溢出，配置页安全密钥输入框为空且启用状态正确。Esri 三种模式、缩放/回中、全屏及引擎切换完成实图检查；截图像素统计确认非空。真实高德地址查询已通过，高德原生底图的浏览器条件限制仍按上文保留，不以模拟 SDK 或 Esri 回退替代其验收。

## 2026-12-30 高德卫星加路网标注修复

本节替代上文“真实高德底图尚未验收”的状态。实际高德 JS API 2.0 已在 NVIDIA Tegra Orin WebGL 渲染器上完成桌面 1440px、手机 390px 联调。真实混合地图能看到西土城路、学院南路、周边道路、大学、图书馆、教学楼及其他 POI，周边检索的单位标注可以点击查看类别、地址和距离。

### 缺失原因与修复

- 桌面 Linux 被 SDK 判定为 `plat=other` 而禁用 WebGL。桌面 Linux 启用 SDK 自带的 `forceWebGL` 选项，仍由 SDK 验证真实 GPU 能力；没有伪造显卡或浏览器返回值。不支持的设备继续明确回退 Esri。
- 旧安全代理仅覆盖 v3/v4 接口，没有覆盖新版 SDK 的权限初始化、样式、图标及只读瓦片请求。现代理增加相应固定上游与路径白名单。上游 gzip 样式原先丢失压缩标识，浏览器报 `Unimplemented type: 4`；现按压缩头解压后传递原始样式，压缩前后均保留 5 MB 限制。
- SDK 默认卫星域名在当前客户端网络返回连接关闭；同时 `setTileUrl` 会将 HTTP 平台瓦片地址改为 HTTPS，导致 8088 端口出现 SSL 协议错误。现使用原生 `Satellite`、`RoadNet` 的 `getTileUrl` 回调，通过平台代理固定影像与路网上游，保留平台协议和端口。后端限制瓦片坐标及厂商样式，不接受任意远程地址。
- 原周边单位只设置 `Marker.title`，鼠标悬停才有名称。现使用原生 `LabelsLayer`、`LabelMarker` 显示单位名称并启用碰撞避让，保留点击详情；单位名称作为文字交给 SDK 渲染。
- 实测 SDK `setLayers` 在遍历过程中修改图层列表，切换后会遗留路网。现对底图及自动标注层的快照逐层移除，再添加目标图层；定位精度圈、路线及单位层保留。纯卫星隐藏单位文字层；标准模式使用 SDK 的 `createDefaultLayer()`，混合模式明确影像在下、路网与标注在上。

### 验证与部署

后端相关 17 项测试、前端地图 4 项单元测试、3 项模拟 SDK 交互测试通过。真实 SDK 联调额外核对各模式实际图层类型、单位层显隐、重复切换、真实单位详情、全屏、缩放/回中、Esri 切换、配置密钥不回传，以及页面脚本错误和横向溢出。不能仅凭 `complete` 事件、HTTP 200 或 Esri 回退认定高德底图通过。

最终桌面和手机均无脚本错误、无高德回退提示、无横向溢出。五次模式切换的地图区域像素检查均非空；排除工具栏后，混合与纯卫星的 RGB 平均像素差约 31 至 39，重复切换结果一致。纯卫星的实际图层列表不再含 RoadNet、Nebula 或自动文字层，混合模式则恢复原生路网和文字层，单位层保留五个真实检索结果并按模式显隐。

新构建基于最新现网源码快照，仅覆盖地图组件与 SDK 加载服务，保留上述机器人页面源码哈希。入口为 `assets/index-16b66889.js`；云端备份为 `/opt/roamerx/shared/backups/amap-labels-20261230/`；截图、实际图层记录及验证脚本为 `runtime/platform/artifacts/location-acceptance-20261230/`。

### 其余实机任务进展

- 日刷新、全局十分钟间隔和换站刷新已增加有界真实请求审计；`roamerx-geo-acceptance.service` 持续读取实际遥测与只读 SQLite 审计，网络访问被禁用，不额外消耗定位 API。观察启动时间及 25 小时截止时间跨服务重启保留；数据中断后重新累计连续采样。观察工具 7 项测试通过。运行中的观察尚未完成一天，也尚未观察到真实换站，不能提前标为通过。
- 已从移远官方 RG255AA 系列产品页取得 V1.2 规格书，保存为本次验证目录的 `rg255aa-spec.pdf`。该公开资料未列出 GNSS，不能据此断言当前固件不支持；详细 AT 手册及真实定位输出仍需对应型号的厂商资料，未执行复位或固件升级。
- 充电日志补充看到当日 15:01:56 至 15:37:08、15:48:05 至 15:54:12 两次充电结束后正常恢复基础平台。该证据说明当前流程成功，不能反推历史 AT 超时的确切硬件原因。

## 2026-12-30 中文路名随缩放消失的修复

复测在 18、20 级看到道路线条仍显示、中文路名消失，且没有请求或页面报错。原代理的 `raster/roadnet` 固定携带 `ltype=11`，返回无文字的线划瓦片；中文依赖 SDK 单独添加的矢量标注层。因此底图加载完成、POI 名称显示或图层存在，均不能证明中文路名在缩放后保留。

新增固定上游的 `raster/roadnet-labels`，使用高德 `style=8&lang=zh_cn` 完整透明路网瓦片，移除客户端传入的 `ltype`；实际返回图像包含“西土城路”等中文名称，并保留透明背景。新地址避开旧瓦片缓存，旧地址保留兼容。混合模式用原生 `TileLayer` 叠加完整路网，避免再次触发 SDK 独立文字层；原生 `LabelsLayer` 仍负责可点击的附近单位。路网原始瓦片最高 18 级，19、20 级放大已有 18 级图像，不请求上游空白的 19、20 级瓦片，不添加或推测厂商未提供的路名。

本轮后端 13 项测试及 3 项地图交互测试通过；真实桌面 1440px、手机 390px 核对 14 至 20 级、恢复 16 级、平移以及反复切换模式。18 级实图恢复“西土城路”“西土城路辅路”，19 级仍有可见中文；请求记录确认路网瓦片最高为 18 级。原生三模式、单位详情、全屏、引擎切换及像素检查也完成验证。路名仍受厂商原始数据、标注位置及当前可见范围限制；高层级放大不会产生新的道路数据。

现场同时发布了机器人充电页面更新。本次重新取得最新源码快照并保留 `RobotsPage.vue` 哈希 `9942d88f5e3d131f02f2e35af4d7d9b5c9605239c9ca7f3d89ef6c353aa8a0c8`，最终入口 `assets/index-7f00db71.js` 同时包含本轮地图修复。云端备份 `/opt/roamerx/shared/backups/amap-road-labels-20261230/`；缩放前后截图及实际请求报告 `runtime/platform/artifacts/location-acceptance-20261230/road-labels/`。验收报告记录了浏览器实际入口，避免只检查源码而遗漏旧构建覆盖。

## 一行工具栏与单位联动

2026-12-30 将地图引擎选择、三种模式和配置入口合并为一行。引擎选择宽度 88px，三种模式使用有名称、提示和按下状态的图标按钮；工具栏高度 38px，不再覆盖整幅地图上方。针对全局触摸控件样式明确约束尺寸，桌面和手机均保持一行。

附近单位提供下拉选择和可选列表行，与地图标记共用选中项。列表选择会居中对应位置、突出名称并打开高德详情；实际点击高德标记会同步选择器和列表。Esri 也显示真实单位标记并支持双向选择，切换地图引擎保留有效地址和选择；高德单位的 GCJ02 坐标先转回 WGS84 供 Esri 显示。没有坐标的单位保留地址文字，但不伪造地图位置。回到定位位置会清除单位选择。

告警默认高德卫星加路网，见 `docs/ALERT_EVENT_LOCATION.md`。本轮前端基于最新现网源码快照构建，保留机器人页面源码哈希 `c5681bfe1ce8c2e07021240b6e73d8bc6441c1389f3716f38bf1a5f03bc34794`；入口为 `assets/index-764195b1.js`，备份为 `/opt/roamerx/shared/backups/event-amap-20261230/`。地图交互 3 项、事件桌面/手机 2 项、前端单元测试 232 项通过；Agent 标准测试入口通过 1134 项、跳过 1 项。修复了新增定位测试在 `--import-mode=importlib` 下的共享夹具导入。

最终真实浏览器验证在 1440px、390px 均通过：工具栏实测 222x38px，单位下拉选择、地图标记实际点击、Esri 联动、真实告警高德图片及全屏关闭均正常，无脚本异常和横向溢出。截图与报告为本机 `runtime/platform/artifacts/location-acceptance-20261230/final-features/`，不纳入 Git。后端相关 43 项测试通过，随后补充的惯导锚点精度截图回归使高德事件模块 6 项测试通过；BMI088 模块 10 项通过、2 项可选环境检查跳过。
