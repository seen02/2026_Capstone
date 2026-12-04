"""운영자용 12시설 평면 배치와 같은 수요를 사용한 비교 실험."""
from functools import lru_cache
from heapq import heappop, heappush
from itertools import combinations
from math import dist
from random import Random
from threading import Lock

from .crowd_control import FacilityLoad, QueueForecast, choose_order
from .crowd_simulation import compare_demand
from .recommendation import require
from .spatial_crowd import FacilityLocations, SpatialLayout, cell
from .visitor_routes import Path, WALK_M_PER_S


WIDTH_M = 360
HEIGHT_M = 270
MARGIN_M = 15
GAP_M = 18
FACILITIES = tuple(f"{index:02}" for index in range(1, 13))
ENTRANCE = (24, 239)
RUN_LOCK = Lock()


def seeded_points(seed):
    random = Random(seed)
    points = [ENTRANCE]
    while len(points) <= len(FACILITIES):
        point = (random.randint(MARGIN_M, WIDTH_M - MARGIN_M), random.randint(MARGIN_M, HEIGHT_M - MARGIN_M))
        if all(dist(point, other) >= GAP_M for other in points):
            points.append(point)
    return tuple(points)


PRESETS = (
    {"id": "even", "name": "고른 배치", "points": (ENTRANCE, *((x, z) for z in (46, 122, 198) for x in (56, 134, 212, 290)))},
    {"id": "compact", "name": "입구 집중", "points": (ENTRANCE, *((x, z) for z in (147, 175, 203) for x in (49, 78, 107, 136)))},
    {"id": "split", "name": "두 구역", "points": (
        ENTRANCE, *((x, z) for z in (50, 91, 132) for x in (59, 99)),
        *((x, z) for z in (94, 135, 176) for x in (235, 275)),
    )},
) + tuple({"id": f"random-{seed}", "name": f"무작위 예시 {seed}", "points": seeded_points(seed)}
          for seed in (17, 29, 43))


def layout_spec(seed):
    return {"width": WIDTH_M, "height": HEIGHT_M, "margin": MARGIN_M, "gap": GAP_M,
            "facility_ids": FACILITIES, "presets": PRESETS, "seed": seed, "model_version": 1}


def validated_points(body):
    points = body.get("points") if isinstance(body, dict) else None
    require(isinstance(points, list) and len(points) == len(FACILITIES) + 1,
            "입구와 시설 12곳의 좌표가 필요합니다.")
    require(all(isinstance(point, list) and len(point) == 2 and all(type(value) is int for value in point)
                and MARGIN_M <= point[0] <= WIDTH_M - MARGIN_M
                and MARGIN_M <= point[1] <= HEIGHT_M - MARGIN_M for point in points),
            "각 점은 지도 안의 정수 미터 좌표여야 합니다.")
    require(all(dist(a, b) >= GAP_M for a, b in combinations(points, 2)),
            f"점 사이를 {GAP_M}m 이상 띄워 주세요.")
    return tuple(map(tuple, points))


def graph_edges(points):
    # 가브리엘 그래프: 지름 원 내부나 경계에 제3의 점이 있는 간선은 생략한다.
    return tuple((i, j) for i, j in combinations(range(len(points)), 2)
                 if all((x - points[i][0]) * (x - points[j][0]) + (z - points[i][1]) * (z - points[j][1]) > 0
                        for k, (x, z) in enumerate(points) if k not in (i, j)))


def walking_paths(points, edges):
    neighbors = [[] for _ in points]
    for left, right in edges:
        length = dist(points[left], points[right])
        neighbors[left].append((right, length))
        neighbors[right].append((left, length))
    paths = {}
    ids = (None, *FACILITIES)
    for source in range(len(points)):
        distances = {source: 0.0}
        back = {}
        frontier = [(0.0, source)]
        while frontier:
            distance, node = heappop(frontier)
            if distance != distances[node]:
                continue
            for next_node, length in neighbors[node]:
                candidate = distance + length
                if candidate + 1e-9 < distances.get(next_node, float("inf")):
                    distances[next_node] = candidate
                    back[next_node] = node
                    heappush(frontier, (candidate, next_node))
        require(len(distances) == len(points), "모든 점을 연결할 수 없습니다.")
        for target in range(1, len(points)):
            if target == source:
                continue
            nodes = [target]
            while nodes[-1] != source:
                nodes.append(back[nodes[-1]])
            paths[ids[source], ids[target]] = Path(points[node] for node in reversed(nodes))
    return paths


def layout_inputs(points):
    edges = graph_edges(points)
    paths = walking_paths(points, edges)
    travel = {key: path.length / WALK_M_PER_S for key, path in paths.items()}
    loads, locations = {}, {}
    capacities = (110, 130, 110, 120, 130, 120)
    service = (3.8, 8.9, 3.4, 4.5, 6.3, 9.4)
    durations = (180, 220, 130, 160, 230, 160)
    for index, (key, point) in enumerate(zip(FACILITIES, points[1:])):
        profile = index % len(capacities)
        capacity = capacities[profile]
        loads[key] = FacilityLoad(capacity, service[profile], durations[profile], .30 * capacity)
        x, z = point
        slots = tuple(cell((x + (number % 12 - 5.5) * .95, z + (number // 12 - 5.5) * .95))
                      for number in range(capacity))
        locations[key] = FacilityLocations(slots, cell((x, z + 9)), cell(point), Path([point]))
    return edges, loads, travel, SpatialLayout(paths, locations)


@lru_cache(maxsize=12)
def calculate_layout(points, seed):
    edges, loads, travel, layout = layout_inputs(points)
    result = compare_demand(loads, travel, seed, layout=layout)
    example = choose_order(FACILITIES, travel, {key: QueueForecast(load) for key, load in loads.items()})
    return {"points": points, "edges": edges, "seed": seed, "seed_count": result["seed_count"],
            "arrival_window_seconds": result["arrival_window_seconds"],
            "example_order": [stop.facility_id for stop in example],
            "scenarios": [{key: row[key] for key in ("guest_count", "gain_summary", "condition_average")}
                          for row in result["scenarios"]]}


def run_layout(body, seed):
    points = validated_points(body)
    require(RUN_LOCK.acquire(blocking=False), "다른 배치를 계산 중입니다. 잠시 뒤 다시 계산해 주세요.", "experiment_busy")
    try:
        return calculate_layout(points, seed)
    finally:
        RUN_LOCK.release()
