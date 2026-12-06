from math import dist
import unittest
from unittest.mock import Mock

from lotteworld_sim.background import Motion
from lotteworld_sim.live_adoption import ComparisonRun, ComparisonVisitor, LiveAdoption
from lotteworld_sim.server import ScenarioStore
from lotteworld_sim.visitor_routes import PUBLIC_WALK_VARIANTS, Path


class LiveAdoptionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store = ScenarioStore()
        cls.options = {'map_hash': cls.store.value['hashes']['map'],
                       'ride_operations': cls.store.value['ride_operations']['facilities']}

    def test_open_queue_admits_arrivals_without_sending_them_around_the_park(self):
        now = [0.0]
        store = self.store
        promenade = Mock()
        run = ComparisonRun(store.continuous, store.routes, lambda: now[0], self.options, 100, promenade)
        key = 'atlantis'
        queue = run.queues[key]
        gate = run.gates[key]
        # 먼저 대기에 등록했지만 아직 입구로 돌아오지 않은 방문객들이다.
        run.interested[key].update(dict.fromkeys(range(1, 25)))
        queue.next_entry = 1
        arrivals = []
        for visitor_id in (25, 26):
            visitor = ComparisonVisitor(visitor_id, 0, 3600, phase='walking_to_queue', facility_id=key,
                                        motion=Motion(Path([gate]), 0, 0, 0))
            arrivals.append(visitor)
            queue.approaching_people += 1
            run._arrive_at_queue(0, visitor)
        promenade.assert_not_called()
        self.assertEqual(list(queue.entrance_waiters), arrivals)

        now[0] = (1 + run.walk_gap + .01) / run.time_scale
        run.advance()
        self.assertEqual(queue.members, arrivals)
        self.assertFalse(queue.entrance_waiters)
        self.assertEqual(set(run.interested[key]), set(range(1, 25)))
        self.assertEqual([visitor.walk_number for visitor in arrivals], [0, 0])

        pair = LiveAdoption(store.continuous, store.routes, self.options, lambda: now[0])
        stroll = pair.promenade(key, 0, at_queue=False)
        approach = tuple(run.routes.nodes[queue.paths.approach])
        self.assertEqual((stroll.points[0], stroll.points[-1]), (approach, approach))
        self.assertNotEqual(approach, gate)

    def test_bridge_lanes_stay_apart_on_the_island_forecourt(self):
        routes = self.store.routes
        x, z = routes.nodes[routes.bridge_landing]
        boundary = routes.nodes[routes.boundary]
        length = dist((x, z), boundary)
        dx, dz = (boundary[0] - x) / length, (boundary[1] - z) / length
        for variant in range(PUBLIC_WALK_VARIANTS):
            inbound = routes.bridge_crossing(variant, entering=True)
            outbound = routes.bridge_crossing(variant, entering=False)
            for path, sign, inner in ((inbound, -1, inbound.points[-1]), (outbound, 1, outbound.points[0])):
                self.assertAlmostEqual((inner[0] - x) * dx + (inner[1] - z) * dz, -12)
                for px, pz in path.points:
                    self.assertGreater(sign * ((pz - z) * dx - (px - x) * dz), 1)

    def test_matched_admissions_and_moving_crowds_keep_the_park_populated(self):
        store = self.store
        now = [0.0]
        pair = LiveAdoption(store.continuous, store.routes, self.options, lambda: now[0])
        without, with_pass = (pair.snapshot(percent) for percent in (0, 100))
        self.assertEqual(without['clock'], with_pass['clock'])
        self.assertEqual(without['comparison']['atlantis_substitutions'], 0)
        for snapshot in (without, with_pass):
            self.assertEqual(snapshot['background']['target_people'], 1500)
            self.assertGreaterEqual(snapshot['background']['present_people'], 1475)
            self.assertLessEqual(snapshot['background']['present_people'], 1500)
        self.assertGreater(without['comparison']['arriving'], 0)
        self.assertGreater(without['comparison']['leaving'], 0)
        self.assertGreater(without['comparison']['queues']['comet-express']['nearby'],
                           with_pass['comparison']['queues']['comet-express']['nearby'])
        self.assertEqual(without['comparison']['trend'], with_pass['comparison']['trend'])
        first_trend = without['comparison']['trend']
        self.assertEqual(first_trend['window_seconds'], 300)
        self.assertLessEqual(first_trend['samples'][0][0], without['clock']['sim_time_s'] - 300)
        self.assertGreaterEqual(len(first_trend['samples']), 21)
        self.assertEqual(set(first_trend['samples'][-1][1]), set(without['comparison']['queues']))

        camera = {'position': [58, 615, 340], 'target': [58, 5, 125], 'zoom': 2.75}
        initial_revision = pair.camera_view()['revision']
        focus = pair.set_camera_view('comet-express', camera)
        self.assertEqual(focus['revision'], initial_revision + 1)
        self.assertEqual(pair.camera_view()['camera'], camera)
        self.assertEqual(pair.snapshot(100)['clock'], with_pass['clock'])

        def positions(snapshot):
            return {visitor['visitor_id']: visitor['point'] for visitor in snapshot['background']['visitors']}

        before = positions(without)
        nearby = set(pair.runs[0].interested['comet-express'])
        now[0] = 1.2
        after = positions(pair.snapshot(0))
        self.assertTrue(any(before[guest] != after[guest] for guest in nearby & after.keys()))

        now[0] = 600
        left, right = (pair.snapshot(percent) for percent in (0, 100))
        self.assertEqual(left['clock'], right['clock'])
        self.assertEqual(left['comparison']['atlantis_substitutions'], 0)
        self.assertGreater(right['comparison']['atlantis_substitutions'], 0)
        self.assertEqual(left['background']['entered_total'], right['background']['entered_total'])
        self.assertGreater(left['comparison']['trend']['samples'][0][0], first_trend['samples'][-1][0])
        self.assertEqual(left['comparison']['trend'], right['comparison']['trend'])
        for snapshot in (left, right):
            self.assertGreaterEqual(snapshot['background']['present_people'], 1475)
            self.assertLessEqual(snapshot['background']['present_people'], 1500)
            self.assertGreater(snapshot['background']['exited_total'], without['background']['exited_total'])
        left_run, right_run = pair.runs
        for guest_id in left_run.visitors.keys() & right_run.visitors.keys():
            a, b = left_run.visitors[guest_id], right_run.visitors[guest_id]
            self.assertEqual(a.entered_at_sim_s, b.entered_at_sim_s)
            original, actual = self.facilities(a), self.facilities(b)
            if original != actual:
                self.assertTrue(b.accepts_atlantis)
                self.assertEqual(original - actual, {'comet-express'})
                self.assertEqual(actual - original, {'atlantis'})

    def test_atlantis_replaces_comet_only_for_opted_in_guests_with_capacity(self):
        store = self.store
        run = ComparisonRun(store.continuous, store.routes, lambda: 0, self.options, 100, Mock())
        run.queues['comet-express'].approaching_people = 200
        visitor = ComparisonVisitor(1, 0, 3600, remaining=('comet-express', 'gyro-swing'),
                                    accepted=True, accepts_atlantis=True, walking_variant=1)
        run._seek_queue(0, visitor, run.routes.bridge_landing)
        self.assertEqual(visitor.facility_id, 'atlantis')
        self.assertEqual(visitor.remaining, ('gyro-swing',))
        self.assertEqual(run.atlantis_substitutions, 1)
        self.assertEqual(run.queues['atlantis'].approaching_people, 1)

        visitor.remaining = ('comet-express',)
        visitor.accepts_atlantis = False
        self.assertFalse(run._can_substitute_atlantis(visitor))
        visitor.accepts_atlantis = True
        visitor.completed_rides['atlantis'] = 1
        self.assertFalse(run._can_substitute_atlantis(visitor))
        visitor.completed_rides.clear()
        visitor.remaining = ('comet-express', 'atlantis')
        self.assertFalse(run._can_substitute_atlantis(visitor))
        visitor.remaining = ('comet-express',)
        run.queues['atlantis'].approaching_people = run.queues['atlantis'].capacity
        self.assertFalse(run._can_substitute_atlantis(visitor))
        run.queues['atlantis'].approaching_people = 0
        run.queues['comet-express'].approaching_people = 0
        self.assertFalse(run._can_substitute_atlantis(visitor))

    @staticmethod
    def facilities(visitor):
        return set(visitor.remaining) | visitor.completed_rides.keys() | ({visitor.facility_id} if visitor.facility_id else set())
