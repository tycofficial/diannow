// Symbols share a 24-unit grid, 1.7-unit strokes and square optical alignment.
const paths = {
  peers: 'M3 5h11q2 0 2 2v2M10 17H3V5M5 20h5M7.5 17v3 M14 10h6q1 0 1 1v9q0 1-1 1h-6q-1 0-1-1v-9q0-1 1-1 M16.6 18.5h.8',
  phone: 'M7 3h10q1 0 1 1v16q0 1-1 1H7q-1 0-1-1V4q0-1 1-1 M11 18h2 M10 3h4',
  tablet: 'M4 4h16q1 0 1 1v14q0 1-1 1H4q-1 0-1-1V5q0-1 1-1 M17 11v2',
  desktop: 'M5 4h14q2 0 2 2v10H3V6q0-2 2-2z M8 20h8M12 16v4',
  windows: 'M3 8h13v12H3z M8 8V4h13v12h-5M3 12h13',
  apps: 'M4 4h6v6H4z M14 4h6v6h-6z M4 14h6v6H4z M14 14h6v6h-6z',
  quality: 'M3 8V5q0-2 2-2h3M16 3h3q2 0 2 2v3 M21 16v3q0 2-2 2h-3M8 21H5q-2 0-2-2v-3 M7 8v8M11 8v8M7 12h4 M15 8h1q3 0 3 4t-3 4h-1z',
  file: 'M3 7V6q0-2 2-2h5l2 2h7q2 0 2 2v10q0 2-2 2H5q-2 0-2-2z M3 10h18',
  camera: 'M3 9q0-2 2-2h2l2-3h6l2 3h2q2 0 2 2v9q0 2-2 2H5q-2 0-2-2z M16 13a4 4 0 1 1-8 0 4 4 0 1 1 8 0',
  settings: 'M4 6h6M15 6h5M4 12h10M19 12h1M4 18h2M11 18h9 M15 6a2.4 2.4 0 1 1-4.8 0 2.4 2.4 0 1 1 4.8 0 M19 12a2.4 2.4 0 1 1-4.8 0 2.4 2.4 0 1 1 4.8 0 M11 18a2.4 2.4 0 1 1-4.8 0 2.4 2.4 0 1 1 4.8 0',
  exit: 'M5 5l14 14M5 19 19 5',
  focus: 'M4 9V4h5 M15 4h5v5M20 15v5h-5M9 20H4v-5 M9 12h6',
  immersive: 'M3 9V4h5m8 0h5v5M3 15v5h5m8 0h5v-5M7 8.5h10v7H7z',
  expand: 'M5 3h5M3 3v7M3 3l7 7 M19 21h-5M21 21v-7M21 21l-7-7',
  collapse: 'M10 3v7H3M10 10 3 3M14 21v-7h7M14 14l7 7',
  pointer: 'M4 3l16 10-7 1-3 7z',
  trackpad: 'M5 4h14q2 0 2 2v12q0 2-2 2H5q-2 0-2-2V6q0-2 2-2zM3 15h18M12 15v5',
  right: 'M5 9a7 7 0 0 1 14 0v6a7 7 0 0 1-14 0z M5 10h14M12 2v8M15.5 6v1.5',
  text: 'M4 8V5h16v3M12 5v14M9 19h6M17 15h4M17 19h4',
  keyboard: 'M3 5h18q1 0 1 1v12q0 1-1 1H3q-1 0-1-1V6q0-1 1-1z M6 9h.1M10 9h.1M14 9h.1M18 9h.1 M6 12h.1M10 12h.1M14 12h.1M18 12h.1M9 15h6',
  mic: 'M9 6a3 3 0 1 1 6 0v6a3 3 0 1 1-6 0zM5 11v1a7 7 0 0 0 14 0v-1M12 19v3',
  micOff: 'M3 3l18 18M9 5a3 3 0 0 1 6 1v5 M9 10v2a3 3 0 0 0 4 3M5 11v1a7 7 0 0 0 12 5M19 11v1a7 7 0 0 1-.3 2M12 19v3',
  sound: 'M3 9h4l5-4v14l-5-4H3z M16 8q4 4 0 8M19 5q6 7 0 14',
  mute: 'M3 9h4l5-4v14l-5-4H3z M16 10l5 5M16 15l5-5',
  movie: 'M5 4h14q2 0 2 2v12q0 2-2 2H5q-2 0-2-2V6q0-2 2-2z M10 8.5l5.5 3.5-5.5 3.5z',
  more: 'M5 12h.1M12 12h.1M19 12h.1',
  power: 'M12 3v10M7 6a8.5 8.5 0 1 0 10 0',
  moon: 'M20 15A9 9 0 0 1 9 4a8.8 8.8 0 1 0 11 11Z',
  refresh: 'M20 4v6h-6M20 10A8 8 0 1 0 19 16',
  check: 'M5 12l5 5L20 7',
  upload: 'M12 16V3M7 8l5-5 5 5M4 16v3q0 2 2 2h12q2 0 2-2v-3',
  download: 'M12 3v13M7 11l5 5 5-5M4 16v3q0 2 2 2h12q2 0 2-2v-3',
  forward: 'M9 5l7 7-7 7',
  back: 'M15 5l-7 7 7 7',
  minimize: 'M4 12h16',
  plus: 'M4 12h16M12 4v16',
  restore: 'M8 8h12v12H8zM4 16V4h12',
  search: 'M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0M15 15l6 6',
  lock: 'M5 10h14v10H5zM8 10V7a4 4 0 1 1 8 0v3M12 14v2',
  backspace: 'M9 5h12v14H9l-6-7zM11 9l6 6M11 15l6-6',
  send: 'M3 5l18 7-18 7 3-7zM6 12h14',
  drag: 'M9 6h.01M9 12h.01M9 18h.01M15 6h.01M15 12h.01M15 18h.01',
  signal: 'M4 20v-2M9 20v-6M14 20V9M19 20V4',
  note: 'M10 18V6l10-2v12M10 18a3.5 2.5 0 1 1-7 0 3.5 2.5 0 1 1 7 0M20 16a3.5 2.5 0 1 1-7 0 3.5 2.5 0 1 1 7 0'
}

export function glyph(name, size = 20) {
  const ns = 'http://www.w3.org/2000/svg'
  const svg = document.createElementNS(ns, 'svg')
  svg.setAttribute('viewBox', '0 0 24 24')
  svg.setAttribute('width', size)
  svg.setAttribute('height', size)
  svg.setAttribute('aria-hidden', 'true')
  svg.setAttribute('stroke', 'currentColor')
  svg.setAttribute('stroke-width', ['drag', 'more'].includes(name) ? '3.4' : '1.65')
  svg.setAttribute('fill', 'none')
  svg.setAttribute('stroke-linejoin', 'round')
  svg.setAttribute('stroke-linecap', 'round')
  const path = document.createElementNS(ns, 'path')
  path.setAttribute('d', paths[name] || paths.apps)
  svg.append(path)
  return svg
}

export function node(tag, cls, label) {
  const el = document.createElement(tag)
  if (cls) el.className = cls
  if (label != null) el.textContent = label
  return el
}

export function button(label, handler, symbol, cls = '') {
  const el = node('button', cls)
  el.type = 'button'
  el.setAttribute('aria-label', label)
  el.title = label
  if (symbol) el.append(glyph(symbol))
  if (!cls.includes('icon-only')) el.append(node('span', '', label))
  el.addEventListener('click', handler)
  return el
}
