import {characterPhase, characterProgress, estimatedWaitLabel, estimatedWaitMinutes, facilityMetrics, poll} from './live-state.mjs';
import {linkAdoptionCamera} from './adoption-camera.mjs';
import {renderAdoptionTrend} from './adoption-trend.mjs';
import {setCrowdVisible} from './operator-crowd.js';
import {setLayoutExperimentVisible} from './operator-layout.js';
import {initializeOperator, renderOperator, setOperatorActive} from './operator.js';

const get = id => document.getElementById(id);
const host = get('scene');
const panel = get('facility-panel');
const title = get('facility-title');
const simulationPanel = get('simulation-panel');
const baseline = new URLSearchParams(location.search).get('adoption') === '0';
const tabList = document.querySelector('.workspace-links');
const tabs = [...tabList.querySelectorAll('[role="tab"]')];

let view;
let mapConfig;
let mapLoading = false;
let latestSnapshot;
let selectedId;
let selectionTrigger;
let live;
let selectedCharacter;
let qrTrigger;
const qrPicker = get('qr-characters');
const followButton = get('focus-qr');
const endQrSession = get('end-qr-session');
const qrEndStatus = get('qr-end-status');
const simulationRideFields = ['status', 'queue', 'estimated-wait', 'passengers'];
const vehicleLabels = new Map();
let comparisonSnapshot;
let comparisonCamera;
let renderComparison;

let baselineWindow;
get('open-adoption-comparison').onclick = () => {
  const status = get('adoption-window-status');
  if (!baselineWindow || baselineWindow.closed) {
    baselineWindow = window.open('/?adoption=0', '_blank', 'popup,width=1200,height=800');
    if (baselineWindow) baselineWindow.opener = null;
  } else baselineWindow.focus();
  status.textContent = baselineWindow ? '' : '비교 창이 차단되었습니다. 팝업을 허용한 뒤 다시 눌러 주세요.';
};

function select(id, trigger) {
  if (baseline) {
    comparisonCamera?.select(id);
    return;
  }
  closeCharacter(false);
  const facility = view.map.facilities.find(item => item.id === id);
  selectionTrigger = trigger ?? vehicleLabels.get(id);
  selectedId = id;
  view.select(id);
  comparisonCamera?.select(id, {focus: false});
  title.textContent = facility.name;
  panel.hidden = false;
  renderRide();
  title.focus({preventScroll: true});
}

function closePanel(restoreFocus = true) {
  selectedId = null;
  view.select(null);
  comparisonCamera?.select(null, {focus: false});
  panel.hidden = true;
  const label = selectionTrigger;
  selectionTrigger = null;
  if (restoreFocus) (label?.isConnected && !label.hidden ? label : get('reset')).focus({preventScroll: true});
}

get('close-panel').onclick = () => closePanel();
panel.querySelector('[data-action="focus"]').onclick = () => view?.focus(selectedId);

document.addEventListener('keydown', event => {
  if (event.key !== 'Escape' || simulationPanel.hidden) return;
  if (!panel.hidden) closePanel();
  else if (!get('qr-panel').hidden) closeCharacter();
  else return;
  event.preventDefault();
});

const fullscreen = get('fullscreen');
fullscreen.hidden = !document.fullscreenEnabled;
fullscreen.onclick = async () => {
  get('screen-message').hidden = true;
  try {
    if (document.fullscreenElement) await document.exitFullscreen();
    else await document.documentElement.requestFullscreen();
  } catch {
    get('screen-message').textContent = '브라우저에서 전체 화면으로 전환할 수 없습니다.';
    get('screen-message').hidden = false;
  }
};
document.addEventListener('fullscreenchange', () => {
  const isFullscreen = Boolean(document.fullscreenElement);
  const label = isFullscreen ? '전체 화면 종료' : '전체 화면';
  fullscreen.setAttribute('aria-pressed', String(isFullscreen));
  fullscreen.setAttribute('aria-label', label);
  fullscreen.querySelector('.fullscreen-label').textContent = label;
});

function showError(message) {
  get('map-status').textContent = '지도 표시 오류';
  get('error').textContent = message;
  get('error').hidden = false;
}

function renderRide() {
  const values = facilityMetrics(live, selectedId);
  get('ride-metrics').hidden = !values;
  if (!values) return;
  for (const field of simulationRideFields) get(`ride-${field}`).textContent = values[field];
}

