import {estimatedWaitLabel, facilityMetrics, queueWaitingCount} from './live-state.mjs';
import {createVisitorFlowChart} from './operator-visuals.js';

const get = id => document.getElementById(`operator-${id}`);
const facilities = new Map();
const signposts = new Map();
const signDemoFacilities = new Set(['comet-express', 'gyro-drop', 'gyro-spin']);
const signDemoWindows = new Map();
const signDemoButton = get('open-sign-demo');
const signDemoStatus = get('sign-demo-status');
const signVideo = get('sign-video');
const signVideoStatus = get('sign-video-status');
const signCamera = get('sign-camera');
const signPreview = get('sign-preview');
const cameraCanvas = signCamera.getContext('2d');
const renderTraffic = createVisitorFlowChart(get('traffic-chart'), get('traffic-empty'));
const detailFields = ['status', 'dispatches', 'queue', 'approaching', 'estimated-wait', 'passengers'];
const vehicleStates = {
  available: '출발 대기', boarding: '승차 중', ready: '출발 준비',
  running: '코스 운행', waiting_for_station: '승강장 대기', unloading: '하차 중',
};
let selectedId;
let selectedSignId;
let snapshot;
let operatorActive = false;
let operatorReady = false;
let cameraConnection;

signDemoButton.addEventListener('click', () => {
  if (!signDemoFacilities.has(selectedId)) return;
  let signDemoWindow = signDemoWindows.get(selectedId);
  if (!signDemoWindow || signDemoWindow.closed) {
    signDemoWindow = window.open(`/sign-demo/${selectedId}`, '_blank', 'popup,width=800,height=480');
    if (signDemoWindow) {
      signDemoWindow.opener = null;
      signDemoWindows.set(selectedId, signDemoWindow);
    }
  } else {
    signDemoWindow.focus();
  }
  signDemoStatus.textContent = signDemoWindow ? '' : '팝업을 허용한 뒤 표지판 안내를 다시 열어 주세요.';
});

export function initializeOperator(map, signs) {
  const positions = get('facility-positions');
  // 성에서 다리를 향하는 정면 축을 기준으로, 다리에서 성을 보는 화면 좌표를 구한다.
  const [frontX, frontZ] = map.geometry.castle_forward;
  const project = ([x, z]) => ({
    depth: x * frontX + z * frontZ,
    screenX: x * frontZ - z * frontX,
  });
  const farToNear = map.facilities.map(({id, name, label_anchor}) => ({id, name, ...project(label_anchor)}))
    .sort((a, b) => a.depth - b.depth);
  const facilityRows = [];
  for (let index = 0; index < farToNear.length; index += 2) {
    const row = farToNear.slice(index, index + 2).sort((a, b) => a.screenX - b.screenX);
    facilityRows.push(row);
  }
  for (const {id, name} of facilityRows.flat()) {
    const marker = document.createElement('button');
    const markerName = document.createElement('span');
    const markerQueue = document.createElement('span');
    const markerCount = document.createElement('span');
    const markerCongestion = document.createElement('span');
    marker.type = 'button';
    marker.className = 'operator-map-marker';
    marker.setAttribute('aria-label', `${name} 선택`);
    marker.setAttribute('aria-controls', 'operator-detail');
    markerName.className = 'operator-map-name';
    markerName.textContent = name;
    markerQueue.className = 'operator-map-queue';
    markerQueue.hidden = true;
    markerCount.className = 'operator-map-count';
    markerCongestion.className = 'operator-congestion-label';
    markerCongestion.textContent = '혼잡';
    markerQueue.append(markerCongestion, markerCount);
    marker.append(markerName, markerQueue);
    marker.onclick = () => selectFacility(id);
    positions.append(marker);
    facilities.set(id, {name, marker, markerQueue, markerCount});
  }
  selectFacility(map.facilities[0]?.id);

  const rowsByAnchor = new Map();
  const projectedSigns = signs.map(sign => ({sign, ...project(sign.position.point)})).sort((a, b) => a.screenX - b.screenX);
  for (const {sign, depth} of projectedSigns) {
    // 고정된 시설 행 사이에서 안내판의 앞뒤 위치를 표시한다.
    const nextRow = facilityRows.find(row => depth < row.reduce((sum, facility) => sum + facility.depth, 0) / row.length);
    const anchor = facilities.get(nextRow?.[0].id)?.marker ?? null;
    let row = rowsByAnchor.get(anchor);
    if (!row) {
      row = document.createElement('div');
      row.className = 'operator-map-signs';
      positions.insertBefore(row, anchor);
      rowsByAnchor.set(anchor, row);
    }
    const marker = document.createElement('button');
    const icon = document.createElement('span');
    marker.type = 'button';
    marker.className = 'operator-sign-marker';
    marker.dataset.signId = sign.sign_id;
    marker.setAttribute('aria-controls', 'signs');
    icon.className = 'operator-sign-icon';
    icon.setAttribute('aria-hidden', 'true');
    marker.append(icon, sign.name);
    marker.onclick = () => selectSign(sign.sign_id);
    row.append(marker);
    const names = sign.facility_ids.map(id => facilities.get(id)?.name).filter(Boolean);
    signposts.set(sign.sign_id, {
      marker, name: sign.name, destinations: names.join(' · '), videoUrl: sign.video_url, cameraUrl: sign.camera_url,
    });
  }
  operatorReady = true;
  selectSign(signs[0]?.sign_id);
}

