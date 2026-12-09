export const characterPhase = {
  awaiting_preferences: '선호 입력 대기',
  ready: '출발 전 대기 중',
  moving: '시설 입구로 이동 중',
  waiting_at_entrance: '입구에서 줄 합류 대기 중',
  queued: '대기열에 합류함',
  boarding: '탑승 중',
  riding: '시설 이용 중',
  unloading: '하차 중',
  completed: '하차 완료',
};

export function characterProgress({queue_position, vehicle_id}) {
  if (queue_position != null) return `대기 순서 ${queue_position}번째`;
  return vehicle_id != null ? `차량 ${vehicle_id}번` : '';
}

export function sameWorld(left, right) {
  return left.scenario_id === right.scenario_id && left.run_id === right.run_id &&
    left.map_hash === right.map_hash && left.timeline_epoch === right.timeline_epoch;
}

function poseAt(before, after, start, end, time) {
  const {point: [x, z], state, visitor_id: id, aboard, exit_path: exitPath, exit_at_sim_s: exitAt} = before;
  const stationary = {id, x, z, state, aboard, dx: 0, dz: 0};
  if (time >= (after?.hidden_at ?? before.hidden_at ?? Infinity)) return null;
  let target = after?.point;
  if (after?.aboard && !aboard && after.hidden_at === undefined) return stationary;
  if (!after && end !== undefined && Number.isFinite(exitAt) && exitPath?.length) {
    // 다음 상태에서 빠진 방문객은 서버가 지정한 경계 좌표와 퇴장 시각까지 그린다.
    if (time >= exitAt) return null;
    target = exitPath.at(-1);
    end = exitAt;
  }
  if (!target) return stationary;
  const boardingArrival = after?.state === 'at_boarding_point' ? after.walk_trail?.at(-1)?.[0] : undefined;
  if (boardingArrival !== undefined && time >= boardingArrival) return null;
  const joinsQueue = (state === 'walking_to_queue' || state === 'approaching_queue_gate') &&
    time >= (after?.queue_entry_at_sim_s ?? Infinity);
  let from = [start, x, z];
  if (aboard) {
    const departure = after?.walk_trail?.[0];
    if (!departure || time < departure[0]) return stationary;
    from = departure;
  }
  let to = [end, ...target];
  for (const waypoint of after?.walk_trail ?? []) {
    if (waypoint[0] >= time) {
      to = waypoint;
      break;
    }
    if (waypoint[0] >= from[0]) from = waypoint;
  }
  const [dx, dz] = [to[1] - from[1], to[2] - from[2]];
  const span = to[0] - from[0];
  const progress = span > 0 ? Math.min(1, Math.max(0, (time - from[0]) / span)) : 0;
  return {id, x: from[1] + progress * dx, z: from[2] + progress * dz,
    state: joinsQueue ? 'joining_queue' : state, aboard: false, dx, dz};
}

export class VisitorTimeline {
  constructor({bufferMs = 500, adaptivePlayback = false} = {}) {
    this.frames = [];
    this.bufferMs = bufferMs;
    this.adaptivePlayback = adaptivePlayback;
  }

  clear() {
    this.frames.length = 0;
    this.playback = undefined;
  }

  push(visitors, {sim_time_s: time, time_scale: scale}, received) {
    const previous = this.frames.at(-1);
    if (previous && previous.scale === scale && previous.time === time) return;
    if (!previous || time < previous.time || scale !== previous.scale ||
        (time - previous.time) / scale > Math.max(1.2, this.bufferMs / 1000 + .5)) {
      this.clear();
      this.anchor = {time, received};
    }
    this.frames.push({time, scale, visitors: new Map(visitors.map(visitor => [visitor.visitor_id, visitor]))});
  }

  sample(now, sharedTime) {
    if (!this.frames.length) return {people: [], pending: false};
    if (sharedTime !== undefined && sharedTime < this.frames[0].time) return {people: [], pending: true};
    const latest = this.frames.at(-1);
    // 받은 엔진 상태를 완충한 뒤 보행 경유점을 따라 움직인다.
    let time = Math.min(latest.time, sharedTime ?? (this.anchor.time +
      Math.max(0, now - this.anchor.received - this.bufferMs) * latest.scale / 1000));
    if (this.adaptivePlayback && sharedTime === undefined) {
      const previous = this.playback;
      if (previous) {
        // 남은 좌표가 적으면 천천히 이어 가고 새 좌표를 받으면 점진적으로 따라잡는다.
        const lead = (latest.time - previous.time) / latest.scale;
        const rate = Math.min(1.08, Math.max(.1, lead / .5));
        const elapsed = Math.max(0, now - previous.now);
        const step = previous.time === previous.latestTime ? Math.min(elapsed, 34) : elapsed;
        time = Math.max(previous.time, Math.min(time, previous.time + step * latest.scale * rate / 1000));
      }
      this.playback = {time, now, latestTime: latest.time};
    }
    while (this.frames.length > 1 && this.frames[1].time <= time) this.frames.shift();
    const [before, after] = this.frames;
    const people = [];
    for (const [id, person] of before.visitors) {
      if (!person.point || person.state === 'at_boarding_point') continue;
      const pose = poseAt(person, after?.visitors.get(id), before.time, after?.time, time);
      if (pose) people.push(pose);
    }
    return {people, pending: time < latest.time, time};
  }
}

export function estimatedWaitMinutes(seconds) {
  return Math.ceil(seconds / 60);
}

export function estimatedWaitLabel(seconds) {
  return Number.isFinite(seconds) ? `약 ${estimatedWaitMinutes(seconds)}분` : '—';
}

export function queueWaitingCount(queue) {
  return queue.waiting_count ?? queue.queued_count;
}

export function facilityMetrics(snapshot, id) {
  const ride = snapshot?.rides[id];
  const queue = snapshot?.background.queues[id];
  if (!ride || !queue) return null;
  const running = ride.vehicles.filter(vehicle => vehicle.state === 'running').length;
  return {
    status: running ? `코스 운행 ${running}대` : '코스 운행 차량 없음',
    runningVehicles: running,
    dispatches: `${ride.dispatch_count}회`,
    queue: `${queueWaitingCount(queue)}명`,
    approaching: Number.isInteger(queue.approaching_count) ? `${queue.approaching_count}명` : '—',
    'estimated-wait': estimatedWaitLabel(queue.estimated_wait_sim_s),
    passengers: `${ride.riding_people}명`,
  };
}

// 한 번에 하나의 요청만 실행한다. 백그라운드 탭은 다시 보일 때 최신 상태를 받는다.
export async function poll(read, apply, onError, delay) {
  for (;;) {
    if (!document.hidden) {
      try {
        await apply(await read());
      } catch (error) {
        onError(error);
      }
    }
    await new Promise(resolve => setTimeout(resolve, typeof delay === 'function' ? delay() : delay));
  }
}
