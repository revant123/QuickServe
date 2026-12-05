// Colours for the animated components. They draw on <canvas> or parse colours
// in JavaScript, so they need real values, not CSS variables. These match
// :root in styles/theme.css. A different theme (for example a future campus
// mode) would supply its own palette here instead of editing every page.
export const PALETTE = {
  maroon: '#6e1423',
  gold: '#c9a03c',
  goldLight: '#e8c66a',
  ivory: '#fbf5e9',
  green: '#1e6b35',
  danger: '#a3271f',
} as const