function selectSign(id) {
  if (id && id === selectedSignId) return;
  selectedSignId = id;
  const sign = signposts.get(id);
  for (const [signId, {marker}] of signposts) {
    marker.setAttribute('aria-pressed', String(signId === id));
  }
  get('sign-name').hidden = !sign;
  get('sign-name').textContent = sign?.name ?? '';
  get('sign-detail').hidden = !sign?.destinations;
  get('sign-facilities').textContent = sign?.destinations ?? '';

  const url = sign?.cameraUrl ? null : sign?.videoUrl;
  signVideo.hidden = !url;
  if (url) {
    signVideo.setAttribute('aria-label', `${sign.name} 현장 영상`);
    signVideo.src = url;
  } else if (signVideo.hasAttribute('src')) {
    signVideo.removeAttribute('src');
    signVideo.load();
  }
  updateSignCamera();
}

signVideo.addEventListener('error', () => {
  if (!signVideo.error || !signVideo.hasAttribute('src')) return;
  signVideo.hidden = true;
  showSignPreview('영상을 불러오지 못했습니다');
});

export function setOperatorActive(active) {
  if (operatorActive === active) return;
  operatorActive = active;
  updateSignCamera();
}

document.addEventListener('visibilitychange', updateSignCamera);

function updateSignCamera() {
  if (!operatorReady) return;
  cameraConnection?.abort();
  cameraConnection = null;
  signCamera.hidden = true;
  const sign = signposts.get(selectedSignId);
  if (sign?.videoUrl && !sign.cameraUrl && !signVideo.error) {
    signPreview.hidden = true;
    signVideoStatus.hidden = true;
    return;
  }
  if (!sign?.cameraUrl) {
    showSignPreview(!sign ? '등록된 안내판이 없습니다'
      : sign.videoUrl ? '영상을 불러오지 못했습니다' : '연결된 영상이 없습니다');
    return;
  }
  showSignPreview('안내판 영상을 연결하는 중입니다');
  if (!operatorActive || document.hidden) return;
  signCamera.setAttribute('aria-label', `${sign.name} 영상과 사람 감지 박스`);
  cameraConnection = new AbortController();
  void pollSignCamera(sign.cameraUrl, cameraConnection.signal);
}

async function pollSignCamera(url, signal) {
  try {
    const response = await fetch(url, {signal: AbortSignal.any([signal, AbortSignal.timeout(3000)])});
    if (!response.ok) {
      const {error} = await response.json();
      if (typeof error === 'string') {
        if (!signal.aborted) showSignPreview(error);
        return;
      }
      throw new Error();
    }
    const frame = await createImageBitmap(await response.blob());
    try {
      if (signal.aborted) return;
      if (signCamera.width !== frame.width) signCamera.width = frame.width;
      if (signCamera.height !== frame.height) signCamera.height = frame.height;
      cameraCanvas.drawImage(frame, 0, 0);
      signPreview.hidden = true;
      signCamera.hidden = false;
      signVideoStatus.hidden = true;
    } finally {
      frame.close();
    }
  } catch {
    if (!signal.aborted) showSignPreview('안내판 영상에 연결할 수 없습니다');
  } finally {
    if (!signal.aborted) {
      const delay = signCamera.hidden ? 500 : 100;
      setTimeout(() => { if (!signal.aborted) void pollSignCamera(url, signal); }, delay);
    }
  }
}

