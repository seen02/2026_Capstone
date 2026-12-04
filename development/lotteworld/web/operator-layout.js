import {label} from './reward-views.js';
import {createCrowdGainChart} from './operator-visuals.js';

const get = id => document.getElementById(id);
const board = get('layout-board');
const canvas = get('layout-edges');
const nodes = get('layout-nodes');
const preset = get('layout-preset');
const resultSelect = get('layout-result');
const referenceSelect = get('layout-reference');
const demandSelect = get('layout-demand');
const metricSelect = get('layout-metric');
const trend = createCrowdGainChart(get('layout-trend'));
const number = new Intl.NumberFormat('ko-KR', {maximumFractionDigits: 2});
const endpoint = '/api/operator/layout';
const metrics = [
  ['유효 점유 구역', 'effective_cells', '칸', true],
  ['최혼잡 구역 집중도', 'hotspot_percent', '%', false],
  ['방문당 평균 대기', 'mean_wait_minutes', '분', false],
  ['대기시간 95백분위', 'p95_wait_minutes', '분', false],
  ['시설 최대 부하', 'peak_percent', '%', false],
  ['혼잡 누적 시간', 'crowded_facility_minutes', '시설·분', false],
  ['코스 수락', 'participants', '명', null],
];
const unitByGain = {
  effective_cells_increase: '칸', hotspot_reduction_pp: '%p', wait_saved_per_guest_minutes: '분/명',
  peak_load_reduction_pp: '%p', crowded_minutes_reduction: '시설·분',
};

let spec;
let loading = false;
let running = false;
let points = [];
let records = [];
let selectedKey;
let referenceKey = '';
let storageKey;
let draftName;
let drag;

const keyOf = coordinates => coordinates.map(point => point.join(',')).join(';');
const copyPoints = coordinates => coordinates.map(point => [...point]);
const pointName = index => index ? `시설 ${spec.facility_ids[index - 1]}` : '입구';

function keepApart(candidate, other) {
  return Math.hypot(candidate[0] - other[0], candidate[1] - other[1]) >= spec.gap;
}

function drawBoard() {
  if (!spec || !points.length) return;
  const {clientWidth: width, clientHeight: height} = board;
  if (!width || !height) return;
  const pixel = Math.min(window.devicePixelRatio || 1, 2);
  canvas.width = Math.round(width * pixel);
  canvas.height = Math.round(height * pixel);
  const context = canvas.getContext('2d');
  if (!context) return;
  context.setTransform(canvas.width / spec.width, 0, 0, canvas.height / spec.height, 0, 0);
  context.clearRect(0, 0, spec.width, spec.height);
  context.strokeStyle = '#b3a6c5';
  context.lineWidth = 1;
  context.beginPath();
  for (let i = 0; i < points.length; i++) {
    const [x, z] = points[i];
    for (let j = i + 1; j < points.length; j++) {
      const [endX, endZ] = points[j];
      const blocked = points.some(([px, pz], k) =>
        k !== i && k !== j && (px - x) * (px - endX) + (pz - z) * (pz - endZ) <= 0);
      if (blocked) continue;
      context.moveTo(x, z);
      context.lineTo(endX, endZ);
    }
  }
  context.stroke();
}

function drawPoints() {
  points.forEach(([x, z], index) => {
    const point = nodes.children[index];
    point.style.left = `${100 * x / spec.width}%`;
    point.style.top = `${100 * z / spec.height}%`;
    const description = `${pointName(index)}, x ${x}m, y ${z}m`;
    point.setAttribute('aria-label', description);
    point.title = description;
  });
  drawBoard();
}

function setBoardStatus() {
  const known = records.find(record => record.key === keyOf(points));
  get('layout-board-state').textContent = known
    ? `${known.name} · 계산 결과 있음`
    : `편집 중인 배치 · 최소 간격 ${spec.gap}m`;
  get('layout-example').hidden = !known;
  get('layout-example-order').replaceChildren(...(known?.exampleOrder ?? []).map(id => label('li', id)));
}

function changePoint(index, x, z) {
  const position = [Math.round(Math.max(spec.margin, Math.min(spec.width - spec.margin, x))),
    Math.round(Math.max(spec.margin, Math.min(spec.height - spec.margin, z)))];
  if (points.some((point, other) => other !== index && !keepApart(position, point))) return;
  if (points[index].every((value, axis) => value === position[axis])) return;
  points[index] = position;
  preset.value = '';
  draftName = undefined;
  drawPoints();
}

