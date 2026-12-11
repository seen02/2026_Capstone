"""공통 시계와 입장 순번별 선호를 사용하고 입퇴장은 독립적으로 처리하는 두 시나리오."""
from bisect import bisect_right, insort
from collections import Counter, deque
from dataclasses import dataclass
from functools import lru_cache
from math import dist, floor
from random import Random
from threading import Lock, RLock
from time import time
from uuid import uuid4

from .background import BackgroundRun, Motion, Visitor
from .crowd_positions import COMPACT_STATES, CrowdPositions
from .crowd_control import FacilityLoad, QueueForecast, choose_order, reward_dispersion_score
from .crowd_simulation import ADOPTION_ACCEPTANCE_FRACTION, ADOPTION_HOTSPOT, make_guests
from .scenario import DEFAULT_COMPARISON_MAX_STAY_SIM_S
from .visitor_routes import Path, PUBLIC_WALK_VARIANTS, WALK_M_PER_S


WARMUP_SECONDS = 24 * 60
# 기본 시드에서 혜성특급에 과도하게 몰리기 전인 공통 시연 시각.
PRESENTATION_START_SECONDS = 56 * 60
INITIAL_ADMISSION_SECONDS = .65
REFILL_ADMISSION_SECONDS = 1.5
FRAME_REAL_SECONDS = .4
HEATMAP_MAX_PEOPLE = 85
STROLL_CLEARANCE_M = 25
RIDE_VISIT_COUNTS = (2, 2, 3, 3, 3, 3, 3, 4, 5, 6)
TREND_WINDOW_SECONDS = 300
TREND_SAMPLE_SECONDS = 15
SUBSTITUTION_ACCEPTANCE = .60
ALTERNATIVE_MAX_WAIT_SECONDS = 6 * 60
ALTERNATIVE_MAX_QUEUE_FRACTION = .8
MAX_SIMULTANEOUS_QUEUE_RETURNS = 8


@dataclass
class ComparisonVisitor(Visitor):
    max_stay_at_sim_s: float | None = None
    remaining: tuple[str, ...] = ()
    accepted: bool = False
    accepts_alternative: bool = False
    used_alternative: bool = False
    wait_started: float = 0
    total_wait: float = 0
    walk_number: int = 0
    queue_return_number: int = 0
    finished: bool = False

    def snapshot(self, now, trail_sim_s=0):
        result = super().snapshot(now, trail_sim_s)
        if self.phase == 'walking_to_queue' and not self.finished and self.facility_id is None:
            result['state'] = 'walking_into_park'
        result['max_stay_at_sim_s'] = self.max_stay_at_sim_s
        return result


