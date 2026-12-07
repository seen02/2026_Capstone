import {label, rewardImage} from './reward-views.js';
import {createCrowdGainChart} from './operator-visuals.js';

const get = id => document.getElementById(id);
const persona = get('crowd-persona');
const refresh = get('crowd-refresh');
const feedback = get('crowd-feedback');
const demandRows = get('crowd-demand-rows');
const gainMetric = get('crowd-gain-metric');
const gainCanvas = get('crowd-gain-chart');
const gainChart = createCrowdGainChart(gainCanvas);
const number = new Intl.NumberFormat('ko-KR', {maximumFractionDigits: 2});
const precise = new Intl.NumberFormat('ko-KR', {maximumFractionDigits: 3});
const chartLabels = {
  effective_cells_increase: '유효 점유 구역 증가(칸)',
  hotspot_reduction_pp: '최혼잡 구역 집중도 감소(%p)',
  wait_saved_per_guest_minutes: '1인당 대기 절감(분/명)',
};
const items = [
  ['코스 수락 인원', 'participants', '명', null],
  ['유효 점유 구역', 'effective_cells', '칸', false],
  ['최혼잡 구역 집중도', 'hotspot_percent', '%', true],
  ['최대 대기 부하', 'peak_percent', '%', true],
  ['혼잡 누적 시간', 'crowded_facility_minutes', '분', true],
  ['평균 대기', 'mean_wait_minutes', '분', true],
  ['대기시간 95백분위', 'p95_wait_minutes', '분', true],
];
let visible = false;
let busy = false;
let timer;
let snapshot;
let experimentKey;
let selectedCount;

function table(without, withReward) {
  return items.map(([title, key, unit, lowerIsBetter]) => {
    const row = label('tr', '');
    const heading = label('th', title);
    heading.scope = 'row';
    const delta = Math.round((withReward[key] - without[key]) * 1000) / 1000;
    const deltaLabel = precise.format(Math.abs(delta));
    const deltaUnit = unit === '%' ? '%p' : unit;
    const change = label('td', delta === 0 ? '동일' : `${deltaLabel}${deltaUnit} ${delta > 0 ? '증가' : '감소'}`);
    if (delta && lowerIsBetter !== null) change.dataset.direction = (delta < 0) === lowerIsBetter ? 'better' : 'worse';
    row.append(heading, label('td', precise.format(without[key]) + unit),
      label('td', precise.format(withReward[key]) + unit), change);
    return row;
  });
}

function facilities(data, scenario) {
  const previous = new Map(scenario.without_reward.facilities.map(row => [row.facility_id, row.peak_percent]));
  const current = new Map(scenario.with_reward.facilities.map(row => [row.facility_id, row.peak_percent]));
  const scale = Math.max(100, ...previous.values(), ...current.values());
  return data.facilities.filter(row => current.has(row.facility_id)).map(({facility_id: id, name}) => {
    const row = label('div', '', 'crowd-facility');
    const readings = label('div', '', 'crowd-reading');
    for (const [kind, value, title] of [['without', previous.get(id), '기존 지도'], ['with', current.get(id), '앱 + 보상']]) {
      const line = label('div', '', 'crowd-bar-row');
      line.dataset.case = kind;
      const track = label('span', '', 'crowd-track');
      const bar = label('span', '', 'crowd-bar');
      bar.style.width = `${100 * value / scale}%`;
      track.append(bar);
      const tag = label('span', '');
      tag.append(label('span', `${title} `, 'visually-hidden'), number.format(value) + '%');
      line.append(track, tag);
      readings.append(line);
    }
    row.append(label('strong', name), readings);
    return row;
  });
}

function selectedScenario() {
  return snapshot.experiment.scenarios.find(row => row.guest_count === selectedCount);
}

function gifts() {
  const {rewards, qr_rewards: qr} = snapshot;
  const trial = selectedScenario().with_reward;
  const counts = trial.customer_mix[Number(persona.value)]?.choices;
  const choices = persona.value === 'all' ? trial.reward_choices : counts;
  const sum = status => Object.values(qr[status]).reduce((total, n) => total + n, 0);
  get('crowd-live-totals').textContent =
    `QR 선택 ${sum('selected')}건 · 획득 ${sum('earned')}건 · 취소 ${sum('cancelled')}건 · 만료 ${sum('expired')}건`;
  const list = get('crowd-rewards');
  if (!list.childElementCount) {
    list.append(...rewards.map(reward => {
      const item = label('li', '');
      item.append(rewardImage(reward), label('strong', reward.name), label('span', ''));
      return item;
    }));
  }
  for (const [index, reward] of rewards.entries()) {
    list.children[index].lastElementChild.textContent = `가상 ${choices?.[reward.id] ?? 0} · QR ${qr.selected[reward.id] ?? 0}`;
  }
}

const signed = value => value > 0 ? `+${precise.format(value)}` : precise.format(value || 0);