function setDraft(coordinates, name) {
  points = copyPoints(coordinates);
  draftName = name;
  preset.value = spec.presets.find(item => keyOf(item.points) === keyOf(points))?.id ?? '';
  drawPoints();
  setBoardStatus();
}

function createMarker(_, index) {
  const button = label('button', index ? spec.facility_ids[index - 1] : '입구', 'layout-node');
  button.type = 'button';
  if (!index) button.classList.add('layout-entrance');
  button.onpointerdown = event => {
    if (event.button !== 0 || drag) return;
    const rectangle = board.getBoundingClientRect();
    drag = {id: event.pointerId, x: event.clientX, y: event.clientY, start: [...points[index]], rectangle};
    button.setPointerCapture(event.pointerId);
    button.classList.add('dragging');
  };
  button.onpointermove = event => {
    if (drag?.id !== event.pointerId || !button.hasPointerCapture(event.pointerId)) return;
    changePoint(index, drag.start[0] + (event.clientX - drag.x) * spec.width / drag.rectangle.width,
      drag.start[1] + (event.clientY - drag.y) * spec.height / drag.rectangle.height);
  };
  button.onlostpointercapture = event => {
    if (drag?.id !== event.pointerId) return;
    drag = undefined;
    button.classList.remove('dragging');
    setBoardStatus();
  };
  button.onkeydown = event => {
    const directions = {ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1]};
    const direction = directions[event.key];
    if (!direction) return;
    event.preventDefault();
    const step = event.shiftKey ? 10 : 2;
    changePoint(index, points[index][0] + direction[0] * step, points[index][1] + direction[1] * step);
    setBoardStatus();
  };
  return button;
}

function randomLayout() {
  const random = limit => spec.margin + Math.floor(Math.random() * (limit - spec.margin * 2 + 1));
  const coordinates = [points[0]];
  for (let attempt = 0; coordinates.length < points.length && attempt < 1000; attempt++) {
    const candidate = [random(spec.width), random(spec.height)];
    if (coordinates.every(other => keepApart(candidate, other))) coordinates.push(candidate);
  }
  if (coordinates.length === points.length) setDraft(coordinates);
}

function setFeedback(message = '') {
  const feedback = get('layout-feedback');
  feedback.textContent = message;
  feedback.hidden = !message;
}

function saveRecords() {
  try {
    localStorage.setItem(storageKey, JSON.stringify(records));
    return true;
  } catch {
    return false;
  }
}

function loadRecords() {
  try {
    const stored = JSON.parse(localStorage.getItem(storageKey));
    return Array.isArray(stored) ? stored.filter(record => record && Array.isArray(record.points)
      && record.points.length === spec.facility_ids.length + 1 && record.scenarios?.length) : [];
  } catch {
    return [];
  }
}

function updateResultSelectors() {
  resultSelect.replaceChildren(...records.map(record => new Option(record.name, record.key)));
  resultSelect.value = selectedKey;
  referenceSelect.replaceChildren(new Option('비교 안 함', ''), ...records.filter(record => record.key !== selectedKey)
    .map(record => new Option(record.name, record.key)));
  referenceSelect.value = referenceKey;
}

function showResults() {
  const record = records.find(item => item.key === selectedKey);
  const reference = records.find(item => item.key === referenceKey);
  get('layout-results').hidden = !record;
  get('layout-empty').hidden = Boolean(record);
  if (!record) return;
  const demand = Number(demandSelect.value) || 240;
  demandSelect.replaceChildren(...record.scenarios.map(row =>
    new Option(`${number.format(row.guest_count)}명`, String(row.guest_count))));
  demandSelect.value = String(demand);
  const currentRow = record.scenarios.find(row => row.guest_count === Number(demandSelect.value));
  const referenceRow = reference?.scenarios.find(row => row.guest_count === currentRow.guest_count);
  const metric = metricSelect.value;
  const caption = metricSelect.selectedOptions[0].textContent;
  get('layout-chart-label').textContent = `규모별 ${caption} (${unitByGain[metric]})`;
  const legend = get('layout-chart-key');
  legend.replaceChildren(label('li', record.name));
  if (reference) legend.append(label('li', reference.name, 'layout-other'));
  trend(record.scenarios, currentRow.guest_count, metric, reference?.scenarios);
  get('layout-run-details').textContent =
    `시드 ${spec.seed}부터 3회 평균 · 8분 유입 · 같은 시설 운영 조건`;
  get('layout-ref-column').hidden = !referenceRow;
  get('layout-delta-column').hidden = !referenceRow;
  const baseline = currentRow.condition_average.without_reward;
  const current = currentRow.condition_average.with_reward;
  const comparison = referenceRow?.condition_average.with_reward;
  const format = (value, unit) => `${number.format(value)}${unit}`;
  get('layout-metrics').replaceChildren(...metrics.map(([name, key, unit, higherIsBetter]) => {
    const row = label('tr', '');
    const title = label('th', name);
    title.scope = 'row';
    row.append(title, label('td', format(baseline[key], unit)), label('td', format(current[key], unit)));
    if (comparison) {
      const delta = Math.round((current[key] - comparison[key]) * 100) / 100;
      const change = label('td', (delta > 0 ? '+' : '') + format(delta, unit === '%' ? '%p' : unit));
      if (delta && higherIsBetter !== null) change.dataset.direction = (delta > 0) === higherIsBetter ? 'better' : 'worse';
      row.append(label('td', format(comparison[key], unit)), change);
    }
    return row;
  }));
}

