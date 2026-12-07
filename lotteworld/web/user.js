import {poll, sameWorld} from './live-state.mjs';
import {label, rewardImage} from './reward-views.js';

const element = id => document.getElementById(id);
const signId = new URLSearchParams(location.search).get('sign_id') ?? 'magic-island-west';
const splash = element('splash');
const stageIds = ['select', 'preview', 'rewards', 'active', 'completed'];
const mapScene = element('user-scene');
const mapStatus = element('map-status');
const dialog = element('cancel-dialog');
const barcodeButton = element('show-reward-barcode');
const rewardBarcode = element('reward-barcode');
const minutes = seconds => Math.ceil(seconds / 60);
const duration = seconds => {
  const wholeMinutes = Math.floor(seconds / 60);
  const remainder = seconds % 60;
  if (!wholeMinutes) return remainder ? `${remainder}초` : '0분';
  return remainder ? `${wholeMinutes}분 ${remainder}초` : `${wholeMinutes}분`;
};
const missingSession = ['session_expired', 'session_required', 'session_mismatch', 'context_mismatch'];
const descriptions = {
  'atlantis': '물길을 가르는 급류 코스터',
  'gyro-drop': '높은 탑에서 자유낙하',
  'gyro-swing': '커다란 진자와 공중 회전',
  'gyro-spin': '레일 위를 오가는 회전 디스크',
  'comet-express': '어둠 속을 달리는 실내 코스터',
  'arcana-ride': '아기자기한 순환 라이드',
};
const phaseNames = {
  moving: '이동 중', waiting_at_entrance: '입구 대기 중', queued: '줄에서 대기 중',
  boarding: '탑승 중', riding: '이용 중', unloading: '하차 중',
};
// Code 39에서 시연 접두사와 16진수 코스 식별자에 필요한 패턴만 사용한다.
const barcodePatterns = {
  0: 0x034, 1: 0x121, 2: 0x061, 3: 0x160, 4: 0x031, 5: 0x130, 6: 0x070, 7: 0x025, 8: 0x124, 9: 0x064,
  A: 0x109, B: 0x049, C: 0x148, D: 0x019, E: 0x118, F: 0x058, M: 0x142, O: 0x112, '-': 0x085, '*': 0x094,
};

let state;
let stage;
let selectedRides = [];
let selectedReward;
let busy = false;
let generation = 0;
let view;
let mapHash;
let mapLoading = false;
let followedCharacter;
let notice = '';
let cancelFrom;
let shownRouteStep;

function text(node, value) {
  if (node.textContent !== value) node.textContent = value;
}

async function request(path, method = 'GET', body) {
  const response = await fetch('/api/user/' + path, {
    method,
    headers: body ? {'Content-Type': 'application/json'} : undefined,
    body: body ? JSON.stringify({contract_version: 'recommendation.v1', ...body}) : undefined,
    signal: AbortSignal.timeout(15000),
  });
  const data = await response.json().catch(() => null);
  if (response.ok && data) return data;
  throw Object.assign(new Error(data?.error?.message ?? '서버에 연결할 수 없어요. 다시 시도해 주세요.'),
    {code: data?.error?.code});
}

function message(value) {
  notice = value;
  const node = element('journey-message');
  node.hidden = !value;
  text(node, value);
}

function renderButtons() {
  element('plan-route').disabled = busy || selectedRides.length === 0;
  element('start-route').disabled = busy || !selectedReward;
  for (const id of ['choose-reward', 'alternative-route', 'continue-visit', 'end-visit', 'restart-route',
    'confirm-cancel', 'back-to-preview']) element(id).disabled = busy;
  for (const button of document.querySelectorAll('.cancel-route')) button.disabled = busy;
  for (const button of element('ride-choices').querySelectorAll('button')) button.disabled = busy;
  for (const button of element('reward-choices').querySelectorAll('button')) button.disabled = busy;
}

function renderRideSelection() {
  for (const button of element('ride-choices').children) {
    const index = selectedRides.indexOf(button.dataset.facility);
    button.setAttribute('aria-pressed', index >= 0);
    const rank = button.querySelector('.ride-rank');
    text(rank, index >= 0 ? String(index + 1) : '+');
    button.querySelector('.visually-hidden').textContent = index >= 0 ? `선호 ${index + 1}순위` : '';
  }
  text(element('selected-rides'), `${selectedRides.length}개 선택`);
  renderButtons();
}

