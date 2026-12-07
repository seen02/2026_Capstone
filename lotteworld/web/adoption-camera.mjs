import {poll} from './live-state.mjs';

const VIEW_URL = '/api/adoption/view';
const SEND_INTERVAL = 75;
const POLL_INTERVAL = 100;

export function linkAdoptionCamera(host, view, showFacility, showStatus, canSync) {
  let facility = null;
  let instance;
  let revision = -1;
  let dragging = false;
  let pending;
  let sending = false;
  let timer;
  let sendAfter = 0;

  function acknowledge(remote) {
    instance = remote.instance;
    revision = remote.revision;
  }

  function schedule() {
    if (!pending || sending || timer !== undefined) return;
    timer = setTimeout(send, Math.max(0, sendAfter - performance.now()));
  }

  async function send() {
    timer = undefined;
    const outgoing = pending;
    pending = undefined;
    sending = true;
    sendAfter = performance.now() + SEND_INTERVAL;
    try {
      const response = await fetch(VIEW_URL, {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify(outgoing),
        signal: AbortSignal.timeout(3000),
      });
      if (!response.ok) throw new Error();
      acknowledge(await response.json());
      showStatus('');
    } catch {
      pending ??= outgoing;
      sendAfter = performance.now() + 600;
      showStatus('지도 연동을 다시 연결하는 중입니다.');
    } finally {
      sending = false;
      schedule();
    }
  }

  function publish() {
    if (!canSync()) return;
    pending = {facility_id: facility, camera: view.cameraPose()};
    schedule();
  }

  function select(id, {top = false, focus = true} = {}) {
    facility = id;
    showFacility(id);
    if (focus && id) view.focusAdoption(id);
    else if (focus) {
      view.home(top, true);
      view.applyCameraPose(view.cameraPose());
    }
    publish();
  }

  function zoom(factor) {
    view.zoom(factor);
    publish();
  }

  host.addEventListener('map-camera-start', () => { dragging = true; });
  host.addEventListener('map-camera-input', publish);
  host.addEventListener('map-camera-end', () => { dragging = false; });

  void poll(async () => {
    const response = await fetch(VIEW_URL, {signal: AbortSignal.timeout(3000)});
    if (!response.ok) throw new Error();
    return response.json();
  }, remote => {
    if (!canSync() || dragging || pending || sending || (remote.instance === instance && remote.revision <= revision)) return;
    acknowledge(remote);
    facility = remote.facility_id;
    showFacility(facility);
    if (remote.camera) view.applyCameraPose(remote.camera);
    showStatus('');
  }, () => {}, POLL_INTERVAL);

  return {select, zoom};
}