function renderCharacter() {
  const person = live?.qr.characters.find(character => character.character_id === selectedCharacter);
  if (!person) {
    closeCharacter(false);
    return;
  }
  const preview = person.route_preview;
  const facility = view.map.facilities.find(item => item.id === preview?.facility_id);
  get('qr-title').textContent = `QR 캐릭터 · ${person.character_id.slice(-6)}`;
  get('qr-phase').textContent = characterPhase[person.phase];
  const progress = characterProgress(person);
  get('qr-progress').textContent = progress;
  get('qr-progress').hidden = !progress;
  get('qr-destination').textContent = facility ? `추천 목적지 · ${facility.name}` : '추천 경로 대기';
  view.showCharacterRoute(preview?.route ?? null);
}

function selectCharacter(id, trigger) {
  if (!panel.hidden) closePanel(false);
  if (selectedCharacter !== id) {
    view.stopFollowing();
    qrEndStatus.hidden = true;
  }
  selectedCharacter = id;
  updateFollowButton();
  qrTrigger = trigger;
  qrPicker.value = id;
  view.characters.forEach(({element}, key) => element.setAttribute('aria-pressed', String(key === id)));
  get('qr-panel').hidden = false;
  renderCharacter();
  if (trigger === qrPicker) centerCharacter();
  else view.render();
  get('qr-title').focus({preventScroll: true});
}

function closeCharacter(restoreFocus = true) {
  if (!selectedCharacter) return;
  selectedCharacter = null;
  view.stopFollowing();
  updateFollowButton();
  qrPicker.value = '';
  view.characters.forEach(({element}) => element.setAttribute('aria-pressed', 'false'));
  get('qr-panel').hidden = true;
  view.showCharacterRoute(null);
  view.render();
  if (restoreFocus) (qrTrigger?.isConnected && !qrTrigger.hidden ? qrTrigger : qrPicker).focus();
}

qrPicker.onchange = () => qrPicker.value ? selectCharacter(qrPicker.value, qrPicker) : closeCharacter(false);
get('close-qr').onclick = () => closeCharacter();
endQrSession.onclick = async () => {
  const character = selectedCharacter;
  if (!character || !window.confirm(`QR 캐릭터 ${character.slice(-6)}의 세션을 종료할까요? 진행 중인 코스가 끝납니다.`)) return;
  endQrSession.disabled = true;
  qrEndStatus.hidden = true;
  let message;
  try {
    const response = await fetch('/api/operator/qr/session/end', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({contract_version: 'recommendation.v1', character_id: character}),
      signal: AbortSignal.timeout(15000),
    });
    if (response.ok) {
      if (selectedCharacter === character) closeCharacter();
      return;
    }
    const data = await response.json().catch(() => null);
    message = data?.error?.message;
  } catch {
    message = '시연 서버에 연결할 수 없습니다. 다시 시도해 주세요.';
  } finally {
    endQrSession.disabled = false;
  }
  if (selectedCharacter === character) {
    qrEndStatus.textContent = message ?? '세션 종료를 확인할 수 없습니다. 다시 시도해 주세요.';
    qrEndStatus.hidden = false;
  }
};
function centerCharacter() {
  const person = live?.qr.characters.find(character => character.character_id === selectedCharacter);
  if (person) view.focusPoint(person.position.point ?? person.map_point);
}

function updateFollowButton() {
  const following = !!selectedCharacter && view?.trackedCharacter === selectedCharacter;
  followButton.setAttribute('aria-pressed', String(following));
  followButton.title = following ? '카메라 고정 해제' : '캐릭터 확대 및 따라가기';
}

followButton.onclick = () => {
  if (!selectedCharacter) return;
  if (view.trackedCharacter === selectedCharacter) view.stopFollowing();
  else view.followCharacter(selectedCharacter);
  updateFollowButton();
};

function showLiveStatus(message) {
  if (!get('error').hidden) return;
  const status = get('map-status');
  if (status.textContent !== message) status.textContent = message;
}

