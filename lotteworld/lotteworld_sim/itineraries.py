"""QR 코스의 견적, 시작·진행·취소와 보상 집계."""
from collections import Counter
from dataclasses import dataclass, replace
from threading import Lock
from uuid import uuid4

from .crowd_control import FacilityLoad, QueueForecast, choose_order, evaluate_order
from .crowd_simulation import ADOPTION_INITIAL_QUEUE_FRACTION, compare_adoption, compare_demand
from .recommendation import require
from .reward_catalog import REWARD_IDS
from .spatial_crowd import SpatialLayout
from .visitor_routes import PUBLIC_WALK_VARIANTS, WALK_M_PER_S


OFFER_HOLD_REAL_SECONDS = 30


@dataclass
class Itinerary:
    id: str
    preferred: tuple
    paths: dict
    travel: dict
    stops: tuple
    phase: str = "offered"
    index: int = 0
    started_at: float = 0.0
    shift_seconds: float = 0.0
    reward_id: str | None = None
    offer_until_sim_s: float = 0.0

    def public(self):
        completed = self.phase in ("completed", "finished")
        return {"id": self.id, "phase": self.phase, "preferred": self.preferred,
                "index": self.index, "reward_id": self.reward_id,
                "reward_status": "earned" if completed else "pending" if self.reward_id else "unselected",
                "can_continue": self.phase == "completed",
                "stops": [{"facility_id": stop.facility_id, "walk_seconds": round(stop.walk_seconds),
                           "estimated_wait_seconds": round(stop.wait_seconds),
                           "estimated_load_percent": round(100 * stop.load_ratio)}
                          for stop in self.stops]}


