export function renderAdoptionTrend(chart, comparison, facility, name, time) {
  const {trend, baseline_queues: baseline, reward_queues: reward, percent} = comparison;
  const end = Number(time.toFixed(3));
  const start = end - trend.window_seconds;
  const samples = trend.samples.filter(([at]) => at < end).map(([at, counts]) => [at, counts[facility]]);
  samples.push([end, [baseline, reward].map(queues => queues[facility].people + queues[facility].nearby)]);
  const first = samples.findIndex(([at]) => at >= start);
  const points = samples.slice(first);
  if (first > 0 && points[0][0] > start) {
    const [before, counts] = samples[first - 1];
    const [after, next] = points[0];
    const part = (start - before) / (after - before);
    points.unshift([start, counts.map((count, index) => count + (next[index] - count) * part)]);
  }
  const maximum = Math.max(50, Math.ceil(Math.max(...points.flatMap(([, counts]) => counts)) / 50) * 50);
  const values = points.map(([, counts]) => counts[percent / 100]);
  const coordinates = points.map(([at], index) => [
    38 + (at - start) / trend.window_seconds * 188,
    79 - values[index] / maximum * 64,
  ].map(value => value.toFixed(2)));
  chart.querySelector('polyline').setAttribute('points', coordinates.map(point => point.join(',')).join(' '));
  const [x, y] = coordinates.at(-1);
  const dot = chart.querySelector('circle');
  dot.setAttribute('cx', x);
  dot.setAttribute('cy', y);
  chart.querySelector('[data-trend-max]').textContent = `${maximum}명`;
  chart.setAttribute('aria-label', `${name} 최근 5분 대기 인원. 현재 ${values.at(-1)}명. 두 화면 공통 눈금 0~${maximum}명.`);
}