function renderDemandRows(scenarios) {
  return scenarios.map(scenario => {
    const row = label('tr', '');
    const header = label('th', '');
    header.scope = 'row';
    const button = label('button', `${number.format(scenario.guest_count)}명`);
    button.type = 'button';
    button.dataset.count = scenario.guest_count;
    button.setAttribute('aria-controls', 'crowd-metrics crowd-rewards');
    button.onclick = () => selectDemand(scenario.guest_count);
    header.append(button);
    row.append(header);
    const {effective_cells_increase: spread, hotspot_reduction_pp: hotspot, wait_saved_per_guest_minutes: wait,
      peak_load_reduction_pp: load, crowded_minutes_reduction: crowd} = scenario.gain_summary;
    const {without_reward: before, with_reward: after} = scenario.spatial_average;
    for (const [gain, detail] of [
      [spread, `${precise.format(before.effective_cells)} → ${precise.format(after.effective_cells)}`],
      [hotspot, `${precise.format(before.hotspot_percent)}% → ${precise.format(after.hotspot_percent)}%`],
      [wait, `${signed(wait.min)} ~ ${signed(wait.max)}`],
      [load, null], [crowd, null],
    ]) {
      const cell = label('td', signed(gain.mean));
      if (gain.mean) cell.dataset.direction = gain.mean > 0 ? 'better' : 'worse';
      if (detail) cell.append(label('small', detail));
      row.append(cell);
    }
    return row;
  });
}

function renderGainChart() {
  if (!snapshot) return;
  const metric = gainMetric.value;
  get('crowd-gain-label').textContent = chartLabels[metric];
  gainCanvas.setAttribute('aria-label', `방문객 규모별 ${chartLabels[metric]} 그래프`);
  gainChart(snapshot.experiment.scenarios, selectedCount, metric);
}

function selectDemand(count) {
  selectedCount = count;
  for (const button of demandRows.querySelectorAll('button')) {
    button.setAttribute('aria-pressed', Number(button.dataset.count) === count);
  }
  const scenario = selectedScenario();
  const {source_sim_time_s: simTime} = snapshot.experiment;
  get('crowd-context').textContent =
    `방문객 ${number.format(count)}명 · 이용 ${number.format(scenario.with_reward.visits)}건 · 기준 시점 ${number.format(simTime / 60)}분 · 대표 시드 ${scenario.seed}`;
  get('crowd-metrics').replaceChildren(...table(scenario.without_reward, scenario.with_reward));
  get('crowd-facilities').replaceChildren(...facilities(snapshot, scenario));
  renderGainChart();
  gifts();
}

function render(data) {
  snapshot = data;
  const experiment = data.experiment;
  const key = `${experiment.source_run_id}/${experiment.source_sim_time_s}`;
  get('crowd-results').hidden = false;
  if (key !== experimentKey) {
    experimentKey = key;
    const selected = persona.value || 'all';
    const options = [new Option('전체 유형', 'all'), ...experiment.with_reward.customer_mix.map(
      (row, index) => new Option(row.customer, String(index)))];
    persona.replaceChildren(...options);
    persona.value = selected;
    get('crowd-demand-context').textContent =
      `규모별 ${number.format(experiment.arrival_window_seconds / 60)}분간 유입 · 같은 초기 대기열 · 시드 ${experiment.seed_count}개 평균 · 상세 표와 굿즈 선택은 대표 시드`;
    get('crowd-spatial-note').textContent =
      `${experiment.spatial_cell_m}×${experiment.spatial_cell_m}m 격자에서 ${experiment.spatial_sample_seconds}초마다 실험 방문객의 이동·대기·탑승 위치를 표본화합니다. 구역 수가 클수록 고르게 퍼진 상태입니다.`;
    demandRows.replaceChildren(...renderDemandRows(experiment.scenarios));
    selectDemand(selectedScenario()?.guest_count ?? experiment.guest_count);
  } else {
    gifts();
  }
  feedback.hidden = true;
}

async function loadComparison(recalculate = false) {
  if (busy) return;
  busy = true;
  clearTimeout(timer);
  refresh.disabled = true;
  let preparing = false;
  if (recalculate) {
    feedback.textContent = '현재 대기열을 기준으로 두 조건을 계산하는 중입니다.';
    feedback.hidden = false;
  }
  try {
    const response = await fetch(`/api/operator/crowd${recalculate ? '?refresh=1' : ''}`, {
      signal: AbortSignal.timeout(recalculate ? 90000 : 10000),
    });
    if (response.status === 202) {
      preparing = true;
      feedback.textContent = '서버에서 첫 비교 결과를 준비하는 중입니다.';
      feedback.hidden = false;
      return;
    }
    if (!response.ok) {
      const data = await response.json().catch(() => null);
      throw new Error(data?.error?.message);
    }
    render(await response.json());
  } catch (error) {
    feedback.textContent = error instanceof Error && error.name === 'Error' && error.message
      ? error.message : '비교 데이터를 가져오지 못했습니다. 잠시 뒤 다시 시도해 주세요.';
    feedback.hidden = false;
  } finally {
    busy = false;
    refresh.disabled = preparing;
    schedule(preparing ? 1000 : 5000);
  }
}

function schedule(delay) {
  clearTimeout(timer);
  if (visible && !document.hidden) timer = setTimeout(() => void loadComparison(), delay);
}

export function setCrowdVisible(shown) {
  visible = shown;
  if (shown && !document.hidden) void loadComparison();
  else clearTimeout(timer);
}

persona.onchange = gifts;
gainMetric.onchange = renderGainChart;
refresh.onclick = () => void loadComparison(true);
document.addEventListener('visibilitychange', () => setCrowdVisible(visible));
