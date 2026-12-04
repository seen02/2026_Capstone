"""같은 방문객이 기존 지도 또는 보상이 있는 Magic Pass를 이용하는 비교 실험."""
from collections import Counter
from dataclasses import dataclass, field, replace
from heapq import heapify, heappop, heappush
from math import ceil
from random import Random
from statistics import mean

from .crowd_control import QueueForecast, choose_order, course_score, evaluate_order
from .reward_catalog import PERSONAS, REWARDS
from .spatial_crowd import CELL_METERS, SAMPLE_SECONDS, SpatialSamples


ARRIVAL_WINDOW_SECONDS = 480
DEMAND_LEVELS = (120, 240, 480, 720, 1000, 1500)
REFERENCE_DEMAND = 240
SEED_COUNT = 3
AVERAGE_METRICS = ("participants", "mean_wait_minutes", "p95_wait_minutes", "peak_percent",
                   "crowded_facility_minutes", "effective_cells", "hotspot_percent")


@dataclass(frozen=True)
class Guest:
    time: int
    preferred: tuple
    persona: str
    reward: str
    affinity: float
    opt_in: float


def make_guests(seed, count, facilities, *, visit_counts=(2, 3, 3)):
    random = Random(seed)
    # 인기 시설 선호가 겹치는 도착 파동을 만든다. 두 실험에 같은 명단을 전달한다.
    popularity = {"comet-express": 6, "gyro-spin": 5, "gyro-drop": 4,
                  "atlantis": 3, "gyro-swing": 2, "arcana-ride": 1}
    guests = []
    for _ in range(count):
        persona, favorites = random.choice(PERSONAS)
        scores = {key: random.random() + max(0, .9 - .22 * favorites.index(key))
                  if key in favorites else random.random()
                  for key, _, _ in REWARDS}
        reward = max(scores, key=scores.get)
        remaining = list(facilities)
        selected = []
        for _ in range(min(len(remaining), random.choice(visit_counts))):
            ride = random.choices(remaining, weights=[popularity.get(key, 1) for key in remaining])[0]
            remaining.remove(ride)
            selected.append(ride)
        guests.append(Guest(random.randrange(ARRIVAL_WINDOW_SECONDS), tuple(selected), persona, reward,
                            min(scores[reward] / 1.9, 1), random.random()))
    return sorted(guests, key=lambda guest: guest.time)


@dataclass
class RouteDiagnostics:
    reviewed: int = 0
    changes: int = 0
    affected: set[int] = field(default_factory=set)
    walking_seconds: float = 0.0


def reservation_forecast(now, queues, pending, *, exclude=None):
    shifted = {facility: [] for facility in queues}
    for guest, itinerary in pending.items():
        if guest != exclude:
            for facility, eta in itinerary:
                shifted[facility].append(max(0.0, eta - now))
    return {key: QueueForecast(replace(queue.load, initial_people=queue.at(now)), shifted[key])
            for key, queue in queues.items()}


def remaining_plan(preferred, current, origin, travel, forecast, gain_threshold):
    remaining = set(current)
    ranked = tuple(key for key in preferred if key in remaining)
    candidate = choose_order(ranked, travel, forecast, origin=origin)
    if not candidate or tuple(stop.facility_id for stop in candidate) == current:
        return None
    present = evaluate_order(current, travel, forecast, origin=origin)
    rank = {key: index for index, key in enumerate(ranked)}
    if present is None or course_score(present, forecast, rank)[0] - course_score(candidate, forecast, rank)[0] > gain_threshold:
        return candidate
    return None


def simulate(guests, loads, travel, use_app, spatial_samples=None, *,
             replan_gain=None, diagnostics=None, surges=()):
    queues = {facility: QueueForecast(load) for facility, load in loads.items()}
    pending, routes = {}, {}
    choices = Counter()
    customer_mix = {persona: Counter() for persona, _ in PERSONAS}
    events = [(guest.time, index, "enter", 0) for index, guest in enumerate(guests)]
    events.extend((seconds, -1, "surge", index) for index, (seconds, _, _) in enumerate(surges))
    heapify(events)
    waits = []
    adopted = 0
    end = 0.0

    def depart(index, step, source, now):
        target, walk = routes[index][step]
        if spatial_samples is not None:
            spatial_samples.walk(source, target, now, now + walk)
        if diagnostics is not None:
            diagnostics.walking_seconds += walk
        heappush(events, (now + walk, index, "join", step))

    while events:
        now, index, event, step = heappop(events)
        if event == "surge":
            _, facility, people = surges[step]
            for _ in range(people):
                queues[facility].join(now)
            end = max(end, now)
            continue
        guest = guests[index]
        if event == "enter":
            if use_app and guest.opt_in < .25 + .60 * guest.affinity:
                forecast = reservation_forecast(now, queues, pending)
                proposed = choose_order(guest.preferred, travel, forecast)
                if not proposed:
                    raise ValueError("비교에 사용할 연결된 시설 경로가 없습니다.")
                routes[index] = [(stop.facility_id, stop.walk_seconds) for stop in proposed]
                pending[index] = [(stop.facility_id, now + stop.arrival_seconds) for stop in proposed]
                adopted += 1
                choices[guest.reward] += 1
                customer_mix[guest.persona][guest.reward] += 1
            else:
                # 지도만 보는 방문객은 혼잡 추천이나 후속 방문 예약 없이 선호 순서로 이동한다.
                routes[index] = [(facility, travel[previous, facility])
                                 for previous, facility in zip((None, *guest.preferred), guest.preferred)]
            depart(index, 0, None, now)
            continue

        if event == "replan":
            route = routes[index]
            origin = route[step - 1][0]
            existing = tuple(facility for facility, _ in route[step:])
            forecast = reservation_forecast(now, queues, pending, exclude=index)
            candidate = remaining_plan(guest.preferred, existing, origin, travel, forecast, replan_gain)
            if diagnostics is not None:
                diagnostics.reviewed += 1
            if candidate:
                route[step:] = [(stop.facility_id, stop.walk_seconds) for stop in candidate]
                pending[index] = [(stop.facility_id, now + stop.arrival_seconds) for stop in candidate]
                if diagnostics is not None:
                    diagnostics.changes += 1
                    diagnostics.affected.add(index)
            depart(index, step, origin, now)
            continue

        route = routes[index]
        facility, _ = route[step]
        wait = queues[facility].join(now)
        waits.append(wait)
        finish = now + wait + loads[facility].visit_seconds
        if spatial_samples is not None:
            spatial_samples.visit(facility, now, now + wait, finish, loads[facility].seconds_per_guest)
        end = max(end, finish)
        if step + 1 == len(route):
            pending.pop(index, None)
            del routes[index]
            continue
        next_step = step + 1
        if index in pending:
            remaining = pending[index][1:]
            shift = finish + route[next_step][1] - remaining[0][1]
            pending[index] = [(target, eta + shift) for target, eta in remaining]
            if replan_gain is not None and len(remaining) >= 2:
                heappush(events, (finish, index, "replan", next_step))
                continue
        depart(index, next_step, facility, finish)

    return queues, waits, adopted, choices, customer_mix, end


