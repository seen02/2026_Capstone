import assert from 'node:assert/strict';
import {test} from 'node:test';
import {colorDensity, densityScale, visitorDensity} from '../web/adoption-density.mjs';
import {renderAdoptionTrend} from '../web/adoption-trend.mjs';

test('밀집도는 반경 10m 안에 실제로 있는 방문객을 양쪽 같은 눈금으로 표시한다', () => {
  const grid = {x: 0, z: 0, cols: 8, rows: 2, step: 2};
  const few = [{x: 1, z: 1}];
  const crowd = [...few, {x: 10, z: 1}, {x: 12, z: 1}];
  const a = visitorDensity(grid, few), b = visitorDensity(grid, crowd);
  assert.equal(a[0], 1);
  assert.equal(b[0], 2);
  assert.equal(a[7], 0);
  const scale = densityScale(grid, [few, crowd]);
  const left = new Uint8ClampedArray(a.length * 4), right = new Uint8ClampedArray(b.length * 4);
  colorDensity(a, scale, left);
  colorDensity(b, scale, right);
  assert.ok(left[3] < right[3]);
  assert.equal(left[7 * 4 + 3], 0);
});

test('최근 5분 대기 추이는 두 조건에서 같은 눈금과 시간 범위를 사용한다', () => {
  const comparison = {trend: {window_seconds: 300, samples: [
    [200, {ride: [300, 90]}], [215, {ride: [160, 30]}], [490, {ride: [140, 95]}],
  ]}, baseline_queues: {ride: {people: 120, nearby: 20}}, reward_queues: {ride: {people: 60, nearby: 15}}};
  function render(percent) {
    const fields = new Map();
    const element = () => ({setAttribute(key, value) { this[key] = value; }});
    const chart = {...element(), querySelector(selector) {
      if (!fields.has(selector)) fields.set(selector, element());
      return fields.get(selector);
    }};
    renderAdoptionTrend(chart, {...comparison, percent}, 'ride', '혜성특급', 510);
    return {chart, fields};
  }
  const baseline = render(0), reward = render(100);
  for (const {fields} of [baseline, reward]) {
    assert.equal(fields.get('[data-trend-max]').textContent, '250명');
    assert.match(fields.get('polyline').points, /^38\.00,.* 226\.00,/);
    assert.equal(fields.get('circle').cx, '226.00');
  }
  assert.notEqual(baseline.fields.get('polyline').points, reward.fields.get('polyline').points);
  assert.match(reward.chart['aria-label'], /혜성특급.*현재 75명/);
});
