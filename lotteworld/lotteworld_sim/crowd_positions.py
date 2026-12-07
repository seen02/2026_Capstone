"""공용 보행객은 원래 이동 시각을 유지하면서 주변 사람을 비켜 간다."""
from collections import defaultdict
from functools import lru_cache
from math import dist


MIN_SPACING_M = 1.24
CELL_M = 4
SIDE_OFFSETS_M = (0, .65, -.65, 1.3, -1.3, 1.95, -1.95, 2.6, -2.6)
COMPACT_STATES = {'queued', 'joining_queue', 'advancing_queue', 'walking_to_board', 'boarding'}


def sweep_cells(start, end, size, margin=0):
    left, right = sorted((start[0], end[0]))
    top, bottom = sorted((start[1], end[1]))
    return ((x, z) for x in range(int((left - margin) // size), int((right + margin) // size) + 1)
            for z in range(int((top - margin) // size), int((bottom + margin) // size) + 1))


class SweepGrid:
    def __init__(self):
        self.cells = defaultdict(set)
        self.motion = {}
        self.coverage = {}

    def set(self, key, start, end, portion, radius):
        for index in self.coverage.get(key, ()):
            self.cells[index].discard(key)
        cells = tuple(sweep_cells(start, end, CELL_M))
        for index in cells:
            self.cells[index].add(key)
        self.coverage[key] = cells
        self.motion[key] = start, end, portion, radius

    def near(self, key, start, end, margin):
        candidates = set()
        for index in sweep_cells(start, end, CELL_M, margin):
            candidates.update(self.cells.get(index, ()))
        candidates.discard(key)
        return (self.motion[other] for other in candidates)


class CrowdPositions:
    def __init__(self, routes, scale):
        self.routes = routes
        self.spacing = max(MIN_SPACING_M, 2 * routes.radius)
        self.scale = scale
        self.time = None
        self.points = {}
        self.references = {}
        self.trails = {}
        self.exits = {}
        self.radii = {}
        self.ended = {}
        self._open_tile = lru_cache(maxsize=8192)(self._open_tile)

    def frame(self, now, people, exits, reserved=()):
        if now == self.time and people.keys() == self.references.keys():
            return self.points, self.trails
        previous_time = self.time
        elapsed = now - previous_time if previous_time is not None else 0
        if elapsed < 0 or elapsed > 1.2 * self.scale:
            self.points, self.references, self.trails, self.ended = {}, {}, {}, {}
            elapsed = 0
        sweeps = SweepGrid()
        radii = {key: (self.routes.radius if row[1] in COMPACT_STATES else self.spacing / 2)
                 for key, row in people.items()}
        positions = {key: (self.points.get(key, row[0]) if not elapsed and key not in reserved else row[0])
                     for key, row in people.items()}
        for key, reference in positions.items():
            start = (self.references if key in reserved else self.points).get(key, reference)
            sweeps.set(key, start, reference, 1, radii[key])

        ended = {key: row for key, row in self.ended.items() if now - row['hidden_at'] <= self.scale * 1.2}
        for key, point in self.points.items():
            if key in people:
                continue
            exit_at, end = self.exits.get(key, (None, point))
            if exit_at is not None and elapsed > 0 and previous_time < exit_at <= now:
                hidden_at = exit_at
                sweeps.set(key, point, end, (exit_at - previous_time) / elapsed, self.radii[key])
            else:
                hidden_at, end = now, point
                sweeps.set(key, point, point, 1, self.radii[key])
            ended[key] = {'point': end, 'hidden_at': hidden_at,
                          'walk_trail': self._history(key, previous_time, point, hidden_at, end)}

        trails = {}
        keys = list(people)
        if elapsed > 0 and int(now / elapsed) % 2:
            keys.reverse()
        for key in keys:
            reference, _, course = people[key]
            if key in reserved or not elapsed or key not in self.points:
                trails[key] = course
                continue
            start = self.points[key]
            previous_reference = self.references[key]
            advance = dist(previous_reference, reference)
            destination = self._sidestep(key, start, previous_reference, reference, advance, radii[key], sweeps)
            positions[key] = destination
            sweeps.set(key, start, destination, 1, radii[key])
            if self._public(start, destination):
                trails[key] = self._history(key, previous_time, start, now, destination)
            else:
                trails[key] = course

        self.time, self.points, self.trails = now, positions, trails
        self.references = {key: row[0] for key, row in people.items()}
        self.exits, self.radii = exits, radii
        self.ended = {key: row for key, row in ended.items() if key not in people}
        return positions, trails

    def _history(self, key, start_time, start, end_time, end):
        recent = [row for row in self.trails.get(key, ()) if end_time - row[0] <= self.scale * 1.2
                  and row[0] <= start_time]
        if not recent or recent[-1] != [start_time, *start]:
            recent.append([start_time, *start])
        return [*recent, [end_time, *end]]

    def _sidestep(self, key, start, previous, reference, advance, radius, sweeps):
        if advance < .05:
            return reference
        side_x = -(reference[1] - previous[1]) / advance
        side_z = (reference[0] - previous[0]) / advance
        old_offset = (start[0] - previous[0]) * side_x + (start[1] - previous[1]) * side_z
        preferred = max(0, abs(old_offset) - .65) * (1 if old_offset >= 0 else -1)
        for offset in sorted(SIDE_OFFSETS_M, key=lambda amount: abs(amount - preferred)):
            candidate = (reference[0] + side_x * offset, reference[1] + side_z * offset)
            if dist(start, candidate) < min(advance / 2, .4):
                continue
            nearby = sweeps.near(key, start, candidate, self.spacing)
            if self._clear(start, candidate, nearby, radius) and self._public(start, candidate):
                return candidate
        # 갈림길이 막혀도 이전 좌표에 붙들어 두지 않고 서버의 보행 경로를 이어 간다.
        return reference

    def _public(self, a, b):
        if all(self._open_tile(x, z) for x, z in sweep_cells(a, b, 2)):
            return True
        return self.routes._public_segment_clear(a, b, margin=0)

    def _open_tile(self, x, z):
        point = (x * 2 + 1, z * 2 + 1)
        return self.routes._public_segment_clear(point, point, margin=2 ** .5)

    @staticmethod
    def _clear(point, target, nearby, radius):
        for start, end, portion, other_radius in nearby:
            dx, dz = point[0] - start[0], point[1] - start[1]
            ax = point[0] + (target[0] - point[0]) * portion - end[0]
            az = point[1] + (target[1] - point[1]) * portion - end[1]
            gap = radius + other_radius - 1e-8
            if min(dx, ax) >= gap or max(dx, ax) <= -gap or min(dz, az) >= gap or max(dz, az) <= -gap:
                continue
            vx, vz = ax - dx, az - dz
            length_sq = vx * vx + vz * vz
            t = max(0, min(1, -(dx * vx + dz * vz) / length_sq)) if length_sq else 0
            if (dx + t * vx) ** 2 + (dz + t * vz) ** 2 < gap * gap:
                return False
        return True
