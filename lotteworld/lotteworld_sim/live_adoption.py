"""하나의 입장 흐름을 공유하는 두 연속 매직패스 시나리오."""
from bisect import bisect_right, insort
from collections import Counter, deque
from dataclasses import dataclass
from functools import lru_cache
from math import dist, floor
from random import Random
from threading import Lock, RLock
from time import time
from uuid import uuid4

from .background import BackgroundRun, Visitor
from .crowd_positions import COMPACT_STATES, CrowdPositions
from .crowd_control import FacilityLoad, QueueForecast, choose_order, reward_dispersion_score
from .crowd_simulation import ADOPTION_ACCEPTANCE_FRACTION, ADOPTION_HOTSPOT, make_guests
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
CONGESTED_RIDES = ('comet-express', 'gyro-spin', 'arcana-ride')
ALTERNATIVE_RIDES = ('gyro-drop', 'gyro-swing', 'atlantis')
SUBSTITUTION_ACCEPTANCE = .60
SUBSTITUTION_MIN_WAIT_SECONDS = 12 * 60
ALTERNATIVE_MAX_WAIT_SECONDS = 6 * 60
ALTERNATIVE_MAX_QUEUE_FRACTION = .8


@dataclass
class ComparisonVisitor(Visitor):
    remaining: tuple[str, ...] = ()
    accepted: bool = False
    accepts_alternative: bool = False
    used_alternative: bool = False
    wait_started: float = 0
    total_wait: float = 0
    walk_number: int = 0
    finished: bool = False
    release: bool = False

    def snapshot(self, now, trail_sim_s=0):
        result = super().snapshot(now, trail_sim_s)
        if not self.finished and self.facility_id is None:
            result['state'] = 'walking_into_park'
        return result


