"""시설별 대기열 예측과 선호 시설 순열 평가."""
from bisect import bisect_right
from dataclasses import dataclass
from heapq import nsmallest
from itertools import permutations


ARRIVAL_LOOKAHEAD_SECONDS = 240
EXACT_STOP_LIMIT = 6
BEAM_WIDTH = 16


@dataclass(frozen=True)
class FacilityLoad:
    capacity: int
    seconds_per_guest: float
    visit_seconds: float
    initial_people: float


class QueueForecast:
    """예약 도착과 일정한 처리율을 이용하는 시설 하나의 대기열 모형."""

    def __init__(self, load, reservations=()):
        self.load = load
        self.times = [0.0]
        self._arrival_time_prefix = [0.0, 0.0]
        self.people = [load.initial_people]
        for at in sorted(reservations):
            self.join(at)

    def at(self, seconds):
        index = bisect_right(self.times, seconds) - 1
        return max(0.0, self.people[index] - (seconds - self.times[index]) / self.load.seconds_per_guest)

    def join(self, seconds):
        before = self.at(seconds)
        self.times.append(seconds)
        self._arrival_time_prefix.append(self._arrival_time_prefix[-1] + seconds)
        self.people.append(before + 1)
        return before * self.load.seconds_per_guest

    def upcoming_pressure(self, seconds):
        """도착 직후 예약을 합산하며, 시간 차가 클수록 가중치를 낮춘다."""
        start = bisect_right(self.times, seconds)
        end = bisect_right(self.times, seconds + ARRIVAL_LOOKAHEAD_SECONDS)
        count = end - start
        if not count:
            return 0.0
        total_lag = self._arrival_time_prefix[end] - self._arrival_time_prefix[start] - seconds * count
        return max(0.0, count - total_lag / ARRIVAL_LOOKAHEAD_SECONDS)


@dataclass(frozen=True)
class Stop:
    facility_id: str
    arrival_seconds: float
    walk_seconds: float
    wait_seconds: float
    load_ratio: float


def evaluate_order(order, travel, queues, *, origin=None):
    elapsed = 0.0
    previous = origin
    stops = []
    for facility in order:
        walk = travel.get((previous, facility))
        if walk is None:
            return None
        queue = queues[facility]
        arrival = elapsed + walk
        people = queue.at(arrival)
        wait = people * queue.load.seconds_per_guest
        stops.append(Stop(facility, arrival, walk, wait, people / queue.load.capacity))
        elapsed = arrival + wait + queue.load.visit_seconds
        previous = facility
    return tuple(stops)


def arrival_pressure(stop, queue):
    incoming = queue.upcoming_pressure(stop.arrival_seconds)
    return stop.load_ratio + incoming / queue.load.capacity


def stop_cost(stop, queue, inversions, first):
    pressure = arrival_pressure(stop, queue)
    weight = 1570 if first else 220
    return .5 * (stop.walk_seconds + stop.wait_seconds + 12 * inversions) + weight * pressure ** 2


def beam_order(preferred, travel, queues, rank, origin, excluded_orders):
    """부분 순열의 도착 시각과 누적 비용을 재사용하며 깊이마다 후보를 좁힌다."""
    beam = [(0.0, (), (), 0.0, tuple(preferred))]
    for _ in preferred:
        expanded = []
        for cost, ordered, stops, elapsed, remaining in beam:
            source = stops[-1].facility_id if stops else origin
            for facility in remaining:
                if excluded_orders and len(remaining) == 1:
                    order = (*(stop.facility_id for stop in stops), facility)
                    if order in excluded_orders:
                        continue
                walk = travel.get((source, facility))
                if walk is None:
                    continue
                queue = queues[facility]
                arrival = elapsed + walk
                people = queue.at(arrival)
                wait = people * queue.load.seconds_per_guest
                stop = Stop(facility, arrival, walk, wait, people / queue.load.capacity)
                index = rank[facility]
                inversions = sum(previous > index for previous in ordered)
                expanded.append((cost + stop_cost(stop, queue, inversions, not stops),
                                 (*ordered, index), (*stops, stop), arrival + wait + queue.load.visit_seconds,
                                 tuple(key for key in remaining if key != facility)))
        beam = nsmallest(BEAM_WIDTH, expanded, key=lambda candidate: (round(candidate[0], 6), candidate[1]))
        if not beam:
            return None
    return beam[0][2]


def course_score(stops, queues, rank):
    order = tuple(rank[stop.facility_id] for stop in stops)
    pressures = [arrival_pressure(stop, queues[stop.facility_id]) for stop in stops]
    user_time = sum(stop.walk_seconds + stop.wait_seconds for stop in stops)
    inversions = sum(first > second for index, first in enumerate(order) for second in order[index + 1:])
    # 새 배정이 곧바로 영향을 주는 첫 구간과 나머지 방문의 혼잡을 평가한다.
    cost = (.5 * (user_time + 12 * inversions)
            + 1350 * pressures[0] ** 2
            + 220 * sum(pressure ** 2 for pressure in pressures))
    return round(cost, 6), order


def reward_dispersion_score(stops, queues, rank):
    """보상 코스는 지금 향하는 시설의 대기와 대기열 포화에 더 큰 비용을 둔다."""
    order = tuple(rank[stop.facility_id] for stop in stops)
    first = stops[0]
    queue = queues[first.facility_id]
    excess = max(0, queue.at(first.arrival_seconds) - queue.load.capacity * .75)
    route_time = sum(stop.walk_seconds + stop.wait_seconds for stop in stops)
    preference_cost = 8 * sum(abs(index - preferred) for index, preferred in enumerate(order))
    cost = 5 * first.wait_seconds + 6 * excess * queue.load.seconds_per_guest + route_time + preference_cost
    return round(cost, 6), order


def choose_order(preferred, travel, queues, *, origin=None, score_course=course_score, excluded_orders=()):
    """작은 코스는 전수 평가하고 큰 코스는 제한된 폭으로 순열을 탐색한다."""
    rank = {facility: index for index, facility in enumerate(preferred)}
    if len(preferred) > EXACT_STOP_LIMIT:
        return beam_order(preferred, travel, queues, rank, origin, excluded_orders)
    best = None
    for order in permutations(preferred):
        if order in excluded_orders:
            continue
        stops = evaluate_order(order, travel, queues, origin=origin)
        if not stops:
            continue
        score = score_course(stops, queues, rank)
        if best is None or score < best[0]:
            best = score, stops
    return best[1] if best else None