class Itineraries:
    def __init__(self, background):
        self.background = background
        self.from_exits = {}
        self.path_lock = Lock()
        self.selected = Counter()
        self.earned = Counter()
        self.cancelled = Counter()
        self.expired = Counter()
        self.experiment_lock = Lock()
        self.experiment = None

    def loads(self, *, initial_queue_fraction=None):
        background = self.background
        with background.lock:
            now = background._advance() if initial_queue_fraction is None else 0
            loads = {}
            for key, ride in background.rides.items():
                queue = background.queues[key]
                initial_people = (len(queue.members) + queue.approaching_people if initial_queue_fraction is None
                                  else initial_queue_fraction * queue.capacity)
                loads[key] = FacilityLoad(
                    queue.capacity, background.queue_times[key][1] / ride.seats,
                    (ride.settings["boarding_and_check_seconds"] + ride.settings["ride_seconds"]
                     + queue.paths.unloading.length / WALK_M_PER_S),
                    initial_people,
                )
            return now, loads

    def paths(self, origin, origin_facilities, facilities):
        routes = self.background.routes
        with self.path_lock:
            paths = {(None, key): path for key, path in routes.entrances_from_point(origin, origin_facilities).items()}
            for key in facilities:
                if key not in self.from_exits:
                    point = routes.facilities[key].unloading.points[-1]
                    self.from_exits[key] = routes.entrances_from_point(point, routes.facilities)
                paths.update({(key, target): self.from_exits[key][target]
                              for target in facilities if target != key and target in self.from_exits[key]})
        return paths

    @staticmethod
    def travel(paths):
        return {leg: path.length / WALK_M_PER_S for leg, path in paths.items()}

    def forecast(self, now, loads, sessions, exclude):
        bookings = {key: [] for key in loads}
        for other in sessions:
            route = other.get("itinerary")
            if other is exclude or route is None:
                continue
            if route.phase == "offered" and now < route.offer_until_sim_s:
                first = route.stops[0]
                if first.facility_id in loads:
                    bookings[first.facility_id].append(first.walk_seconds)
            elif route.phase == "active":
                for stop in route.stops[route.index + 1:]:
                    if stop.facility_id in loads:
                        bookings[stop.facility_id].append(max(0, route.started_at + route.shift_seconds
                                                             + stop.arrival_seconds - now))
        return {key: QueueForecast(load, bookings[key]) for key, load in loads.items()}

    def plan(self, session, facilities, sessions):
        current = session.get("itinerary")
        require(not session["walk"] and (current is None or current.phase == "offered"),
                "현재 코스를 먼저 마치거나 취소해 주세요.", "session_conflict")
        require(isinstance(facilities, list) and 1 <= len(facilities) <= len(self.background.facility_ids)
                and all(isinstance(key, str) and key in self.background.facility_ids for key in facilities)
                and len(set(facilities)) == len(facilities), "서로 다른 놀이기구를 한 개 이상 골라 주세요.")
        paths = self.paths(session["position"]["point"], facilities, facilities)
        now, loads = self.loads()
        require(all(key in loads for key in facilities), "현재 이용 가능한 놀이기구를 골라 주세요.", "route_unavailable")
        travel = self.travel(paths)
        stops = choose_order(facilities, travel, self.forecast(now, loads, sessions, session))
        require(stops, "선택한 놀이기구를 잇는 보행 경로를 찾을 수 없습니다.", "route_unavailable")
        offer_until = now + OFFER_HOLD_REAL_SECONDS * self.background.time_scale
        session["itinerary"] = Itinerary(f"course-{uuid4().hex}", tuple(facilities), paths, travel, stops,
                                        offer_until_sim_s=offer_until)
        session["route_preview"] = None
        session["offer"] = None
        session.pop("ended_itinerary_id", None)

    @staticmethod
    def current(session, route_id):
        route = session.get("itinerary")
        require(route is not None and route.id == route_id,
                "저장된 코스가 바뀌었어요. 현재 코스를 확인해 주세요.", "session_conflict")
        return route

    def reorder(self, session, route_id, facilities, sessions):
        route = self.current(session, route_id)
        require(route.phase == "offered", "출발하기 전 코스에서만 순서를 바꿀 수 있어요.", "session_conflict")
        require(isinstance(facilities, list) and len(facilities) == len(route.stops)
                and all(isinstance(key, str) for key in facilities)
                and set(facilities) == set(route.preferred), "선택한 놀이기구를 각각 한 번씩 넣어 주세요.")
        if tuple(facilities) == tuple(stop.facility_id for stop in route.stops):
            return
        now, loads = self.loads()
        require(all(key in loads for key in facilities),
                "운행 상태가 바뀌었어요. 코스를 다시 만들어 주세요.", "route_unavailable")
        stops = evaluate_order(facilities, route.travel, self.forecast(now, loads, sessions, session))
        require(stops, "이 방문 순서에 맞는 보행 경로를 찾을 수 없습니다.", "route_unavailable")
        session["itinerary"] = replace(route, id=f"course-{uuid4().hex}", stops=stops,
                                       offer_until_sim_s=now + OFFER_HOLD_REAL_SECONDS * self.background.time_scale)

    def start(self, session, route_id, reward_id, sessions):
        route = self.current(session, route_id)
        require(isinstance(reward_id, str) and reward_id in REWARD_IDS, "보상 굿즈 한 개를 골라 주세요.")
        if route.phase != "offered":
            require(route.reward_id == reward_id, "이미 다른 굿즈로 코스를 시작했어요.", "session_conflict")
            return
        now, loads = self.loads()
        require(all(stop.facility_id in loads for stop in route.stops),
                "운행 상태가 바뀌었어요. 코스를 다시 만들어 주세요.", "route_unavailable")
        route.stops = evaluate_order([stop.facility_id for stop in route.stops], route.travel,
                                     self.forecast(now, loads, sessions, session))
        self.start_leg(session, route)
        route.phase = "active"
        route.started_at = now
        route.reward_id = reward_id
        self.selected[reward_id] += 1

    def start_leg(self, session, route):
        stop = route.stops[route.index]
        previous = route.stops[route.index - 1].facility_id if route.index else None
        path = route.paths[previous, stop.facility_id]
        self.background.start_qr_visit(session["character_id"], stop.facility_id, path)
        session.update(phase="moving", walk={"retired": False}, revision=session["revision"] + 1,
                       active_visit_id=f"{route.id}-{route.index + 1}",
                       route_preview={"facility_id": stop.facility_id, "route": {
                           "facility_id": stop.facility_id, "status": "reachable",
                           "distance_m": path.length, "points": [list(point) for point in path.points],
                       }})

    def advance(self, session):
        route = session.get("itinerary")
        if route is None or route.phase != "active":
            return
        visit = self.background.qr_visit_state(session["character_id"])
        if visit["phase"] != "completed":
            return
        self.background.retire_qr_visit(session["character_id"])
        session.update(position=visit["position"], position_sim_time_s=visit["position_sim_time_s"],
                       revision=session["revision"] + visit["revision_delta"], walk=None, route_preview=None,
                       active_visit_id=None, phase="completed")
        route.index += 1
        if route.index == len(route.stops):
            route.phase = "completed"
            session["earned_rewards"][route.id] = route.reward_id
            self.earned[route.reward_id] += 1
            return
        stop = route.stops[route.index]
        route.shift_seconds = self.background.current_sim_time() + stop.walk_seconds - route.started_at - stop.arrival_seconds
        self.start_leg(session, route)

    def finish(self, session, route_id, restart_point, *, cancel):
        if route_id and session.get("ended_itinerary_id") == route_id:
            return
        route = self.current(session, route_id)
        require(cancel == (route.phase not in ("completed", "finished")),
                "코스의 현재 상태에서 이 작업을 할 수 없어요.", "session_conflict")
        if session["walk"]:
            self.background.retire_qr_visit(session["character_id"])
        if cancel and route.reward_id:
            self.cancelled[route.reward_id] += 1
        if not cancel:
            session["earned_rewards"].clear()
        session.update(character_id=f"character-{uuid4().hex}", position={"point": restart_point, "node_id": None},
                       position_sim_time_s=self.background.current_sim_time(), phase="awaiting_preferences",
                       walk=None, route_preview=None, active_visit_id=None, itinerary=None, offer=None,
                       completed_facilities=frozenset(), last_completed_facility=None, accepted_commands={},
                       preference_order=[], revision=session["revision"] + 1, ended_itinerary_id=route_id)

    def continue_visit(self, session, route_id):
        if route_id and session.get("ended_itinerary_id") == route_id:
            return
        route = self.current(session, route_id)
        require(route.phase == "completed", "코스를 모두 마치면 계속 이용할 수 있어요.", "session_conflict")
        session.update(phase="awaiting_preferences", itinerary=None, revision=session["revision"] + 1,
                       ended_itinerary_id=route_id)

    def end_visit(self, session, route_id):
        route = self.current(session, route_id)
        if route.phase == "finished":
            return
        require(route.phase == "completed", "코스를 모두 마친 뒤 이용을 종료할 수 있어요.", "session_conflict")
        route.phase = "finished"
        session.update(phase="finished", revision=session["revision"] + 1)

    def expire(self, session):
        route = session.get("itinerary")
        if route is not None and route.phase == "active":
            route.phase = "expired"
            self.expired[route.reward_id] += 1

    def totals(self):
        return {key: dict(getattr(self, key)) for key in ("selected", "earned", "cancelled", "expired")}

    def comparison(self, origin, seed, refresh=False):
        with self.experiment_lock:
            if self.experiment is not None and not refresh:
                return self.experiment
            now, loads = self.loads()
            require(loads, "비교에 사용할 운영 중인 시설이 없습니다.", "engine_unavailable")
            # 경로 행렬과 처리량·초기 대기열을 실제 시연 모형에서 읽고, 비교 이벤트는 별도로 실행한다.
            paths = self.paths(origin, loads, loads)
            travel = self.travel(paths)
            layout = SpatialLayout(paths, {key: self.background.routes.facilities[key] for key in loads})
            self.experiment = {**compare_demand(loads, travel, seed, layout=layout), "source_sim_time_s": now,
                               "source_run_id": self.background.run_id,
                               "initial_queues": {key: load.initial_people for key, load in loads.items()}}
            return self.experiment

    def adoption_comparison(self, seed):
        fraction = ADOPTION_INITIAL_QUEUE_FRACTION
        _, loads = self.loads(initial_queue_fraction=fraction)
        require(loads, "비교에 사용할 운영 중인 시설이 없습니다.", "engine_unavailable")
        routes = self.background.routes
        bridge = tuple(routes.visitor_path(routes.boundary, routes.bridge_landing, lane)
                       for lane in range(PUBLIC_WALK_VARIANTS))
        paths = self.paths(routes.nodes[routes.bridge_landing], loads, loads)
        result = compare_adoption(loads, self.travel(paths), seed, self.background.target,
                                  bridge_seconds=tuple(path.length / WALK_M_PER_S for path in bridge))
        return {**result, "facility_count": len(loads), "initial_queue_percent": round(100 * fraction)}
