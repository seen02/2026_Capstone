export const DENSITY_RADIUS = 10;
const LOW_COLOR = [37, 122, 217];
const MID_COLOR = [255, 201, 55];
const HIGH_COLOR = [203, 44, 30];

export function makeDensityGrid(points, step = 3) {
  const x = Math.floor(Math.min(...points.map(point => point[0])) / step) * step - step;
  const z = Math.floor(Math.min(...points.map(point => point[1])) / step) * step - step;
  const cols = Math.ceil((Math.max(...points.map(point => point[0])) - x) / step) + 1;
  const rows = Math.ceil((Math.max(...points.map(point => point[1])) - z) / step) + 1;
  return {x, z, cols, rows, step};
}

export function visitorDensity({x, z, cols, rows, step}, visitors, counts = new Uint16Array(cols * rows)) {
  counts.fill(0);
  for (const person of visitors) {
    const left = Math.max(0, Math.ceil((person.x - DENSITY_RADIUS - x) / step - .5));
    const right = Math.min(cols - 1, Math.floor((person.x + DENSITY_RADIUS - x) / step - .5));
    const top = Math.max(0, Math.ceil((person.z - DENSITY_RADIUS - z) / step - .5));
    const bottom = Math.min(rows - 1, Math.floor((person.z + DENSITY_RADIUS - z) / step - .5));
    for (let row = top; row <= bottom; row++) {
      const dz = z + (row + .5) * step - person.z;
      for (let col = left; col <= right; col++) {
        const dx = x + (col + .5) * step - person.x;
        if (dx * dx + dz * dz <= DENSITY_RADIUS ** 2) counts[row * cols + col]++;
      }
    }
  }
  return counts;
}

export function densityScale(grid, samples) {
  let maximum = 0;
  for (const people of samples) {
    for (const count of visitorDensity(grid, people)) maximum = Math.max(maximum, count);
  }
  return Math.max(10, Math.ceil(maximum / 10) * 10);
}

export function colorDensity(counts, scale, pixels) {
  for (const [index, count] of counts.entries()) {
    const level = Math.min(1, count / scale);
    const mix = 2 * (level < .5 ? level : level - .5);
    const low = level < .5 ? LOW_COLOR : MID_COLOR;
    const high = level < .5 ? MID_COLOR : HIGH_COLOR;
    const offset = index * 4;
    for (let channel = 0; channel < 3; channel++) pixels[offset + channel] = low[channel] + (high[channel] - low[channel]) * mix;
    pixels[offset + 3] = count ? Math.min(220, 255 * Math.sqrt(level)) : 0;
  }
}