function initChoices() {
  element('ride-choices').replaceChildren(...state.facilities.map(facility => {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'ride-choice';
    button.dataset.facility = facility.facility_id;
    const copy = label('span', '', 'choice-copy');
    copy.append(label('strong', facility.name), label('small', descriptions[facility.facility_id] ?? ''));
    const rank = label('span', '+', 'ride-rank');
    rank.setAttribute('aria-hidden', 'true');
    button.append(copy, rank, label('span', '', 'visually-hidden'));
    button.onclick = () => {
      const id = facility.facility_id;
      selectedRides = selectedRides.includes(id) ? selectedRides.filter(key => key !== id) : [...selectedRides, id];
      message('');
      renderRideSelection();
    };
    return button;
  }));
  element('reward-choices').replaceChildren(...state.rewards.map(reward => {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'reward-choice';
    button.dataset.reward = reward.id;
    const caption = label('span', '', 'reward-caption');
    caption.append(label('strong', reward.name), label('small', reward.category));
    button.append(rewardImage(reward), caption);
    button.onclick = () => {
      selectedReward = reward.id;
      renderRewardSelection();
    };
    return button;
  }));
}

function renderRewardSelection() {
  for (const button of element('reward-choices').children) {
    button.setAttribute('aria-pressed', button.dataset.reward === selectedReward);
  }
  renderButtons();
}

function facilityName(id) {
  return state.facilities.find(facility => facility.facility_id === id)?.name ?? id;
}

function renderStops(node, active) {
  const route = state.itinerary;
  node.replaceChildren(...route.stops.map((stop, index) => {
    const item = label('li', '');
    const order = label('span', String(index + 1), 'stop-number');
    const details = label('div', '');
    const heading = label('div', '', 'stop-heading');
    heading.append(label('strong', facilityName(stop.facility_id)));
    if (active && index === route.index) {
      item.setAttribute('aria-current', 'step');
      heading.append(label('span', '현재 이용', 'current-stop'));
    }
    details.append(heading, label('p',
      active && index < route.index ? '이용 완료' : `이동 ${duration(stop.walk_seconds)} · 예상 대기 ${duration(stop.estimated_wait_seconds)}`));
    item.append(order, details);
    return item;
  }));
}

function renderPreview() {
  const stops = state.itinerary.stops;
  element('alternative-route').hidden = !state.itinerary.can_choose_alternative;
  const totals = [
    ['방문 시설', `${stops.length}곳`],
    ['이동 합계', duration(stops.reduce((total, stop) => total + stop.walk_seconds, 0))],
    ['예상 대기 합계', duration(stops.reduce((total, stop) => total + stop.estimated_wait_seconds, 0))],
  ];
  element('route-totals').replaceChildren(...totals.map(([key, value]) => {
    const item = label('div', '');
    item.append(label('dt', key), label('dd', value));
    return item;
  }));
  renderStops(element('preview-stops'), false);
}

function renderGift(id, caption) {
  const reward = state.rewards.find(item => item.id === state.itinerary.reward_id);
  if (!reward) return;
  const copy = label('div', '');
  copy.append(label('span', caption), label('strong', reward.name));
  element(id).replaceChildren(rewardImage(reward, false), copy);
}

function setRewardBarcodeOpen(open) {
  rewardBarcode.hidden = !open;
  barcodeButton.setAttribute('aria-expanded', String(open));
  barcodeButton.setAttribute('aria-label', open ? '바코드 닫기' : '바코드 보기');
}

function drawRewardBarcode(code) {
  const canvas = element('reward-barcode-image');
  const symbols = `*${code}*`;
  const module = 2;
  const quietZone = 10 * module;
  // 각 문자는 좁은 모듈 여섯 개와 넓은 모듈 세 개로 만들고, 문자 사이에 한 칸을 둔다.
  canvas.width = (13 * symbols.length - 1) * module + 2 * quietZone;
  canvas.height = 112;
  text(element('reward-barcode-value'), code);
  const context = canvas.getContext('2d');
  if (!context) return;
  context.fillStyle = '#fff';
  context.fillRect(0, 0, canvas.width, canvas.height);
  context.fillStyle = '#111';
  let x = quietZone;
  for (const symbol of symbols) {
    const pattern = barcodePatterns[symbol];
    for (let bit = 8; bit >= 0; bit--) {
      const width = pattern & (1 << bit) ? 2 * module : module;
      if (bit % 2 === 0) context.fillRect(x, 0, width, canvas.height);
      x += width;
    }
    x += module;
  }
}

