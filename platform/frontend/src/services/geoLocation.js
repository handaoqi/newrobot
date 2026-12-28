export const locationSources = {
  rtk: 'RTK', slam: '已标定 SLAM', module_gnss: '5G 模组 GNSS',
  standalone_gnss: '普通 GNSS', cellular: '基站定位',
}

export const locationStates = {
  valid: '实时', historical: '历史位置', stale: '数据过期', unavailable: '暂无位置',
  not_verified: '能力待验证', unsupported: '不支持', no_fix: '尚未定位',
  no_free_resolver: '暂无免费基站经纬度解析', unreferenced: '地图未标定',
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
