import coordtransform from 'coordtransform'
import { mapModes } from './mapDisplay.js'

export const amapModes = mapModes
let sdkPromise
let sdkIdentity
const places = new Map()
let nextPlaceRequest = 0

export function wgs84ToGcj02(longitude, latitude) {
  const lon = Number(longitude), lat = Number(latitude)
  if (![lon, lat].every(Number.isFinite) || Math.abs(lon) > 180 || Math.abs(lat) > 85.05112878) return null
  return coordtransform.wgs84togcj02(lon, lat)
}

export function gcj02ToWgs84(longitude, latitude) {
  const lon = Number(longitude), lat = Number(latitude)
  if (![lon, lat].every(Number.isFinite)) return null
  return coordtransform.gcj02towgs84(lon, lat)
}

export function amapConfigured(config) {
  return config?.enabled === true && typeof config.key === 'string' && Boolean(config.key.trim())
    && typeof config.serviceHost === 'string' && Boolean(config.serviceHost.trim())
}

export function loadAmap(config) {
  if (!amapConfigured(config)) return Promise.reject(new Error('高德地图 Key 或安全代理未配置'))
  const service = new URL(config.serviceHost, location.origin)
  if (service.origin !== location.origin) return Promise.reject(new Error('高德安全代理必须与平台同源'))
  const identity = `${config.key}:${config.version || '2.0'}:${service.href}`
  if (sdkPromise) {
    if (identity !== sdkIdentity) return Promise.reject(new Error('高德配置已变化，请刷新页面'))
    return sdkPromise
  }
  sdkIdentity = identity
  window._AMapSecurityConfig = { serviceHost: service.href.replace(/\/$/, '') }
  window._AMapServiceConfig = { customSet: {
    permissions: { host: `${service.href.replace(/\/$/, '')}/permissions` },
    tile: { host: `${service.href.replace(/\/$/, '')}/tiles` },
    style: { host: `${service.href.replace(/\/$/, '')}/style` },
    customStyle: { host: `${service.href.replace(/\/$/, '')}/custom-style` },
  } }
  // The SDK still validates GPU capabilities when enabling desktop Linux.
  if (/linux/i.test(navigator.platform) && !/android/i.test(navigator.userAgent)) window.forceWebGL = true
  sdkPromise = new Promise((resolve, reject) => {
    let script
    const timer = setTimeout(() => { script?.remove(); reject(new Error('高德地图加载超时')) }, 15000)
    const finish = () => {
      if (!window.AMap) { clearTimeout(timer); reject(new Error('高德地图未加载')); return }
      window.AMap.plugin(['AMap.Scale', 'AMap.Geocoder', 'AMap.PlaceSearch'], () => { clearTimeout(timer); resolve(window.AMap) })
    }
    if (window.AMap) { finish(); return }
    script = document.createElement('script')
    script.src = `${service.href.replace(/\/$/, '')}/sdk/maps?v=${encodeURIComponent(config.version || '2.0')}&key=${encodeURIComponent(config.key)}`
    script.async = true
    script.onload = finish
    script.onerror = () => { clearTimeout(timer); script.remove(); reject(new Error('高德地图加载失败')) }
    document.head.appendChild(script)
  }).catch(error => { sdkPromise = null; sdkIdentity = null; throw error })
  return sdkPromise
}

export function normalizeAmapPlace(result, poiList, point) {
  const address = result?.regeocode || {}
  const component = address.addressComponent || {}
  const street = component.streetNumber || {}
  const units = (poiList?.poiList?.pois || []).map(poi => ({
    id: String(poi.id || ''), name: String(poi.name || ''), type: String(poi.type || ''),
    address: typeof poi.address === 'string' ? poi.address : '',
    distance_m: poi.distance != null && poi.distance !== '' && Number.isFinite(Number(poi.distance)) && Number(poi.distance) >= 0 ? Math.round(Number(poi.distance)) : null,
    longitude: Number(poi.location?.lng), latitude: Number(poi.location?.lat),
  })).filter(poi => poi.name && Number.isFinite(poi.longitude) && Number.isFinite(poi.latitude))
    .sort((a, b) => (a.distance_m ?? Infinity) - (b.distance_m ?? Infinity)).slice(0, 5)
  return { status: address.formattedAddress || units.length ? 'valid' : 'unavailable', provider: 'amap',
    latitude: point.latitude, longitude: point.longitude, queried_at: Date.now() / 1000,
    formatted_address: address.formattedAddress || '', province: component.province || '',
    city: typeof component.city === 'string' && component.city ? component.city : component.province || '',
    district: component.district || '', township: component.township || '',
    country: component.country || '',
    road: component.street || street.street || '',
    street_number: typeof component.streetNumber === 'string' ? component.streetNumber : street.number || '', units }
}

export async function lookupAmapPlace(A, point, now = Date.now()) {
  if (!point) return { status: 'unavailable' }
  const key = `${Number(point.latitude).toFixed(3)},${Number(point.longitude).toFixed(3)}`
  const cached = places.get(key)
  if (cached && now < cached.expires) return cached.value
  if (now < nextPlaceRequest) return { status: 'pending', latitude: point.latitude, longitude: point.longitude }
  nextPlaceRequest = now + 600000
  const center = wgs84ToGcj02(point.longitude, point.latitude)
  if (!center) return { status: 'unavailable' }
  const geocoder = new A.Geocoder({ radius: 500, extensions: 'all' })
  const search = new A.PlaceSearch({ type: '120000|130000|140000|170000', pageSize: 5, pageIndex: 1, extensions: 'all' })
  const query = call => new Promise(resolve => {
    const timeout = setTimeout(() => resolve(null), 8000)
    call((status, value) => { clearTimeout(timeout); resolve(status === 'complete' ? value : null) })
  })
  const [address, units] = await Promise.all([
    query(callback => geocoder.getAddress(center, callback)),
    query(callback => search.searchNearBy('', center, 500, callback)),
  ])
  const value = normalizeAmapPlace(address, units, point)
  places.set(key, { expires: now + (value.status === 'valid' ? 3600000 : 600000), value })
  while (places.size > 128) places.delete(places.keys().next().value)
  return value
}
