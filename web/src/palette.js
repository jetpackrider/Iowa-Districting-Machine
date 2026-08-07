// Mirrors PALETTE in files/iowa_redistrict.py so swatches here are the same
// colors as the rendered map. District numbers shown in the UI are 1-based,
// matching the badges drawn on the PNG.
export const PALETTE = [
  "#4E79A7", "#F28E2B", "#59A14F", "#E15759", "#B07AA1", "#76B7B2",
  "#EDC948", "#FF9DA7", "#9C755F", "#86BCB6", "#D37295", "#A0CBE8",
  "#8CD17D", "#F1CE63", "#BAB0AC",
];

// draw() fills counties at alpha 0.88 over a white figure, so the color you
// actually see on the map is the blend, not the raw hex.
const MAP_ALPHA = 0.88;

export function districtColor(district1Based) {
  const hex = PALETTE[(district1Based - 1) % PALETTE.length];
  const n = parseInt(hex.slice(1), 16);
  const blend = (c) => Math.round(c * MAP_ALPHA + 255 * (1 - MAP_ALPHA));
  const r = blend((n >> 16) & 255);
  const g = blend((n >> 8) & 255);
  const b = blend(n & 255);
  return `rgb(${r}, ${g}, ${b})`;
}