function renderActive() {
  const route = state.itinerary;
  const stop = route.stops[route.index];
  const character = state.character;
  const queue = character.queue_position ? ` · 대기 ${character.queue_position}번째` : '';
  const wait = character.queue_wait_sim_s == null ? '' : ` · 예상 ${minutes(character.queue_wait_sim_s)}분`;
  text(element('active-status'), `${route.index + 1}/${route.stops.length} · ${facilityName(stop.facility_id)} · ${phaseNames[character.phase] ?? '이동 중'}${queue}${wait}`);
  const walking = element('remaining-walk');
  walking.hidden = !Number.isFinite(character.remaining_walk_sim_s);
  if (!walking.hidden) {
    const remaining = Math.ceil(character.remaining_walk_sim_s);
    text(walking, `시설 입구까지 약 ${duration(remaining)} · 시뮬레이션 시간`);
  }
  const routeStep = `${route.id}/${route.index}`;
  if (shownRouteStep !== routeStep) {
    shownRouteStep = routeStep;
    renderStops(element('active-stops'), true);
    renderGift('pending-reward', '완주하면 받을 굿즈');
  }
  if (view && mapHash !== state.context.map_hash) {
    mapError('지도 설정이 바뀌었어요. 페이지를 다시 열어 주세요.');
  } else if (!view || mapScene.hidden) void connectMap();
  else renderMap();
}

function showStage(next, moveFocus = true) {
  const changed = stage !== next;
  stage = next;
  for (const id of stageIds) element(id).hidden = id !== next;
  text(element('last-step-label'), next === 'active' ? '코스 진행' : next === 'completed' ? '코스 완주' : '마스코트 굿즈');
  const indicator = next === 'active' || next === 'completed' ? 'rewards' : next;
  for (const item of document.querySelectorAll('.steps li')) {
    if (item.dataset.step === indicator) item.setAttribute('aria-current', 'step');
    else item.removeAttribute('aria-current');
  }
  if (next === 'select') renderRideSelection();
  if (next === 'preview') renderPreview();
  if (next === 'rewards') renderRewardSelection();
  if (next === 'active') renderActive();
  if (next === 'completed') {
    const finished = state.itinerary.phase === 'finished';
    const canContinue = state.itinerary.can_continue === true;
    text(element('completed-title'), finished ? '이용을 마쳤어요' : '코스를 모두 마쳤어요!');
    text(element('completed-message'), finished ? '기념품 숍에서 바코드를 사용해보세요.' : '선택한 굿즈의 시연용 보상을 획득했어요.');
    barcodeButton.hidden = !finished || state.itinerary.reward_status !== 'earned';
    if (barcodeButton.hidden) setRewardBarcodeOpen(false);
    for (const id of ['continue-question', 'continue-visit', 'end-visit']) element(id).hidden = !canContinue;
    element('restart-route').hidden = canContinue;
    renderGift('earned-reward', '획득한 굿즈');
  }
  if (changed && moveFocus) {
    window.scrollTo(0, 0);
    element(`${next}-title`).focus({preventScroll: true});
  }
}

function updateState(data, initializing = false) {
  const previous = state?.itinerary;
  state = data;
  const route = state.itinerary;
  if (!route) {
    if (previous || initializing) {
      selectedRides = [];
      selectedReward = null;
    }
    showStage('select', !initializing);
  } else if (route.phase === 'offered') {
    selectedRides = [...route.preferred];
    if (previous?.id !== route.id) selectedReward = null;
    showStage(previous?.id === route.id && stage === 'rewards' ? 'rewards' : 'preview', !initializing);
  } else {
    if (route.phase !== 'active' && dialog.open) dialog.close();
    showStage(route.phase === 'active' ? 'active' : 'completed', !initializing);
  }
}

function renderMap() {
  if (stage !== 'active' || mapHash !== state.context.map_hash) return;
  const {character, time_scale: timeScale} = state;
  view.setCharacters([character], undefined, {sim_time_s: character.position_sim_time_s, time_scale: timeScale});
  view.showCharacterRoute(character.route_preview?.route ?? null);
  if (followedCharacter !== character.character_id) {
    followedCharacter = character.character_id;
    view.followCharacter(followedCharacter);
  } else {
    view.render();
  }
}

function mapError(value) {
  mapScene.hidden = true;
  mapStatus.hidden = false;
  text(mapStatus, value);
  mapStatus.dataset.failed = 'true';
}

