export const locationSources = {
  rtk: 'RTK', slam: '已标定 SLAM', module_gnss: '5G 模组 GNSS',
  standalone_gnss: '普通 GNSS', cellular: '基站参考位置', cellular_imu: '基站锚点 + BMI088 推算',
}

export const locationStates = {
  valid: '实时', historical: '历史位置', stale: '数据过期', unavailable: '暂无位置',
  not_verified: '能力待验证', unsupported: '不支持', no_fix: '尚未定位',
  no_free_resolver: '暂无免费基站经纬度解析', unreferenced: '地图未标定',
  no_coordinates: '模组查询已响应，未返回坐标', disabled: '未启用',
  port_busy: '定位串口暂忙', query_unavailable: '定位查询暂不可用',
  query_timeout: '定位查询超时', query_rejected: '模组拒绝定位查询',
  credentials_required: '需要定位服务密钥', credential_unreadable: '定位服务密钥不可读',
  authentication_required: '定位服务鉴权失败', configuration_error: '定位服务配置错误',
  no_cell_data: '暂无服务基站数据', stale_cell_data: '服务基站数据过期',
  unsupported_cell_data: '缺少完整基站编号', rate_limited: '等待定位查询间隔',
  quota_exceeded: '定位服务额度已用尽', cell_not_found: '定位服务未收录该基站',
  lookup_failed: '基站定位查询失败', network_error: '定位服务连接失败', invalid_response: '定位服务返回数据无效',
  imu_unavailable: 'IMU 未就绪或精度越限', anchor_unpaired: '等待配对基站锚点', heading_unaligned: '等待初始朝向对齐',
  awaiting_samples: '等待 BMI088 数据', invalid_sample: 'IMU 数据无效', invalid_generation: 'IMU 运行标识无效',
  source_mismatch: 'IMU 发布源不匹配', calibrating: '正在静止标定', source_unavailable: 'IMU 数据源不可用',
  source_restarted: 'IMU 已重启，等待新锚点', clock_unavailable: 'IMU 时钟未同步',
  stale_odometry: 'IMU 位姿采样过期', stale_status: 'IMU 状态上报过期',
  position_uncertainty: 'IMU 位移误差越限', heading_uncertainty: 'IMU 航向误差越限',
  not_stationary: '需要连续静止至少 1 秒',
  mounting_uncalibrated: 'BMI088 安装朝向未标定，暂不能自动采用 RTK 机身航向',
}

export function geographicPosition(value, now = Date.now() / 1000) {
  if (!value || value.latitude == null || value.longitude == null || value.sampled_at == null) return null
  const latitude = Number(value.latitude)
  const longitude = Number(value.longitude)
  const sampled = Number(value.sampled_at)
  if (![latitude, longitude, sampled].every(Number.isFinite) || Math.abs(latitude) > 85.05112878
      || Math.abs(longitude) > 180 || value.coordinate_system !== 'WGS84' || sampled > now + 1) return null
  const age = Math.max(0, now - sampled)
  return { ...value, latitude, longitude, age_seconds: age,
    status: age > (value.source === 'cellular' ? 30 : 3) || value.status !== 'valid' ? 'historical' : 'valid' }
}

export function geographicDescription(value, point) {
  if (!point) return { text: '暂无位置说明', status: 'unavailable' }
  if (value?.status === 'disabled') return { ...value, text: '位置说明未启用' }
  const anchor = typeof value?.coordinate_key === 'string' ? value.coordinate_key.split(',').map(Number) : []
  const matches = anchor.length === 2 && anchor.every(Number.isFinite)
    && Math.abs(Number(point.latitude) - anchor[0]) <= 0.0005000001
    && Math.abs(Number(point.longitude) - anchor[1]) <= 0.0005000001
  if (!matches) return { text: '正在解析所在国家和城市', status: 'pending' }
  if (value.status === 'valid' && value.country && value.city) {
    return { ...value, text: [...new Set([value.country, value.city, value.district].filter(Boolean))].join(' · ') }
  }
  const states = {
    pending: '正在解析所在国家和城市', disabled: '位置说明未启用', not_found: '暂无国家和城市信息',
    authentication_required: '位置说明服务鉴权失败', credentials_required: '位置说明缺少密钥',
    quota_exceeded: '位置说明服务额度已用尽',
  }
  return { ...value, text: states[value.status] || '位置说明暂不可用' }
}
