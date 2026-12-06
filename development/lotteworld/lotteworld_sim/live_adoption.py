"""하나의 입장 흐름을 공유하는 두 연속 매직패스 시나리오."""
from collections import deque
from dataclasses import dataclass
from functools import lru_cache
from math import floor
from random import Random
from threading import Lock
from time import time
from uuid import uuid4

from .background import BackgroundRun, Visitor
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
TREND_WINDOW_SECONDS = 300
TREND_SAMPLE_SECONDS = 15
ATLANTIS = 'atlantis'
ATLANTIS_SUBSTITUTION_ACCEPTANCE = .60
COMET_SUBSTITUTION_MIN_WAIT_SECONDS = 20 * 60
ATLANTIS_SUBSTITUTION_MAX_WAIT_SECONDS = 6 * 60


@dataclass
class ComparisonVisitor(Visitor):
    remaining: tuple[str, ...] = ()
    accepted: bool = False
    accepts_atlantis: bool = False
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
        self.atlantis_substitutions = 0
        self.interested = {key: {} for key in self.queues}
        self.completed_courses = 0
        self.total_course_wait = 0.0
        self.ready = set()
        self.gates = {key: queue.paths.queue.points[1] for key, queue in self.queues.items()}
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
        accepts_atlantis = accepted and self.substitution_random.random() < ATLANTIS_SUBSTITUTION_ACCEPTANCE
        visitor = ComparisonVisitor(self.entered_total, now, now + stay,
                                    walking_variant=lane, public_speed_m_s=speed,
                                    remaining=() if scenic else guest.preferred,
                                    accepted=accepted, accepts_atlantis=accepts_atlantis)
        self.visitors[visitor.visitor_id] = visitor
        path = self.routes.bridge_crossing(lane, entering=True)
        self._walk(now, visitor, 'walking_to_queue', path, self._seek_queue, path.points[-1])

    def _seek_queue(self, now, visitor, source):
        if not visitor.remaining:
            if visitor.completed_rides:
                self.completed_courses += 1
                self.total_course_wait += visitor.total_wait
            visitor.finished = True
            anchor = visitor.facility_id or self.facility_ids[visitor.visitor_id % len(self.facility_ids)]
            visitor.facility_id = None
            path = self._public_path(visitor, source, self.queues[anchor].paths.approach)
            self._walk(now, visitor, 'walking_to_queue', path, self._stroll, anchor)
            return

        if self._can_substitute_atlantis(visitor):
            # 바로 이동시켜 다음 추천에서도 아트란티스로 향하는 인원을 처리량에 반영한다.
            visitor.remaining = (ATLANTIS, *(key for key in visitor.remaining if key != ADOPTION_HOTSPOT))
            self.atlantis_substitutions += 1
        elif visitor.accepted and len(visitor.remaining) > 1:
            forecast = {}
            for key in visitor.remaining:
                load = self.loads[key]
                queue = self.queues[key]
                forecast[key] = QueueForecast(FacilityLoad(load.capacity, load.seconds_per_guest, load.visit_seconds,
                                                           self._demand(key)))
            paths = self._travel(source, visitor.remaining)
            route = choose_order(visitor.remaining, paths, forecast, score_course=reward_dispersion_score)
            if route:
                visitor.remaining = tuple(stop.facility_id for stop in route)
        target, *remaining = visitor.remaining
        visitor.remaining = tuple(remaining)
        self._walk_to_queue(now, visitor, target, self._public_path(visitor, source, self.gates[target]), 0)

    def _can_substitute_atlantis(self, visitor):
        if (not visitor.accepts_atlantis or ADOPTION_HOTSPOT not in visitor.remaining
                or ATLANTIS in visitor.remaining or ATLANTIS in visitor.completed_rides):
            return False
        comet_wait = self._demand(ADOPTION_HOTSPOT) * self.loads[ADOPTION_HOTSPOT].seconds_per_guest
        atlantis = self.loads[ATLANTIS]
        committed = self._demand(ATLANTIS) + 1
        return (comet_wait >= COMET_SUBSTITUTION_MIN_WAIT_SECONDS
                and committed <= atlantis.capacity
                and committed * atlantis.seconds_per_guest <= ATLANTIS_SUBSTITUTION_MAX_WAIT_SECONDS)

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

    def _arrive_at_queue(self, now, visitor):
        key = visitor.facility_id
        self.queues[key].approaching_people -= 1
        visitor.wait_started = now
        self.interested[key][visitor.visitor_id] = None
        self._try_queue(now, visitor)

    def _try_queue(self, now, visitor):
        key = visitor.facility_id
        queue = self.queues[key]
        if len(queue.members) + len(queue.entrance_waiters) >= queue.capacity:
            self._walk_loop(now, visitor, key, self._try_queue)
        elif queue.entrance_waiters or now < queue.next_entry:
            # 빈자리를 확보하고 입구에 도착한 순서대로 보행 간격을 둔다.
            queue.entrance_waiters.append(visitor)
            if len(queue.entrance_waiters) == 1:
                self._schedule(queue.next_entry, self._admit_gate_waiter, key)
        else:
            self._enter_queue(now, visitor, queue)

    def _enter_queue(self, now, visitor, queue):
        del self.interested[visitor.facility_id][visitor.visitor_id]
        self._remember_roaming_trail(now, visitor)
        self._join_queue(now, visitor, queue, origin=queue.paths.queue.offsets[1])

    def _admit_gate_waiter(self, now, key):
        queue = self.queues[key]
        self._enter_queue(now, queue.entrance_waiters.popleft(), queue)
        if queue.entrance_waiters:
            self._schedule(queue.next_entry, self._admit_gate_waiter, key)

    def _stroll(self, now, visitor, anchor):
        if visitor.release:
            self.ready.discard(visitor.visitor_id)
            crossing = self.routes.bridge_crossing(visitor.walking_variant, entering=False)
            approach = self._public_path(visitor, crossing.points[0], self.queues[anchor].paths.approach)
            points = [*reversed(approach.points), *crossing.points[1:]]
            self._walk(now, visitor, 'walking_to_exit', Path(points), self._depart)
            return
        if now >= visitor.leave_at_sim_s:
            self.ready.add(visitor.visitor_id)
        self._walk_loop(now, visitor, anchor, self._stroll, anchor)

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
            visitor.total_wait += now - visitor.wait_started
        return batch

    def readings(self):
        return {key: {'people': len(queue.members), 'nearby': len(self.interested[key]),
                      'wait': (len(queue.members) + len(self.interested[key])) * self.loads[key].seconds_per_guest,
                      'capacity': queue.capacity}
                for key, queue in self.queues.items()}