class ComparisonRun(BackgroundRun):
    def __init__(self, config, routes, clock, options, percent, promenades):
        self.next_admission = 0.0
        self.admission_random = Random(config['seed'])
        self.guest_pool = iter(())
        super().__init__({**config, 'initial_people': 0}, routes, clock=clock, **options)
        self.max_stay_sim_s = config.get('comparison_max_stay_sim_s', DEFAULT_COMPARISON_MAX_STAY_SIM_S)
        self.percent = percent
        self.promenades = promenades
        self.substitution_random = Random(config['seed'] + 6)
        self.reward_substitutions = Counter()
        self.interested = {key: {} for key in self.queues}
        self.returning_to_queue = {key: {} for key in self.queues}
        self.completed_courses = 0
        self.total_course_wait = 0.0
        self.bridge_exit_slots = [[] for _ in range(routes.bridge_lane_count)]
        self.crowd_positions = CrowdPositions(routes, self.time_scale)
        self.gates = {key: queue.paths.queue.points[1] for key, queue in self.queues.items()}
        busy_points = [routes.nodes[routes.bridge_landing], *(queue.paths.queue.points[2] for queue in self.queues.values())]
        public_nodes = tuple(node for node in routes.land_nodes if node != routes.bridge_landing)
        self.stroll_nodes = tuple(node for node in public_nodes
                                  if all(dist(routes.nodes[node], point) >= STROLL_CLEARANCE_M for point in busy_points))
        if not self.stroll_nodes:
            self.stroll_nodes = public_nodes or (routes.bridge_landing,)
        self.loads = {key: FacilityLoad(queue.capacity, self.queue_times[key][1] / self.rides[key].seats,
                                        self.rides[key].settings['ride_seconds'] + queue.paths.unloading.length / WALK_M_PER_S,
                                        0)
                      for key, queue in self.queues.items()}

    def _schedule_admission(self, now):
        # 같은 시각에 여러 명이 나가도 다음 입장 한 건만 예약해 다리에서의 간격을 지킨다.
        if not self.admission_pending and len(self.visitors) < self.target:
            self.admission_pending = True
            self._schedule(max(now, self.next_admission), self._admit, priority=2)

    def _admit(self, now):
        # 실행별로 같은 난수열을 소비해 입장 시각이 달라도 같은 순번의 초기 조건을 맞춘다.
        rng = self.admission_random
        guest = next(self.guest_pool, None)
        if guest is None:
            self.guest_pool = iter(make_guests(rng.randrange(1 << 30), 256, self.facility_ids,
                                               visit_counts=RIDE_VISIT_COUNTS, diverse_followups=True))
            guest = next(self.guest_pool)
        scenic = rng.random() < .14
        stay = rng.uniform(*(660, 1260) if scenic else (1560, 2580))
        self.admit(now, guest, stay, rng.uniform(1.15, 1.65), rng.randrange(PUBLIC_WALK_VARIANTS), scenic)
        interval = INITIAL_ADMISSION_SECONDS if self.entered_total < self.target else REFILL_ADMISSION_SECONDS
        self.next_admission = now + max(interval, self.routes.bridge_headway_s / self.routes.bridge_lane_count)
        self.admission_pending = False
        self._schedule_admission(now)

    def admit(self, now, guest, stay, speed, lane, scenic):
        self.entered_total += 1
        accepted = bool(self.percent and not scenic and guest.opt_in < ADOPTION_ACCEPTANCE_FRACTION)
        accepts_alternative = accepted and self.substitution_random.random() < SUBSTITUTION_ACCEPTANCE
        visitor = ComparisonVisitor(self.entered_total, now, now + min(stay, self.max_stay_sim_s),
                                    max_stay_at_sim_s=now + self.max_stay_sim_s,
                                    walking_variant=lane, public_speed_m_s=speed,
                                    remaining=() if scenic else guest.preferred,
                                    accepted=accepted, accepts_alternative=accepts_alternative)
        self.visitors[visitor.visitor_id] = visitor
        self._schedule(visitor.max_stay_at_sim_s, self._expire_stay, visitor.visitor_id, priority=-1)
        # 같은 속도로 차선을 번갈아 사용해 각 차선에서 앞사람 간격을 유지한다.
        path = self.routes.bridge_crossing(visitor.visitor_id - 1, entering=True)
        self._walk(now, visitor, 'walking_to_queue', path, self._seek_queue, path.points[-1], speed=WALK_M_PER_S)

    def _seek_queue(self, now, visitor, source):
        if not visitor.remaining and visitor.completed_rides:
            self.completed_courses += 1
            self.total_course_wait += visitor.total_wait
        if visitor.expired:
            self._start_exit(now, visitor, source)
            return
        if not visitor.remaining:
            visitor.finished = True
            # 이용을 마친 사람을 시설 입구에 모으지 않고 공용 광장에 나누어 배정한다.
            anchor = self.stroll_nodes[(visitor.visitor_id - 1) % len(self.stroll_nodes)]
            visitor.facility_id = None
            path = self._public_path(visitor, source, anchor)
            self._walk(now, visitor, 'walking_to_queue', path, self._stroll, anchor)
            return

        # 실제 합류할 자리가 없는 시설끼리만 예상 대기를 비교한다.
        crowded = max((key for key in visitor.remaining if not self._has_queue_space(key)),
                      key=self._projected_wait, default=None)
        alternative = self._reward_alternative(visitor, crowded)
        if alternative:
            visitor.remaining = tuple(key for key in visitor.remaining if key != crowded)
            path = self._public_path(visitor, source, self.gates[alternative])
            self._go_to_alternative(now, visitor, alternative, path)
            return
        if visitor.accepted and len(visitor.remaining) > 1:
            forecast = {}
            for key in visitor.remaining:
                load = self.loads[key]
                forecast[key] = QueueForecast(FacilityLoad(load.capacity, load.seconds_per_guest, load.visit_seconds,
                                                           self._demand(key)))
            paths = self._travel(source, visitor.remaining)
            route = choose_order(visitor.remaining, paths, forecast, score_course=reward_dispersion_score)
            if route:
                visitor.remaining = tuple(stop.facility_id for stop in route)
        target, *remaining = visitor.remaining
        visitor.remaining = tuple(remaining)
        self._walk_to_queue(now, visitor, target, self._public_path(visitor, source, self.gates[target]), 0)

    def _projected_wait(self, key):
        return self._demand(key) * self.loads[key].seconds_per_guest

    def _reward_alternative(self, visitor, crowded):
        if not visitor.accepts_alternative or visitor.used_alternative or crowded not in self.loads:
            return None
        if self._has_queue_space(crowded):
            return None

        alternatives = []
        for key, load in self.loads.items():
            if (key == crowded or key in visitor.remaining or key in visitor.completed_rides
                    or not self._has_queue_space(key)):
                continue
            committed = self._demand(key) + 1
            queue_fraction = committed / load.capacity
            wait = committed * load.seconds_per_guest
            if queue_fraction <= ALTERNATIVE_MAX_QUEUE_FRACTION and wait <= ALTERNATIVE_MAX_WAIT_SECONDS:
                alternatives.append((queue_fraction, wait, key))
        return min(alternatives)[2] if alternatives else None

    def _go_to_alternative(self, now, visitor, alternative, path):
        visitor.used_alternative = True
        self.reward_substitutions[alternative] += 1
        # 바로 이동시켜 다음 추천에도 이 방문객의 접근 인원을 반영한다.
        self._walk_to_queue(now, visitor, alternative, path, 0)

    def _travel(self, source, facilities):
        travel = {(None, key): self._public_path_for_forecast(source, key) for key in facilities}
        travel.update({(origin, key): self._public_path_for_forecast(self.queues[origin].paths.exit_merge, key)
                       for origin in facilities for key in facilities if origin != key})
        return travel

    def _public_path_for_forecast(self, source, key):
        return self.routes.visitor_path(source, self.gates[key], 0).length / WALK_M_PER_S

    def _demand(self, key):
        queue = self.queues[key]
        return len(queue.members) + queue.approaching_people + len(self.interested[key])

    def _walk_to_queue(self, now, visitor, key, path, fraction):
        if self._has_queue_space(key):
            super()._walk_to_queue(now, visitor, key, path, fraction)
            return
        visitor.facility_id = key
        visitor.has_waited = False
        self.queues[key].approaching_people += 1
        origin = fraction * path.length
        # 입구까지 몰렸다가 돌아서지 않도록 접근로의 서로 다른 위치에서 걷기 시작한다.
        remaining = self.roaming_random.uniform(12, 28)
        self._walk(now, visitor, 'walking_to_queue', path, self._arrive_near_queue,
                   origin=origin, target=max(origin, path.length - remaining))

    def _register_queue_arrival(self, now, visitor):
        key = visitor.facility_id
        self.queues[key].approaching_people -= 1
        visitor.wait_started = now
        self.interested[key][visitor.visitor_id] = None

    def _arrive_at_queue(self, now, visitor):
        if visitor.expired:
            return
        self._register_queue_arrival(now, visitor)
        self._try_queue(now, visitor)

    def _arrive_near_queue(self, now, visitor):
        if visitor.expired:
            return
        self._register_queue_arrival(now, visitor)
        self._check_queue_wait(now, visitor)

    def _try_queue(self, now, visitor):
        if visitor.expired:
            return
        key = visitor.facility_id
        queue = self.queues[key]
        if not self._has_queue_space(key):
            self._check_queue_wait(now, visitor)
        elif queue.entrance_waiters or now < queue.next_entry:
            # 빈자리를 확보하고 입구에 도착한 순서대로 보행 간격을 둔다.
            queue.entrance_waiters.append(visitor)
            if len(queue.entrance_waiters) == 1:
                self._schedule(queue.next_entry, self._admit_qr_waiter, queue)
            self._cancel_returns_if_full(now, key)
        else:
            self._enter_queue(now, visitor, queue)

    def _queue_vacancies(self, key):
        queue = self.queues[key]
        return queue.capacity - len(queue.members) - sum(not visitor.expired for visitor in queue.entrance_waiters)

    def _has_queue_space(self, key):
        return self._queue_vacancies(key) > 0

    def _arrive_back_at_queue(self, now, visitor, attempt):
        if visitor.expired or attempt != visitor.queue_return_number:
            return
        self.returning_to_queue[visitor.facility_id].pop(visitor.visitor_id)
        self._try_queue(now, visitor)

    def _cancel_returns_if_full(self, now, key):
        returning = self.returning_to_queue[key]
        if not returning or self._has_queue_space(key):
            return
        visitors = tuple(returning.values())
        returning.clear()
        for visitor in visitors:
            visitor.queue_return_number += 1
            self._check_queue_wait(now, visitor)

    def _check_queue_wait(self, now, visitor):
        if visitor.expired:
            return
        key = visitor.facility_id
        gate = self.gates[key]
        motion = visitor.motion
        offset = motion.distance_at(now)
        point = motion.path.point_at(offset)
        previous = motion.path.point_at(max(motion.origin, offset - 2))
        self._remember_roaming_trail(now, visitor)
        returning = self.returning_to_queue[key]
        limit = min(MAX_SIMULTANEOUS_QUEUE_RETURNS, 2 * self._queue_vacancies(key))
        if len(returning) < limit and (path := self.routes.roaming_return(point, gate)) is not None:
            # 복귀 인원만 조절한다. 실제 입구에 먼저 도착한 사람이 빈자리를 얻는다.
            visitor.queue_return_number += 1
            returning[visitor.visitor_id] = visitor
            self._walk(now, visitor, 'walking_to_queue', path, self._arrive_back_at_queue, visitor.queue_return_number)
            return
        alternative = self._reward_alternative(visitor, key)
        if alternative and (path := self.routes.roaming_return(point, self.gates[alternative])) is not None:
            del self.interested[key][visitor.visitor_id]
            visitor.total_wait += now - visitor.wait_started
            self._go_to_alternative(now, visitor, alternative, path)
            return
        self._sample_roaming_density(now)
        path = self.routes.roaming_path(point, self.roaming_random, self._nearby_walkers, around=gate, previous=previous,
                                        require_exit=True)
        if path is not None:
            self._walk(now, visitor, 'walking_to_queue', path, self._check_queue_wait)
        else:
            visitor.motion = Motion(Path([point]), now, 0, 0)
            self._schedule(now + 2, self._check_queue_wait, visitor)

    def _enter_queue(self, now, visitor, queue):
        del self.interested[visitor.facility_id][visitor.visitor_id]
        self._remember_roaming_trail(now, visitor)
        self._join_queue(now, visitor, queue, origin=queue.paths.queue.offsets[1])
        self._cancel_returns_if_full(now, visitor.facility_id)

    def _arrive_qr(self, now, visitor):
        super()._arrive_qr(now, visitor)
        self._cancel_returns_if_full(now, visitor.facility_id)

    def _admit_qr_waiter(self, now, queue):
        # 일반 방문객과 QR 캐릭터는 입구에 도착한 순서를 공유한다.
        while queue.entrance_waiters and queue.entrance_waiters[0].expired:
            queue.entrance_waiters.popleft()
        while queue.entrance_waiters and isinstance(queue.entrance_waiters[0], ComparisonVisitor):
            retry_at = queue.next_entry
            if len(queue.members) >= queue.capacity:
                retry_at = max(retry_at, now + 1)
            if now < retry_at:
                self._schedule(retry_at, self._admit_qr_waiter, queue)
                return
            self._enter_queue(now, queue.entrance_waiters.popleft(), queue)
        super()._admit_qr_waiter(now, queue)

    def _expire_stay(self, now, visitor_id):
        if (visitor := self.visitors.get(visitor_id)) is None:
            return
        visitor.expired = True
        key = visitor.facility_id
        phase = visitor.phase
        if phase == 'in_queue':
            if visitor.queue_entry_at_sim_s <= now:
                return
            queue = self.queues[key]
            queue.members.remove(visitor)
            visitor.slot = None
            self._compact(now, queue)
            self.rides[key].wake(now)
            # 초록 입구 전이라면 기존 접근로를 되짚어 나간다.
            point = visitor.motion.path.point_at(visitor.motion.distance_at(now))
            self._start_exit(now, visitor, self.gates[key], prefix=(point,))
        elif phase == 'walking_to_queue':
            if key is None and not visitor.finished:
                # 입장 차선을 걷는 중이면 섬에 도착한 뒤 퇴장 차선으로 이동한다.
                return
            if key is not None:
                queue = self.queues[key]
                self.returning_to_queue[key].pop(visitor_id, None)
                # 입구에 멈춘 방문객은 이미 예약한 입구 처리 이벤트가 건너뛴다.
                # 자리 계산에서는 즉시 제외하지만 같은 입구에 처리 이벤트를 중복 등록하지 않는다.
                if visitor.visitor_id in self.interested[key]:
                    del self.interested[key][visitor.visitor_id]
                else:
                    queue.approaching_people -= 1
            point = visitor.motion.path.point_at(visitor.motion.distance_at(now))
            self._start_exit(now, visitor, point)

    def _stroll(self, now, visitor, anchor):
        if visitor.expired:
            return
        if now >= visitor.leave_at_sim_s:
            self._start_exit(now, visitor, anchor)
            return
        self._walk_loop(now, visitor, anchor, self._stroll, anchor)

    def _start_exit(self, now, visitor, source, *, prefix=()):
        lane = (visitor.visitor_id - 1) % self.routes.bridge_lane_count
        crossing = self.routes.bridge_crossing(lane, entering=False)
        bridge = crossing.points[0]
        landing = tuple(self.routes.nodes[self.routes.bridge_landing])

        def exit_path(point):
            if direct := self.routes.roaming_return(point, bridge):
                return direct
            if to_landing := self.routes.roaming_return(point, landing):
                from_landing = self._public_path(visitor, bridge, self.routes.bridge_landing)
                if from_landing:
                    return Path([*to_landing.points, *reversed(from_landing.points[:-1])])

        if isinstance(source, str):
            route = self._public_path(visitor, bridge, source)
            if route:
                return self._schedule_bridge_exit(now, visitor, Path(reversed(route.points)), crossing, lane)
            source = tuple(self.routes.nodes[source])
        approach = exit_path(source)
        if approach is None and not prefix:
            # 현재 위치에서 연결되지 않으면 기존 경로의 경유점에서 퇴장로에 합류한다.
            motion = visitor.motion
            offset = motion.distance_at(now)
            points = tuple(zip(motion.path.offsets, motion.path.points))
            for distance, point in sorted(points, key=lambda item: abs(item[0] - offset)):
                if tail := exit_path(point):
                    low, high = sorted((offset, distance))
                    between = [p for d, p in points if low < d < high]
                    if distance < offset:
                        between.reverse()
                    approach = Path([source, *between, *tail.points])
                    break
        if approach is None:
            # 서로 연결되지 않은 지점을 직선으로 잇지 않고 걷던 구역에서 새 연결점을 찾는다.
            self._remember_roaming_trail(now, visitor)
            visitor.facility_id = None
            retry = self.routes.roaming_path(source, self.roaming_random, self._nearby_walkers, require_exit=True)
            if retry:
                path = Path([*prefix, *retry.points]) if prefix else retry
                self._walk(now, visitor, 'walking_to_exit', path, self._start_exit, path.points[-1])
            elif prefix:
                self._walk(now, visitor, 'walking_to_exit', Path([*prefix, source]), self._start_exit, source)
            else:
                visitor.phase = 'waiting_to_exit'
                visitor.motion = Motion(Path([source]), now, 0, 0)
                self._schedule(now + 2, self._start_exit, visitor, source)
            return
        if prefix:
            approach = Path([*prefix, *approach.points])
        self._schedule_bridge_exit(now, visitor, approach, crossing, lane)

    def _schedule_bridge_exit(self, now, visitor, approach, crossing, lane):
        walking_seconds = approach.length / visitor.public_speed_m_s
        slot = self._reserve_bridge_exit(lane, now, now + walking_seconds)
        self._remember_roaming_trail(now, visitor)
        visitor.facility_id = None
        visitor.phase = 'waiting_to_exit'
        # 퇴장 차선이 비기 전에는 이전 보행을 이어가지 않고 퇴장 경로의 시작점에 머문다.
        visitor.motion = Motion(Path([approach.points[0]]), now, 0, 0)
        self._schedule(max(now, slot - walking_seconds), self._walk_to_bridge, visitor, approach, crossing)

    def _reserve_bridge_exit(self, lane, now, earliest):
        slots = self.bridge_exit_slots[lane]
        gap = self.routes.bridge_headway_s
        del slots[:bisect_right(slots, now - gap)]
        start = earliest
        for booked in slots:
            if start + gap <= booked:
                break
            start = max(start, booked + gap)
        insort(slots, start)
        return start

    def _walk_to_bridge(self, now, visitor, approach, crossing):
        self._remember_roaming_trail(now, visitor)
        self._walk(now, visitor, 'walking_to_exit', approach, self._walk_off_bridge, crossing)

    def _walk_off_bridge(self, now, visitor, crossing):
        self._remember_roaming_trail(now, visitor)
        self._walk(now, visitor, 'walking_to_exit', crossing, self._depart, speed=WALK_M_PER_S)

    def _walk_loop(self, now, visitor, anchor, callback, *args):
        if visitor.walk_number:
            self._remember_roaming_trail(now, visitor)
        lane = (visitor.visitor_id * 7 + visitor.walk_number) % 24
        visitor.walk_number += 1
        path = self.promenades(anchor, lane, at_queue=not visitor.finished)
        self._walk(now, visitor, 'walking_to_queue', path, callback, *args)

    def _take_from_queue(self, now, queue, seats, vehicle_id=None):
        batch = super()._take_from_queue(now, queue, seats, vehicle_id)
        for visitor in batch:
            if isinstance(visitor, ComparisonVisitor):
                visitor.total_wait += now - visitor.wait_started
        return batch

    def readings(self):
        return {key: {'people': len(queue.members), 'nearby': len(self.interested[key]),
                      'wait': (len(queue.members) + len(self.interested[key])) * self.loads[key].seconds_per_guest,
                      'capacity': queue.capacity}
                for key, queue in self.queues.items()}

    def space_pedestrians(self, snapshot):
        visitors = snapshot['background']['visitors']
        characters = snapshot.get('qr', {}).get('characters', ())
        people = {row['visitor_id']: (tuple(row['point']), row['state'], row.get('walk_trail', ()))
                  for row in visitors if row['point'] is not None and row['state'] != 'at_boarding_point'}
        exits = {row['visitor_id']: (row['exit_at_sim_s'], tuple(row['exit_path'][-1]))
                 for row in visitors if 'exit_at_sim_s' in row}
        # 이미 입장 간격을 예약한 다리와 대기줄에서는 엔진의 위치와 시각을 사용한다.
        reserved = {key for key, (_, state, _) in people.items()
                    if key in exits or state in COMPACT_STATES or state in ('walking_into_park', 'walking_from_ride')}
        for character in characters:
            key = character['character_id']
            point = character['position']['point']
            if point is not None:
                phase = character['phase']
                people[key] = (tuple(point), phase, character.get('walk_trail') or ())
                if phase in COMPACT_STATES or phase == 'unloading':
                    reserved.add(key)
        now = snapshot['clock']['sim_time_s']
        positions, trails = self.crowd_positions.frame(now, people, exits, reserved)
        for row in visitors:
            key = row['visitor_id']
            if key in people:
                row['point'] = positions[key]
                row['walk_trail'] = trails.get(key, [])
        ended = self.crowd_positions.ended
        snapshot['background']['pedestrian_ends'] = [dict(row, visitor_id=key)
                                                      for key, row in ended.items() if isinstance(key, int)]
        for character in characters:
            key = character['character_id']
            if key in people:
                character['position'] = {**character['position'], 'point': positions[key]}
                character['position_sim_time_s'] = now
                character['walk_trail'] = trails.get(key, [])
            elif key in ended:
                character['map_point'] = ended[key]['point']
                character['hidden_at'] = ended[key]['hidden_at']
                character['walk_trail'] = ended[key]['walk_trail']
        return snapshot