class ComparisonRun(BackgroundRun):
    def __init__(self, config, routes, clock, options, percent, promenades):
        super().__init__({**config, 'initial_people': 0}, routes, clock=clock, **options)
        self.percent = percent
        self.promenades = promenades
        self.substitution_random = Random(config['seed'] + 6)
        self.reward_substitutions = Counter()
        self.interested = {key: {} for key in self.queues}
        self.completed_courses = 0
        self.total_course_wait = 0.0
        self.ready = set()
        self.bridge_exit_slots = [[] for _ in range(routes.bridge_lane_count)]
        self.crowd_positions = CrowdPositions(routes, self.time_scale)
        self.queue_returns = Counter()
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
        # 입장은 두 조건의 공통 시계에서 처리한다.
        pass

    def admit(self, now, guest, stay, speed, lane, scenic):
        self.entered_total += 1
        accepted = bool(self.percent and not scenic and guest.opt_in < ADOPTION_ACCEPTANCE_FRACTION)
        accepts_alternative = accepted and self.substitution_random.random() < SUBSTITUTION_ACCEPTANCE
        visitor = ComparisonVisitor(self.entered_total, now, now + stay,
                                    walking_variant=lane, public_speed_m_s=speed,
                                    remaining=() if scenic else guest.preferred,
                                    accepted=accepted, accepts_alternative=accepts_alternative)
        self.visitors[visitor.visitor_id] = visitor
        # 같은 속도로 차선을 번갈아 사용해 각 차선에서 앞사람 간격을 유지한다.
        path = self.routes.bridge_crossing(visitor.visitor_id - 1, entering=True)
        self._walk(now, visitor, 'walking_to_queue', path, self._seek_queue, path.points[-1], speed=WALK_M_PER_S)

    def _seek_queue(self, now, visitor, source):
        if not visitor.remaining:
            if visitor.completed_rides:
                self.completed_courses += 1
                self.total_course_wait += visitor.total_wait
            visitor.finished = True
            # 이용을 마친 사람을 시설 입구에 모으지 않고 공용 광장에 나누어 배정한다.
            anchor = self.stroll_nodes[(visitor.visitor_id - 1) % len(self.stroll_nodes)]
            visitor.facility_id = None
            path = self._public_path(visitor, source, anchor)
            self._walk(now, visitor, 'walking_to_queue', path, self._stroll, anchor)
            return

        crowded = max((key for key in visitor.remaining if key in CONGESTED_RIDES),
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
        if not visitor.accepts_alternative or visitor.used_alternative or crowded not in CONGESTED_RIDES:
            return None
        if self._projected_wait(crowded) < SUBSTITUTION_MIN_WAIT_SECONDS:
            return None

        alternatives = []
        for key in ALTERNATIVE_RIDES:
            if key in visitor.remaining or key in visitor.completed_rides:
                continue
            load = self.loads[key]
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
        self._register_queue_arrival(now, visitor)
        self._try_queue(now, visitor)

    def _arrive_near_queue(self, now, visitor):
        self._register_queue_arrival(now, visitor)
        self._check_queue_wait(now, visitor)

    def _try_queue(self, now, visitor):
        key = visitor.facility_id
        queue = self.queues[key]
        if not self._has_queue_space(key):
            self._check_queue_wait(now, visitor)
        elif queue.entrance_waiters or now < queue.next_entry:
            # 빈자리를 확보하고 입구에 도착한 순서대로 보행 간격을 둔다.
            queue.entrance_waiters.append(visitor)
            if len(queue.entrance_waiters) == 1:
                self._schedule(queue.next_entry, self._admit_qr_waiter, queue)
        else:
            self._enter_queue(now, visitor, queue)

    def _has_queue_space(self, key):
        queue = self.queues[key]
        return len(queue.members) + len(queue.entrance_waiters) + self.queue_returns[key] < queue.capacity

    def _check_queue_wait(self, now, visitor):
        key = visitor.facility_id
        gate = self.gates[key]
        motion = visitor.motion
        offset = motion.distance_at(now)
        point = motion.path.point_at(offset)
        previous = motion.path.point_at(max(motion.origin, offset - 2))
        self._remember_roaming_trail(now, visitor)
        if self._has_queue_space(key) and (path := self.routes.roaming_return(point, gate)) is not None:
            self.queue_returns[key] += 1
            self._walk(now, visitor, 'walking_to_queue', path, self._return_to_queue)
            return
        alternative = self._reward_alternative(visitor, key)
        if alternative and (path := self.routes.roaming_return(point, self.gates[alternative])) is not None:
            del self.interested[key][visitor.visitor_id]
            visitor.total_wait += now - visitor.wait_started
            self._go_to_alternative(now, visitor, alternative, path)
            return
        self._sample_roaming_density(now)
        path = self.routes.roaming_path(point, self.roaming_random, self._nearby_walkers, around=gate, previous=previous)
        if path is not None:
            self._walk(now, visitor, 'walking_to_queue', path, self._check_queue_wait)
        else:
            self._schedule(now + 2, self._check_queue_wait, visitor)

    def _return_to_queue(self, now, visitor):
        self.queue_returns[visitor.facility_id] -= 1
        self._try_queue(now, visitor)

    def _enter_queue(self, now, visitor, queue):
        del self.interested[visitor.facility_id][visitor.visitor_id]
        self._remember_roaming_trail(now, visitor)
        self._join_queue(now, visitor, queue, origin=queue.paths.queue.offsets[1])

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

    def _stroll(self, now, visitor, anchor):
        if visitor.release:
            self.ready.discard(visitor.visitor_id)
            lane = (visitor.visitor_id - 1) % self.routes.bridge_lane_count
            crossing = self.routes.bridge_crossing(lane, entering=False)
            approach = Path(reversed(self._public_path(visitor, crossing.points[0], anchor).points))
            walking_seconds = approach.length / visitor.public_speed_m_s
            slot = self._reserve_bridge_exit(lane, now, now + walking_seconds)
            # 다리 입구에 정지한 사람이 겹치지 않도록 광장에서 출발 시각을 맞춘다.
            visitor.phase = 'waiting_to_exit'
            self._schedule(max(now, slot - walking_seconds), self._walk_to_bridge, visitor, approach, crossing)
            return
        if now >= visitor.leave_at_sim_s:
            self.ready.add(visitor.visitor_id)
        self._walk_loop(now, visitor, anchor, self._stroll, anchor)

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
        self.random = Random(self.config['seed'])
        self.sim_time = 0.0
        self.started = None
        self.next_admission = 0.0
        self.admitted = 0
        self.pool = iter(())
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

    def _admit(self, now):
        guest = next(self.pool, None)
        if guest is None:
            # 첫 선호는 인기도를 반영하고 이후 탑승 선호는 폭넓게 구성한다.
            # 두 조건에 같은 초기 코스를 전달하고 보상 수락자에게 혼잡 완화 코스를 제안한다.
            guests = make_guests(self.random.randrange(1 << 30), 256, tuple(self.runs[0].loads),
                                 visit_counts=RIDE_VISIT_COUNTS, diverse_followups=True)
            self.pool = iter(guests)
            guest = next(self.pool)
        scenic = self.random.random() < .14
        stay = self.random.uniform(*(660, 1260) if scenic else (1560, 2580))
        speed = self.random.uniform(1.15, 1.65)
        lane = self.random.randrange(PUBLIC_WALK_VARIANTS)
        for run in self.runs:
            run.admit(now, guest, stay, speed, lane, scenic)
        self.admitted += 1

    def _advance_to(self, end):
        target = self.config['target_people']
        scale = self.config['time_scale']
        step = FRAME_REAL_SECONDS * scale
        while self.sim_time < end - 1e-8:
            next_step = self.sim_time + step
            self.sim_time = end if next_step >= end - 1e-8 else next_step
            for run in self.runs:
                run.advance()
            common_ready = self.runs[0].ready & self.runs[1].ready
            for visitor_id in common_ready:
                for run in self.runs:
                    run.ready.remove(visitor_id)
                    run.visitors[visitor_id].release = True
            if max(len(run.visitors) for run in self.runs) < target:
                while self.next_admission <= self.sim_time and max(len(run.visitors) for run in self.runs) < target:
                    self._admit(self.next_admission)
                    interval = INITIAL_ADMISSION_SECONDS if self.admitted < target else REFILL_ADMISSION_SECONDS
                    self.next_admission += max(interval, self.routes.bridge_headway_s / self.routes.bridge_lane_count)
            self.next_admission = max(self.next_admission, self.sim_time)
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
            snapshot['comparison'] = {
                'percent': percent, 'queues': reward if percent else baseline,
                'baseline': baseline[ADOPTION_HOTSPOT], 'baseline_queues': baseline, 'reward_queues': reward,
                'trend': {'window_seconds': TREND_WINDOW_SECONDS, 'samples': list(self.trend)},
                'frame_interval_ms': round(FRAME_REAL_SECONDS * 1000),
                'focus': ADOPTION_HOTSPOT, 'density_scale': HEATMAP_MAX_PEOPLE,
                'acceptance_percent': round(100 * ADOPTION_ACCEPTANCE_FRACTION),
                'atlantis_substitutions': run.reward_substitutions['atlantis'],
                'reward_substitutions': {key: run.reward_substitutions[key] for key in ALTERNATIVE_RIDES},
                'mean_wait_seconds': run.total_course_wait / run.completed_courses if run.completed_courses else None,
                'completed_courses': run.completed_courses,
                'arriving': sum(row['state'] == 'walking_into_park' for row in visitors),
                'leaving': sum(row['state'] == 'walking_to_exit' for row in visitors),
            }
            return snapshot