class LiveAdoption:
    def __init__(self, config, routes, options, clock, *, start_sim_s=WARMUP_SECONDS):
        self.config = config
        self.routes = routes
        self.options = options
        self.clock = clock
        self.start_sim_s = start_sim_s
        self.lock = Lock()
        self.view_lock = Lock()
        self.view_state = {'instance': uuid4().hex, 'revision': 0, 'facility_id': None, 'camera': None}
        self.random = Random(config['seed'])
        self.promenade = lru_cache(maxsize=None)(self._promenade)
        self.runs = None
        self.sim_time = 0.0
        self.last_frame = None
        self.next_admission = 0.0
        self.admitted = 0
        self.pool = iter(())
        self.trend = deque(maxlen=TREND_WINDOW_SECONDS // TREND_SAMPLE_SECONDS + 2)
        self.next_trend_sample = TREND_SAMPLE_SECONDS

    def camera_view(self):
        with self.view_lock:
            return self.view_state

    def set_camera_view(self, facility_id, camera):
        with self.view_lock:
            self.view_state = {**self.view_state, 'revision': self.view_state['revision'] + 1,
                               'facility_id': facility_id, 'camera': camera}
            return self.view_state

    def _promenade(self, anchor, lane, *, at_queue):
        facility = self.routes.facilities[anchor]
        approach = tuple(self.routes.nodes[facility.approach])
        start = facility.queue.points[1] if at_queue else approach
        rng = Random(self.config['seed'] + 41 + lane)
        outward = self.routes.roaming_path(start, rng, lambda point: 0)
        if outward is None:
            if at_queue:
                return Path([start, approach, start])
            neighbor = next(node for node in self.routes.land_nodes if tuple(self.routes.nodes[node]) != start)
            path = self.routes.public_path(facility.approach, neighbor)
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
                                 visit_counts=(2, 3, 3, 3, 3), diverse_followups=True)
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
        while self.sim_time + step <= end + 1e-8:
            self.sim_time += step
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
                    self.next_admission += interval
            self.next_admission = max(self.next_admission, self.sim_time)
            if self.sim_time >= self.next_trend_sample - 1e-8:
                readings = [run.readings() for run in self.runs]
                self.trend.append([round(self.sim_time, 3), {
                    key: [row[key]['people'] + row[key]['nearby'] for row in readings] for key in readings[0]
                }])
                self.next_trend_sample += TREND_SAMPLE_SECONDS

    def snapshot(self, percent):
        with self.lock:
            if self.runs is None:
                self.runs = tuple(ComparisonRun(self.config, self.routes,
                                                lambda: self.sim_time / self.config['time_scale'],
                                                self.options, percent, self.promenade) for percent in (0, 100))
                self._advance_to(self.start_sim_s)
                # 양쪽 브라우저에서 400ms 경계에 같은 비교 프레임을 가져올 수 있게 한다.
                until_frame = FRAME_REAL_SECONDS - time() % FRAME_REAL_SECONDS
                self.started = self.clock() + until_frame - self.sim_time / self.config['time_scale']
            frame = floor((self.clock() - self.started) / FRAME_REAL_SECONDS)
            if frame != self.last_frame:
                self._advance_to(frame * FRAME_REAL_SECONDS * self.config['time_scale'])
                readings = [run.readings() for run in self.runs]
                snapshots = [run.snapshot(with_motion=True) for run in self.runs]
                trend = {'window_seconds': TREND_WINDOW_SECONDS, 'samples': list(self.trend)}
                for run, snapshot, queues in zip(self.runs, snapshots, readings):
                    comparison = {'percent': run.percent, 'queues': queues,
                                  'baseline': readings[0][ADOPTION_HOTSPOT],
                                  'baseline_queues': readings[0], 'reward_queues': readings[1],
                                  'trend': trend,
                                  'frame_interval_ms': round(FRAME_REAL_SECONDS * 1000),
                                  'focus': ADOPTION_HOTSPOT, 'density_scale': HEATMAP_MAX_PEOPLE,
                                  'acceptance_percent': round(100 * ADOPTION_ACCEPTANCE_FRACTION),
                                  'atlantis_substitutions': run.atlantis_substitutions,
                                  'mean_wait_seconds': run.total_course_wait / run.completed_courses if run.completed_courses else None,
                                  'completed_courses': run.completed_courses}
                    visitors = snapshot['background']['visitors']
                    comparison['arriving'] = sum(row['state'] == 'walking_into_park' for row in visitors)
                    comparison['leaving'] = sum(row['state'] == 'walking_to_exit' for row in visitors)
                    snapshot['comparison'] = comparison
                self.snapshots = snapshots
                self.last_frame = frame
            return self.snapshots[percent // 100]