class LiveAdoption:
    def __init__(self, config, routes, options, clock, *, start_sim_s=WARMUP_SECONDS):
        self.config = config
        self.routes = routes
        self.options = options
        self.clock = clock
        self.start_sim_s = start_sim_s
        self.lock = RLock()
        self.view_lock = Lock()
        self.view_state = {'instance': uuid4().hex, 'revision': 0, 'facility_id': None, 'camera': None}
        self.promenade = lru_cache(maxsize=None)(self._promenade)
        self.sim_time = 0.0
        self.started = None
        self.trend = deque(maxlen=TREND_WINDOW_SECONDS // TREND_SAMPLE_SECONDS + 2)
        self.next_trend_sample = TREND_SAMPLE_SECONDS
        self.runs = tuple(ComparisonRun(config, routes, lambda: self.sim_time / config['time_scale'],
                                        options, percent, self.promenade) for percent in (0, 100))
        for run in self.runs:
            run.lock = self.lock

    def advance(self):
        with self.lock:
            if self.started is None:
                self._advance_to(self.start_sim_s)
                self.started = self.clock() + FRAME_REAL_SECONDS - time() % FRAME_REAL_SECONDS
            elapsed = max(0, self.clock() - self.started)
            frame = floor(elapsed / FRAME_REAL_SECONDS)
            self._advance_to(self.start_sim_s + frame * FRAME_REAL_SECONDS * self.config['time_scale'])

    def camera_view(self):
        with self.view_lock:
            return self.view_state

    def set_camera_view(self, facility_id, camera):
        with self.view_lock:
            self.view_state = {**self.view_state, 'revision': self.view_state['revision'] + 1,
                               'facility_id': facility_id, 'camera': camera}
            return self.view_state

    def _promenade(self, anchor, lane, *, at_queue):
        rng = Random(self.config['seed'] + 41 + lane)
        if at_queue:
            facility = self.routes.facilities[anchor]
            start = facility.queue.points[1]
        else:
            start = tuple(self.routes.nodes[anchor])
        outward = self.routes.roaming_path(start, rng, lambda point: 0)
        if outward is None:
            if at_queue:
                approach = tuple(self.routes.nodes[facility.approach])
                return Path([start, approach, start])
            neighbor = next(node for node in self.routes.land_nodes if tuple(self.routes.nodes[node]) != start)
            path = self.routes.public_path(anchor, neighbor)
            return Path([*path.points[:2], start])
        onward = self.routes.roaming_path(outward.points[-1], rng, lambda point: 0)
        if onward:
            home = self.routes.roaming_return(onward.points[-1], start)
            if home:
                return Path([*outward.points, *onward.points[1:], *home.points[1:]])
        return Path([*outward.points, *reversed(outward.points[:-1])])

    def _advance_to(self, end):
        scale = self.config['time_scale']
        step = FRAME_REAL_SECONDS * scale
        while self.sim_time < end - 1e-8:
            next_step = self.sim_time + step
            self.sim_time = end if next_step >= end - 1e-8 else next_step
            for run in self.runs:
                run.advance()
            if self.sim_time >= self.next_trend_sample - 1e-8:
                readings = [run.readings() for run in self.runs]
                self.trend.append([round(self.sim_time, 3), {
                    key: [row[key]['people'] + row[key]['nearby'] for row in readings] for key in readings[0]
                }])
                self.next_trend_sample += TREND_SAMPLE_SECONDS

    def snapshot(self, percent, read_state=None):
        with self.lock:
            self.advance()
            run = self.runs[percent // 100]
            snapshot = read_state() if read_state else run.space_pedestrians(run.snapshot(with_motion=True))
            baseline, reward = (item.readings() for item in self.runs)
            visitors = snapshot['background']['visitors']
            for key, queue in snapshot['background']['queues'].items():
                queue['full'] = not run._has_queue_space(key)
            snapshot['comparison'] = {
                'percent': percent, 'queues': reward if percent else baseline,
                'baseline': baseline[ADOPTION_HOTSPOT], 'baseline_queues': baseline, 'reward_queues': reward,
                'trend': {'window_seconds': TREND_WINDOW_SECONDS, 'samples': list(self.trend)},
                'frame_interval_ms': round(FRAME_REAL_SECONDS * 1000),
                'focus': ADOPTION_HOTSPOT, 'density_scale': HEATMAP_MAX_PEOPLE,
                'acceptance_percent': round(100 * ADOPTION_ACCEPTANCE_FRACTION),
                'atlantis_substitutions': run.reward_substitutions['atlantis'],
                'reward_substitutions': {key: run.reward_substitutions[key] for key in run.facility_ids},
                'mean_wait_seconds': run.total_course_wait / run.completed_courses if run.completed_courses else None,
                'completed_courses': run.completed_courses,
                'arriving': sum(row['state'] == 'walking_into_park' for row in visitors),
                'leaving': sum(row['state'] == 'walking_to_exit' for row in visitors),
            }
            return snapshot
