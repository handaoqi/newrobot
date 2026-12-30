export const mapModes = Object.freeze({ standard: '标准道路图', satellite: '纯卫星图', hybrid: '卫星加路网' })
export const mapEngines = Object.freeze({ esri: 'Esri', amap: '高德地图' })
const defaults = Object.freeze({
  imagery: '/map-tiles/esri/{z}/{y}/{x}',
  streets: '/map-tiles/esri/streets/{z}/{y}/{x}',
  transportation: '/map-tiles/esri/transportation/{z}/{y}/{x}',
})

export function esriLayers(mode, config = {}) {
  const names = mode === 'standard' ? ['streets'] : mode === 'satellite' ? ['imagery'] : ['imagery', 'transportation']
  return names.map(name => {
    const configured = config[name]
    const url = typeof configured === 'string' && ['{z}', '{x}', '{y}'].every(part => configured.includes(part))
      ? configured : defaults[name]
    return { name, url, overlay: name === 'transportation', maxNativeZoom: name === 'imagery' ? 20 : 16 }
  })
}

export function readMapPreference(name, choices, fallback) {
  try {
    const saved = localStorage.getItem(`roamerx.geo.${name}`)
    return Object.hasOwn(choices, saved) ? saved : fallback
  } catch { return fallback }
}

export function saveMapPreference(name, value) {
  try { localStorage.setItem(`roamerx.geo.${name}`, value) } catch { /* Storage may be disabled. */ }
}