async function connectMap() {
  if (mapLoading || mapStatus.dataset.failed) return;
  mapLoading = true;
  try {
    if (!view) {
      const [{MagicIslandMap}, response] = await Promise.all([import('./map3d.js'), fetch('/api/meta', {
        signal: AbortSignal.timeout(10000),
      })]);
      if (!response.ok) throw new Error();
      const {map, hashes} = await response.json();
      if (stage !== 'active' || !state) return;
      mapHash = hashes.map;
      if (mapHash !== state.context.map_hash) {
        mapError('지도 설정이 바뀌었어요. 페이지를 다시 열어 주세요.');
        return;
      }
      mapScene.hidden = false;
      view = new MagicIslandMap(mapScene, map, undefined, {keepCharacterCentered: true});
      if (mapStatus.dataset.failed) return;
    }
    mapStatus.hidden = true;
    renderMap();
  } catch {
    mapError('3D 지도를 불러오지 못했어요.');
  } finally {
    mapLoading = false;
  }
}

mapScene.addEventListener('map-error', event => mapError(event.detail));

function disconnect(error) {
  generation++;
  state = null;
  stage = null;
  if (dialog.open) dialog.close();
  element('journey').hidden = true;
  element('connection').hidden = false;
  text(element('connection-status'), error.message);
}

async function act(action, body, done) {
  if (busy) return;
  busy = true;
  generation++;
  message('');
  renderButtons();
  try {
    const data = await request(`itinerary/${action}`, 'POST', body);
    updateState(data);
    done?.();
  } catch (error) {
    if (missingSession.includes(error.code)) disconnect(error);
    else {
      message(error.message);
      element('journey-message').scrollIntoView({block: 'nearest'});
    }
  } finally {
    busy = false;
    renderButtons();
  }
}

async function connect() {
  const started = performance.now();
  const delay = Number(getComputedStyle(splash).getPropertyValue('--splash-duration-ms'));
  element('app').hidden = true;
  splash.hidden = false;
  try {
    await request('session', 'POST', {sign_id: signId});
    const data = await request('itinerary');
    state = data;
    initChoices();
    message('');
    element('connection').hidden = true;
    element('journey').hidden = false;
    updateState(data, true);
  } catch (error) {
    disconnect(error);
  }
  await new Promise(resolve => setTimeout(resolve, Math.max(0, delay - (performance.now() - started))));
  splash.hidden = true;
  element('app').hidden = false;
  if (stage === 'active') view?.resize();
}

element('retry').onclick = connect;
element('plan-route').onclick = () => act('plan', {facility_ids: selectedRides});
element('alternative-route').onclick = () => act('alternative', {route_id: state.itinerary.id}, () => {
  window.scrollTo(0, 0);
  element('preview-title').focus({preventScroll: true});
});
element('choose-reward').onclick = () => showStage('rewards');
element('back-to-preview').onclick = () => showStage('preview');
element('start-route').onclick = () => act('start', {route_id: state.itinerary.id, reward_id: selectedReward});
element('continue-visit').onclick = () => act('continue', {route_id: state.itinerary.id});
element('end-visit').onclick = () => act('end', {route_id: state.itinerary.id}, () => element('completed-title').focus());
element('restart-route').onclick = () => act('reset', {route_id: state.itinerary.id});
barcodeButton.onclick = () => {
  if (barcodeButton.hidden) return;
  const open = rewardBarcode.hidden;
  if (open) drawRewardBarcode(`DEMO-${state.itinerary.id.slice(-6).toUpperCase()}`);
  setRewardBarcodeOpen(open);
};
for (const button of document.querySelectorAll('.cancel-route')) {
  button.onclick = () => {
    cancelFrom = stage;
    dialog.showModal();
  };
}
element('keep-route').onclick = () => dialog.close();
element('confirm-cancel').onclick = () => {
  const route = state?.itinerary;
  dialog.close();
  if (route && stage === cancelFrom) {
    void act('cancel', {route_id: route.id}, () => message('코스가 취소됐어요. 취소한 코스의 굿즈 보상은 지급되지 않아요.'));
  }
};

void connect();
poll(async () => {
  if (!state || busy || element('app').hidden) return null;
  const current = generation;
  try {
    const data = await request('itinerary');
    return current === generation ? data : null;
  } catch (error) {
    if (current === generation) throw error;
    return null;
  }
}, data => {
  if (!data) return;
  if (!sameWorld(data.context, state.context) || data.session.session_id !== state.session.session_id) {
    disconnect(new Error('시연이 다시 시작됐어요. 새 코스로 연결해 주세요.'));
    return;
  }
  if (notice === '연결이 지연돼요. 잠시 뒤 자동으로 다시 확인합니다.') message('');
  if (data.itinerary?.id !== state.itinerary?.id || data.itinerary?.phase !== state.itinerary?.phase || stage === 'active') {
    updateState(data);
  }
}, error => {
  if (missingSession.includes(error.code)) disconnect(error);
  else message('연결이 지연돼요. 잠시 뒤 자동으로 다시 확인합니다.');
}, 700);
