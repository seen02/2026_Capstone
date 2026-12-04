"""비교 시뮬레이션의 보행·대기·탑승 위치로 공간 분산을 계산한다."""
from collections import Counter, defaultdict
from dataclasses import dataclass
from math import ceil, floor

from .visitor_routes import Path, WALK_M_PER_S


CELL_METERS = 20
SAMPLE_SECONDS = 15


def cell(point):
    x, z = point
    return floor(x / CELL_METERS), floor(z / CELL_METERS)


@dataclass(frozen=True)
class FacilityLocations:
    slots: tuple[tuple[int, int], ...]
    entrance: tuple[int, int]
    boarding: tuple[int, int]
    unloading_path: Path


class SpatialLayout:
    def __init__(self, walk_paths, facility_paths):
        self.walk_paths = walk_paths
        self.facilities = {
            key: paths if isinstance(paths, FacilityLocations) else FacilityLocations(
                tuple(cell(paths.queue.point_at(offset)) for offset in reversed(paths.slots)),
                cell(paths.queue.points[1]), cell(paths.queue.points[-1]), paths.unloading,
            )
            for key, paths in facility_paths.items()
        }


def ticks(start, end):
    """시간 경계에 있는 사람을 양쪽 상태에 중복 집계하지 않는다."""
    return range(ceil(start / SAMPLE_SECONDS), ceil(end / SAMPLE_SECONDS))


class SpatialSamples:
    def __init__(self, layout):
        self.layout = layout
        self.by_tick = defaultdict(Counter)

    def _walk(self, path, start, end):
        for tick in ticks(start, end):
            distance = (tick * SAMPLE_SECONDS - start) * WALK_M_PER_S
            self.by_tick[tick][cell(path.point_at(distance))] += 1

    def walk(self, source, target, start, end):
        self._walk(self.layout.walk_paths[source, target], start, end)

    def visit(self, facility, arrival, boarding, end, seconds_per_guest):
        location = self.layout.facilities[facility]
        slots = location.slots
        for tick in ticks(arrival, boarding):
            remaining = boarding - tick * SAMPLE_SECONDS
            ahead = max(0, ceil(remaining / seconds_per_guest) - 1)
            point = slots[ahead] if ahead < len(slots) else location.entrance
            self.by_tick[tick][point] += 1
        unloading = max(boarding, end - location.unloading_path.length / WALK_M_PER_S)
        for tick in ticks(boarding, unloading):
            self.by_tick[tick][location.boarding] += 1
        self._walk(location.unloading_path, unloading, end)

    def summarize(self):
        person_samples = 0
        effective_sum = 0.0
        hotspot_samples = 0
        for counts in self.by_tick.values():
            people = sum(counts.values())
            # 역 심프슨 지수: 같은 인원이 고르게 있는 격자 수로 환산한다.
            effective_sum += people ** 3 / sum(count * count for count in counts.values())
            hotspot_samples += max(counts.values())
            person_samples += people
        return {
            "effective_cells": round(effective_sum / person_samples, 3) if person_samples else 0,
            "hotspot_percent": round(100 * hotspot_samples / person_samples, 3) if person_samples else 0,
        }