function showSignPreview(message) {
  signCamera.hidden = true;
  signPreview.hidden = false;
  signVideoStatus.classList.add('visually-hidden');
  if (signVideoStatus.textContent !== message) signVideoStatus.textContent = message;
  signVideoStatus.hidden = false;
}

function selectFacility(id) {
  const detail = get('detail');
  if (selectedId !== id) detail.scrollTop = 0;
  selectedId = id;
  detail.dataset.facilityId = id ?? '';
  for (const [facilityId, {marker}] of facilities) {
    marker.setAttribute('aria-pressed', String(facilityId === id));
  }
  get('detail-title').textContent = facilities.get(id)?.name ?? '시설 상세';
  signDemoButton.hidden = !signDemoFacilities.has(id);
  signDemoStatus.textContent = '';
  renderFacility();
}

function renderFacility() {
  const metrics = facilityMetrics(snapshot, selectedId);
  const vehicles = snapshot?.rides[selectedId]?.vehicles ?? [];
  if (metrics && vehicles.length) {
    metrics.status = vehicles.length === 1
      ? vehicleStates[vehicles[0].state] ?? metrics.status
      : `코스 운행 ${metrics.runningVehicles}대`;
  }
  for (const field of detailFields) get(`ride-${field}`).textContent = metrics?.[field] ?? '—';
  const showVehicleList = vehicles.length > 1;
  get('vehicle-details').hidden = !showVehicleList;
  const list = get('ride-vehicles');
  const rows = (showVehicleList ? vehicles : []).map(vehicle => {
    const number = `${vehicle.vehicle_id}번`;
    const state = vehicleStates[vehicle.state];
    const place = vehicle.station_slot !== null ? `승강장 ${vehicle.station_slot}`
      : vehicle.course_section !== null ? `코스 구간 ${vehicle.course_section}` : '';
    return {number, state, place};
  });
  if (list.textContent !== rows.map(({number, state, place}) => `${number} ${state} ${place}`).join('')) {
    list.replaceChildren(...rows.map(({number, state, place}) => {
      const row = document.createElement('li');
      const label = Object.assign(document.createElement('span'), {className: 'operator-vehicle-number', textContent: number});
      const value = Object.assign(document.createElement('span'), {className: 'operator-vehicle-state', textContent: state});
      const location = Object.assign(document.createElement('span'), {className: 'operator-vehicle-place', textContent: place});
      row.append(label, ' ', value, ' ', location);
      return row;
    }));
  }
}

function isCongested(queue) {
  return queue.full ?? (queue.capacity > 0 && queue.reserved_count >= queue.capacity);
}

export function renderOperator(value) {
  snapshot = value;
  const background = snapshot?.background;
  renderTraffic(background?.visitor_flow ?? [], snapshot?.run_id);
  let waiting = 0;
  let busy = 0;
  let longest;
  for (const [id, {name, marker, markerQueue, markerCount}] of facilities) {
    const queue = background?.queues[id];
    markerQueue.hidden = !queue;
    if (!queue) {
      markerCount.textContent = '';
      delete marker.dataset.load;
      marker.removeAttribute('aria-description');
      continue;
    }
    const congested = isCongested(queue);
    const count = queueWaitingCount(queue);
    waiting += count;
    busy += Number(congested);
    const seconds = queue.estimated_wait_sim_s;
    if (Number.isFinite(seconds) && (!longest || seconds > longest.seconds)) longest = {name, seconds};
    marker.dataset.load = congested ? 'congested' : 'normal';
    const queueText = `${count}명`;
    if (markerCount.textContent !== queueText) markerCount.textContent = queueText;
    marker.setAttribute('aria-description', `대기 ${queueText}, ${congested ? '혼잡' : '여유'}`);
  }
  get('present').textContent = background ? `${background.present_people.toLocaleString('ko-KR')}명` : '—';
  get('waiting').textContent = background ? `${waiting.toLocaleString('ko-KR')}명` : '—';
  get('busy').textContent = background ? `${busy}곳` : '—';
  get('longest-wait').textContent = estimatedWaitLabel(longest?.seconds);
  get('longest-facility').textContent = longest?.name ?? '';
  get('longest-facility').title = longest?.name ?? '';
  get('longest-facility').hidden = !longest;
  renderFacility();
}