function applyLive(snapshot) {
  if (live?.run_id !== snapshot?.run_id) {
    view.visitorTimeline.clear();
    view.setCharacters([]);
  }
  live = snapshot;
  if (snapshot?.comparison) renderComparison(snapshot);
  const background = snapshot?.background;
  const characters = snapshot?.qr.characters ?? [];
  get('population').hidden = !snapshot;
  if (background) get('present').textContent = `${background.present_people}명`;
  if (qrPicker.options.length !== characters.length + 1 ||
      characters.some((person, index) => qrPicker.options[index + 1]?.value !== person.character_id)) {
    qrPicker.replaceChildren(new Option(`${characters.length}명`, ''), ...characters.map(person =>
      new Option(`QR · ${person.character_id.slice(-6)}`, person.character_id)));
    qrPicker.value = selectedCharacter ?? '';
    qrPicker.disabled = !characters.length;
  }
  for (const [id, label] of vehicleLabels) {
    const vehicles = snapshot?.rides[id]?.vehicles;
    label.dataset.operation = vehicles?.some(v => v.state === 'running') ? 'running' : vehicles ? 'station' : '';
  }
  view.setCharacters(characters, selectCharacter, snapshot?.clock);
  view.setVisitors([...(background?.visitors ?? []), ...(background?.pedestrian_ends ?? [])], snapshot?.clock);
  renderRide();
  renderCharacter();
  view.render();
}

host.addEventListener('map-error', event => showError(event.detail));
host.addEventListener('map-interaction', updateFollowButton);
host.addEventListener('view-change', event => {
  get('scale').textContent = Math.round(event.detail.zoom * 100) + '%';
});
function zoomMap(factor) {
  (comparisonCamera ?? view)?.zoom(factor);
}
get('zoom-in').onclick = () => zoomMap(1.25);
get('zoom-out').onclick = () => zoomMap(.8);
function showMapOverview(top) {
  view?.stopFollowing();
  updateFollowButton();
  if (comparisonCamera) comparisonCamera.select(null, {top});
  else view?.home(top);
}
get('reset').onclick = () => showMapOverview(false);
get('top-view').onclick = () => showMapOverview(true);

