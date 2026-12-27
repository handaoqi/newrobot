const animalLabels = new Set(['animal', 'bird', 'cat', 'dog', 'horse', 'sheep', 'cow', 'elephant', 'bear', 'zebra', 'giraffe'])
const names = { bicycle: '自行车', bike: '自行车', motorcycle: '摩托车', car: '汽车', truck: '卡车', person: '人', animal: '动物' }
const colors = { bicycle: '#36c275', bike: '#36c275', motorcycle: '#e6b84a', car: '#41b4cf', truck: '#ed815e', person: '#e8e8ed', animal: '#c992d8' }
const aliases = { 自行车: 'bicycle', 摩托车: 'motorcycle', 汽车: 'car', 卡车: 'truck', 人: 'person', 动物: 'animal', pedestrian: 'person' }

export function detectionCategory(item) {
  const label = String(item?.label || '').toLowerCase()
  return animalLabels.has(label) ? 'animal' : (aliases[label] || label)
}

export function detectionLabel(item) {
  return names[detectionCategory(item)] || ''
}

export function detectionColor(item) {
  return colors[detectionCategory(item)] || '#b0b0b0'
}