def summarize(run, sample_end):
    queues, waits, adopted, choices, mix, _ = run
    facilities = []
    for facility, queue in queues.items():
        # 실제 예약 도착 시각도 검사해 분 단위 표본 사이의 피크를 놓치지 않는다.
        samples = [queue.at(second) for second in range(0, sample_end + 1, 30)]
        peak = max(queue.people)
        crowded_minutes = sum(people >= queue.load.capacity * .8 for people in samples) / 2
        facilities.append({"facility_id": facility, "peak_people": round(peak, 1),
                           "peak_percent": round(100 * peak / queue.load.capacity, 1),
                           "crowded_minutes": crowded_minutes})
    return {"participants": adopted, "visits": len(waits),
            "mean_wait_minutes": round(sum(waits) / len(waits) / 60, 2),
            "p95_wait_minutes": round(sorted(waits)[ceil(len(waits) * .95) - 1] / 60, 2),
            "peak_percent": max(row["peak_percent"] for row in facilities),
            "crowded_facility_minutes": sum(row["crowded_minutes"] for row in facilities),
            "facilities": facilities, "reward_choices": dict(choices),
            "customer_mix": [{"customer": persona, "choices": dict(counts)} for persona, counts in mix.items()]}


def compare(loads, travel, seed, count=REFERENCE_DEMAND, *, layout=None):
    guests = make_guests(seed, count, tuple(loads))
    without_space = SpatialSamples(layout) if layout is not None else None
    with_space = SpatialSamples(layout) if layout is not None else None
    without = simulate(guests, loads, travel, False, without_space)
    with_reward = simulate(guests, loads, travel, True, with_space)
    end = ceil(max(without[-1], with_reward[-1]) / 30) * 30
    map_only = summarize(without, end)
    app_and_reward = summarize(with_reward, end)
    gains = {
        "wait_saved_per_guest_minutes": round((sum(without[1]) - sum(with_reward[1])) / (60 * count), 2),
        "peak_load_reduction_pp": round(map_only["peak_percent"] - app_and_reward["peak_percent"], 1),
        "crowded_minutes_reduction": map_only["crowded_facility_minutes"] - app_and_reward["crowded_facility_minutes"],
    }
    if layout is not None:
        map_only.update(without_space.summarize())
        app_and_reward.update(with_space.summarize())
        gains["effective_cells_increase"] = round(app_and_reward["effective_cells"] - map_only["effective_cells"], 3)
        gains["hotspot_reduction_pp"] = round(map_only["hotspot_percent"] - app_and_reward["hotspot_percent"], 3)
    return {"seed": seed, "guest_count": count, "sample_minutes": end / 60,
            "with_reward": app_and_reward, "without_reward": map_only, "gain": gains}


def compare_demand(loads, travel, seed, counts=DEMAND_LEVELS, *, layout=None):
    scenarios = []
    for count in counts:
        runs = [compare(loads, travel, seed + offset, count, layout=layout) for offset in range(SEED_COUNT)]
        gains = {}
        for metric in runs[0]["gain"]:
            values = [run["gain"][metric] for run in runs]
            digits = 3 if metric in ("effective_cells_increase", "hotspot_reduction_pp") else 2
            gains[metric] = {"mean": round(mean(values), digits), "min": min(values), "max": max(values)}
        scenario = {**runs[0], "gain_summary": gains}
        if layout is not None:
            scenario["condition_average"] = {
                condition: {metric: round(mean(run[condition][metric] for run in runs), 3)
                            for metric in AVERAGE_METRICS}
                for condition in ("without_reward", "with_reward")
            }
            scenario["spatial_average"] = {
                condition: {metric: scenario["condition_average"][condition][metric]
                            for metric in ("effective_cells", "hotspot_percent")}
                for condition in ("without_reward", "with_reward")
            }
        scenarios.append(scenario)
    reference = next((row for row in scenarios if row["guest_count"] == REFERENCE_DEMAND), scenarios[0])
    return {**reference, "scenarios": scenarios, "seed_count": SEED_COUNT,
            "arrival_window_seconds": ARRIVAL_WINDOW_SECONDS,
            "spatial_cell_m": CELL_METERS, "spatial_sample_seconds": SAMPLE_SECONDS}