function initializeComparison() {
  const percent = baseline ? 0 : 100;
  const title = baseline ? '추천 미제공' : '보상형 추천';
  const demo = get('adoption-demo');
  const status = get('adoption-demo-status');
  demo.parentElement.dataset.adoptionDemo = String(percent);
  demo.hidden = false;
  get('adoption-demo-title').textContent = title;
  if (baseline) document.title = `${title} · 매직아일랜드 연속 시뮬레이션`;
  status.textContent = '연속 시뮬레이션을 불러오는 중입니다.';
  view.resize();
  view.home(false, true);
  const format = new Intl.NumberFormat('ko-KR');
  const people = count => `${format.format(count)}명`;
  const names = new Map(mapConfig.map.facilities.map(({id, name}) => [id, name]));
  let selectedFacility = null;
  comparisonCamera = linkAdoptionCamera(host, view, id => {
    selectedFacility = id;
    if (baseline || panel.hidden || id) view.select(id);
    if (!baseline && id && !panel.hidden && selectedId !== id) {
      selectedId = id;
      get('facility-title').textContent = names.get(id);
      renderRide();
    }
    if (comparisonSnapshot) renderQueue(comparisonSnapshot);
  }, message => { get('adoption-camera-status').textContent = message; },
  () => !selectedCharacter && !simulationPanel.hidden);
  function renderQueue({comparison, clock}) {
    const id = selectedFacility ?? comparison.focus;
    const focus = comparison.queues[id];
    const name = names.get(id);
    get('adoption-demo-queue-facility').textContent = `${name} 대기 인원`;
    get('adoption-demo-queue').textContent = people(focus.people + focus.nearby);
    get('adoption-demo-split').textContent = `줄 안 ${people(focus.people)} · 주변 보행 ${people(focus.nearby)}`;
    if (percent) {
      const baseline = comparison.baseline_queues[id];
      const saved = baseline.people + baseline.nearby - focus.people - focus.nearby;
      const delta = get('adoption-demo-delta');
      delta.hidden = false;
      delta.toggleAttribute('data-increase', saved < 0);
      delta.textContent = saved === 0 ? '같은 시각 추천 미제공 화면과 동일'
        : `같은 시각 추천 미제공 대비 ${people(Math.abs(saved))} ${saved > 0 ? '감소' : '증가'}`;
    }
    renderAdoptionTrend(get('adoption-trend-chart'), comparison, id, name, clock.sim_time_s);
  }

  renderComparison = snapshot => {
    const {background, comparison, clock} = snapshot;
    if (comparisonSnapshot?.run_id !== snapshot.run_id) {
      view.enableLiveAdoptionHeatmap(comparison.density_scale);
      get('adoption-demo-scale').textContent = `${people(comparison.density_scale)} 이상`;
      get('adoption-demo-assumptions').textContent = percent
        ? `배경 방문객의 완주 보상 수락률 ${comparison.acceptance_percent}% 가정 · QR 참여 포함`
        : '배경 방문객이 선호 순서로 방문';
    }
    comparisonSnapshot = snapshot;
    const seconds = Math.floor(clock.sim_time_s);
    const stamp = `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`;
    get('adoption-demo-clock').textContent = `공통 경과 ${stamp} · ${clock.time_scale}배속`;
    get('adoption-demo-present').textContent = people(background.present_people);
    get('adoption-demo-arriving').textContent = people(comparison.arriving);
    get('adoption-demo-leaving').textContent = people(comparison.leaving);
    const riding = Object.values(snapshot.rides).reduce((sum, ride) => sum + ride.riding_people, 0);
    get('adoption-demo-activity').textContent = `누적 입장 ${people(background.entered_total)} · 탑승 중 ${people(riding)}`;
    renderQueue(snapshot);
    const [facility, peak] = Object.entries(comparison.queues).reduce((a, b) => b[1].wait > a[1].wait ? b : a);
    get('adoption-demo-peak').textContent = estimatedWaitLabel(peak.wait);
    get('adoption-demo-facility').textContent = names.get(facility);
    if (percent === 100) {
      const baselinePeak = Math.max(...Object.values(comparison.baseline_queues).map(({wait}) => wait));
      const saved = estimatedWaitMinutes(baselinePeak) - estimatedWaitMinutes(peak.wait);
      const delta = get('adoption-demo-peak-delta');
      delta.hidden = false;
      delta.toggleAttribute('data-increase', saved < 0);
      delta.textContent = saved === 0 ? '같은 시각 추천 미제공 화면과 1분 미만 차이'
        : `같은 시각 추천 미제공 대비 약 ${format.format(Math.abs(saved))}분 ${saved > 0 ? '감소' : '증가'}`;
    }

    for (const [id, label] of vehicleLabels) {
      const {people: queued, nearby} = comparison.queues[id];
      const count = people(queued + nearby);
      if (label.dataset.adoptionPeople !== count) {
        label.dataset.adoptionPeople = count;
        label.textContent = `${names.get(id)} ${count}`;
        label.setAttribute('aria-description', `대기 ${count}`);
      }
      label.toggleAttribute('data-adoption-empty', queued + nearby === 0);
    }
    get('adoption-demo-summary').hidden = false;
    status.textContent = '';
  };
}

function comparisonPollDelay() {
  const interval = comparisonSnapshot?.comparison.frame_interval_ms || 400;
  return interval - (Date.now() - 80) % interval;
}

function startBaseline() {
  const status = get('adoption-demo-status');
  void poll(async () => {
    const response = await fetch('/api/adoption/0/state', {signal: AbortSignal.timeout(45000)});
    if (!response.ok) throw new Error();
    return response.json();
  }, snapshot => {
    if (snapshot.map_hash !== mapConfig.mapHash) {
      status.textContent = '지도 설정이 변경되었습니다. 새로고침해 주세요.';
      return;
    }
    renderComparison(snapshot);
    view.setVisitors([...snapshot.background.visitors, ...(snapshot.background.pedestrian_ends ?? [])], snapshot.clock);
    view.render();
  }, () => {
    status.textContent = comparisonSnapshot ? '시뮬레이션 연결을 복구하는 중입니다.' : '연속 시뮬레이션에 연결하는 중입니다.';
  }, comparisonPollDelay);
}

function updateMap() {
  if (!view || simulationPanel.hidden || baseline || live === latestSnapshot) return;
  if (live?.run_id !== latestSnapshot?.run_id) closeCharacter(false);
  applyLive(latestSnapshot);
}

function renderActiveTab() {
  if (simulationPanel.hidden) renderOperator(latestSnapshot);
  else updateMap();
}