function chooseRecord(key) {
  selectedKey = key;
  if (!referenceKey || referenceKey === selectedKey) {
    referenceKey = records.find(record => record.key !== selectedKey)?.key ?? '';
  }
  updateResultSelectors();
  showResults();
}

async function run() {
  if (running) return;
  const coordinates = copyPoints(points);
  const key = keyOf(coordinates);
  const prior = records.find(record => record.key === key);
  const name = prior?.name ?? draftName ?? `배치 ${records.length + 1}`;
  running = true;
  get('layout-run').disabled = true;
  setFeedback(`${name} · 방문객 규모 6개를 계산 중입니다.`);
  try {
    const response = await fetch(endpoint, {method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({points: coordinates}), signal: AbortSignal.timeout(45000)});
    const data = await response.json();
    if (!response.ok) {
      setFeedback(data.error?.message ?? '배치를 계산하지 못했습니다.');
      return;
    }
    const record = {key, name, points: coordinates, exampleOrder: data.example_order, scenarios: data.scenarios};
    if (prior) records = records.map(item => item.key === key ? record : item);
    else records.push(record);
    setFeedback(saveRecords() ? '' : '브라우저 저장 공간을 사용할 수 없어 현재 탭에 결과를 보관합니다.');
    chooseRecord(key);
    setBoardStatus();
  } catch (error) {
    setFeedback(error.name === 'TimeoutError' ? '계산 응답 시간이 초과됐습니다. 다시 시도해 주세요.'
      : '배치 실험 서버에 연결하지 못했습니다. 다시 시도해 주세요.');
  } finally {
    get('layout-run').disabled = false;
    running = false;
  }
}

export async function setLayoutExperimentVisible(visible) {
  if (!visible || spec || loading) return;
  loading = true;
  get('layout-retry').hidden = true;
  try {
    const response = await fetch(endpoint, {signal: AbortSignal.timeout(10000)});
    if (!response.ok) throw new Error();
    spec = await response.json();
    storageKey = `magic-pass/layout/${spec.model_version}/${spec.seed}`;
    records = loadRecords();
    preset.append(...spec.presets.map(item => new Option(item.name, item.id)));
    get('layout-workspace').hidden = false;
    const initial = records.at(-1) ?? spec.presets[0];
    nodes.replaceChildren(...initial.points.map(createMarker));
    setDraft(initial.points, initial.name);
    if (initial.key) chooseRecord(initial.key);
    setFeedback();
  } catch {
    spec = undefined;
    get('layout-retry').hidden = false;
    setFeedback('배치 실험을 불러오지 못했습니다.');
  } finally {
    loading = false;
  }
}

preset.onchange = () => {
  const configuration = spec.presets.find(item => item.id === preset.value);
  if (configuration) setDraft(configuration.points, configuration.name);
};
resultSelect.onchange = () => {
  const record = records.find(item => item.key === resultSelect.value);
  setDraft(record.points, record.name);
  chooseRecord(record.key);
};
referenceSelect.onchange = () => { referenceKey = referenceSelect.value; showResults(); };
demandSelect.onchange = metricSelect.onchange = showResults;
get('layout-random').onclick = randomLayout;
get('layout-run').onclick = () => void run();
get('layout-retry').onclick = () => void setLayoutExperimentVisible(true);
new ResizeObserver(drawBoard).observe(board);