async function initializeMap() {
  if (!mapConfig || mapLoading || simulationPanel.hidden || !get('error').hidden) return;
  mapLoading = true;
  try {
    const {MagicIslandMap} = await import('./map3d.js');
    if (simulationPanel.hidden) return;
    const {map, signs} = mapConfig;
    view = new MagicIslandMap(host, map, select, {signs});
    for (const label of host.querySelectorAll('.facility-label')) vehicleLabels.set(label.dataset.facility, label);
    // 브라우저 검증에 사용하는 읽기 전용 장면 상태.
    window.inspectMagicMap = () => ({...view.inspect(), context: live?.qr.context,
      clock: comparisonSnapshot?.clock ?? live?.clock, comparisonPercent: comparisonSnapshot?.comparison.percent,
      heatmapScale: view.adoptionHeatmap?.scale});
    initializeComparison();
    updateMap();
    get('loading').remove();
    if (baseline) startBaseline();
  } catch (error) {
    showError('3D 지도를 불러오지 못했습니다. 서버 연결과 브라우저의 WebGL 지원을 확인하세요.');
    get('loading').textContent = '3D 지도를 표시할 수 없습니다.';
    console.error(error);
  } finally {
    mapLoading = false;
  }
}

function activateTab(path, record = false) {
  const selected = tabs.find(tab => tab.dataset.path === path) ?? tabs[0];
  for (const tab of tabs) {
    const active = tab === selected;
    tab.setAttribute('aria-selected', String(active));
    tab.tabIndex = active ? 0 : -1;
    get(tab.getAttribute('aria-controls')).hidden = !active;
  }
  if (record && location.pathname !== path) {
    history.pushState(null, '', path);
    if (simulationPanel.hidden) get('operator-panel').scrollTop = 0;
  }
  document.title = `매직아일랜드 ${selected.textContent}`;
  setLayoutExperimentVisible(simulationPanel.hidden);
  setCrowdVisible(simulationPanel.hidden);
  setOperatorActive(simulationPanel.hidden);
  if (!simulationPanel.hidden) {
    if (view) view.resize();
    else void initializeMap();
  }
  renderActiveTab();
}

for (const tab of tabs) tab.onclick = () => activateTab(tab.dataset.path, true);
tabList.addEventListener('keydown', event => {
  const index = tabs.indexOf(event.target);
  if (index < 0) return;
  const indices = {ArrowLeft: index - 1, ArrowRight: index + 1, Home: 0, End: tabs.length - 1};
  if (!Object.hasOwn(indices, event.key)) return;
  event.preventDefault();
  const tab = tabs[(indices[event.key] + tabs.length) % tabs.length];
  activateTab(tab.dataset.path, true);
  tab.focus();
});
window.addEventListener('popstate', () => activateTab(location.pathname));
activateTab(location.pathname);

async function initialize() {
  try {
    const response = await fetch('/api/meta', {signal: AbortSignal.timeout(5000)});
    if (!response.ok) throw new Error('지도 설정을 가져오지 못했습니다.');
    const {map, hashes, signs = [], can_end_qr_sessions = false} = await response.json();
    endQrSession.hidden = baseline || !can_end_qr_sessions;
    mapConfig = {map, signs, mapHash: hashes.map};
    initializeOperator(map, signs);
    void initializeMap();
    if (baseline) return;
    showLiveStatus('운영 상태 연결 중');
    void poll(async () => {
      const response = await fetch('/api/state', {signal: AbortSignal.timeout(latestSnapshot ? 10000 : 45000)});
      if (!response.ok) throw new Error('운영 상태를 가져오지 못했습니다.');
      return response.json();
    }, snapshot => {
      if (snapshot.map_hash !== hashes.map || snapshot.qr.context.map_hash !== hashes.map ||
          snapshot.run_id !== snapshot.qr.context.run_id) {
        latestSnapshot = null;
        renderActiveTab();
        showLiveStatus('지도 버전 불일치 · 새로고침 필요');
        return;
      }
      latestSnapshot = snapshot;
      renderActiveTab();
      showLiveStatus('시뮬레이션 연결됨');
    }, () => showLiveStatus(latestSnapshot ? '운영 상태 갱신 지연' : '운영 상태 연결 지연'), comparisonPollDelay);
  } catch (error) {
    showError('3D 지도를 불러오지 못했습니다. 서버 연결과 브라우저의 WebGL 지원을 확인하세요.');
    get('loading').textContent = '3D 지도를 표시할 수 없습니다.';
    console.error(error);
  }
}
void initialize();
