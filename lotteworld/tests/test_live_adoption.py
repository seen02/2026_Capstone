from math import dist
from itertools import combinations, pairwise
from random import Random
import unittest
from unittest.mock import Mock

from lotteworld_sim.background import Motion
from lotteworld_sim.crowd_positions import CrowdPositions
from lotteworld_sim.live_adoption import (
    ComparisonRun, ComparisonVisitor, LiveAdoption, PRESENTATION_START_SECONDS,
)
from lotteworld_sim.map_geometry import distance_to_segment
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
        run = ComparisonRun({**store.continuous, 'target_people': 0}, store.routes, lambda: now[0],
                            self.options, 100, promenade)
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
        anchor = run.stroll_nodes[0]
        stroll = pair.promenade(anchor, 0, at_queue=False)
        approach = tuple(run.routes.nodes[anchor])
        self.assertEqual((stroll.points[0], stroll.points[-1]), (approach, approach))
        self.assertNotEqual(approach, gate)

    def test_people_finished_at_the_same_ride_disperse_to_public_walks(self):
        store = self.store
        run = ComparisonRun(store.continuous, store.routes, lambda: 0, self.options, 100, Mock())
        run._walk = Mock()
        facility = 'comet-express'
        source = run.queues[facility].paths.exit_merge
        for visitor_id in range(1, len(run.stroll_nodes) + 1):
            visitor = ComparisonVisitor(visitor_id, 0, 3600, facility_id=facility)
            run._seek_queue(0, visitor, source)
            self.assertTrue(visitor.finished)
            self.assertIsNone(visitor.facility_id)
        anchors = {tuple(call.args[3].points[-1]) for call in run._walk.call_args_list}
        self.assertGreaterEqual(len(anchors), 6)
        for anchor in anchors:
            for queue in run.queues.values():
                self.assertGreaterEqual(dist(anchor, queue.paths.queue.points[2]), 25)
            self.assertGreaterEqual(dist(anchor, run.routes.nodes[run.routes.bridge_landing]), 25)

    def test_max_stay_starts_at_each_admission_in_both_conditions(self):
        pair = LiveAdoption(self.store.continuous, self.store.routes, self.options, lambda: 0)
        pair._advance_to(3)
        for run in pair.runs:
            self.assertGreater(len(run.visitors), 1)
            for visitor in run.visitors.values():
                self.assertEqual(visitor.max_stay_at_sim_s, visitor.entered_at_sim_s + 90 * 60)
                self.assertLess(visitor.leave_at_sim_s, visitor.max_stay_at_sim_s)
                self.assertFalse(visitor.expired)

    def test_max_stay_releases_and_refills_places_in_both_conditions(self):
        config = {**self.store.continuous, 'target_people': 100, 'comparison_max_stay_sim_s': 240}
        pair = LiveAdoption(config, self.store.routes, self.options, lambda: 0)
        pair._advance_to(13 * 60)
        for run in pair.runs:
            self.assertGreater(run.entered_total, config['target_people'])
            self.assertGreater(run.exited_total, 0)
            self.assertEqual(run.entered_total, len(run.visitors) + run.exited_total)
            self.assertLessEqual(len(run.visitors), config['target_people'])
            self.assertTrue(any(visitor.expired for visitor in run.visitors.values()))
            for queue in run.queues.values():
                self.assertGreaterEqual(queue.approaching_people, 0)
                self.assertLessEqual(len(queue.members), queue.capacity)
            for visitor in run.visitors.values():
                if visitor.expired:
                    self.assertGreaterEqual(pair.sim_time, visitor.max_stay_at_sim_s)
                    self.assertNotEqual(visitor.phase, 'walking_to_queue')

    def test_max_stay_abandons_walkers_and_releases_unentered_queue_places(self):
        store = self.store
        for phase in ('approach', 'nearby', 'returning', 'entrance_waiter', 'before_green_gate'):
            with self.subTest(phase=phase):
                clock = [0.0]
                run = ComparisonRun({**store.continuous, 'target_people': 0, 'time_scale': 1},
                                    store.routes, lambda: clock[0], self.options, 0, Mock())
                key = 'comet-express'
                queue = run.queues[key]
                gate = run.gates[key]
                visitor = ComparisonVisitor(1, 0, 0, max_stay_at_sim_s=.05,
                                            remaining=('atlantis',), public_speed_m_s=1.4)
                run.visitors[1] = visitor
                run.entered_total = 1
                run._schedule(visitor.max_stay_at_sim_s, run._expire_stay, visitor.visitor_id, priority=-1)
                route = run._public_path(visitor, run.stroll_nodes[0], gate)
                if phase == 'approach':
                    run._walk_to_queue(0, visitor, key, route, 0)
                elif phase == 'before_green_gate':
                    visitor.facility_id = key
                    run.interested[key][1] = None
                    visitor.motion = Motion(Path([gate]), 0, 0, 0)
                    run._enter_queue(0, visitor, queue)
                    self.assertGreater(visitor.queue_entry_at_sim_s, visitor.max_stay_at_sim_s)
                else:
                    visitor.facility_id = key
                    run.interested[key][1] = None
                    if phase == 'entrance_waiter':
                        queue.next_entry = 1
                        run._walk(0, visitor, 'walking_to_queue', Path([gate]), run._try_queue)
                    elif phase == 'returning':
                        run._walk(0, visitor, 'walking_to_queue', route, run._try_queue)
                    else:
                        run._walk(0, visitor, 'walking_to_queue', route, run._check_queue_wait)

                clock[0] = visitor.max_stay_at_sim_s
                before = visitor.motion.path.point_at(visitor.motion.distance_at(clock[0]))
                run.advance()
                self.assertTrue(visitor.expired)
                self.assertEqual(visitor.snapshot(clock[0])['state'], 'walking_to_exit')
                self.assertEqual(visitor.motion.path.points[0], before)
                self.assertEqual(queue.approaching_people, 0)
                self.assertFalse(any(not waiter.expired for waiter in queue.entrance_waiters))
                self.assertFalse(queue.members)
                self.assertFalse(run.interested[key])

                clock[0] = 1800
                run.advance()
                self.assertFalse(run.visitors)
                self.assertFalse(queue.entrance_waiters)
                self.assertEqual(run.exited_total, 1)
                self.assertFalse(visitor.completed_rides)
                self.assertEqual(run.completed_courses, 0)

    def test_max_stay_finishes_only_the_current_ride_after_entering_the_queue(self):
        store = self.store
        for wait_for_boarding in (False, True):
            with self.subTest(wait_for_boarding=wait_for_boarding):
                clock = [0.0]
                run = ComparisonRun({**store.continuous, 'target_people': 0, 'time_scale': 1},
                                    store.routes, lambda: clock[0], self.options, 100, Mock())
                key = 'comet-express'
                queue = run.queues[key]
                gate = run.gates[key]
                visitor = ComparisonVisitor(1, 0, 0, facility_id=key,
                                            remaining=('atlantis',), public_speed_m_s=1.4,
                                            motion=Motion(Path([gate]), 0, 0, 0))
                run.visitors[1] = visitor
                run.entered_total = 1
                run.interested[key][1] = None
                run._enter_queue(0, visitor, queue)
                if wait_for_boarding:
                    while visitor.phase != 'on_ride':
                        clock[0] += 1
                        self.assertLess(clock[0], 300)
                        run.advance()
                else:
                    clock[0] = visitor.queue_entry_at_sim_s
                run._schedule(clock[0], run._expire_stay, visitor.visitor_id, priority=-1)
                run.advance()
                self.assertTrue(visitor.expired)
                self.assertEqual(visitor.phase, 'on_ride' if wait_for_boarding else 'in_queue')

                clock[0] = 1800
                run.advance()
                self.assertEqual(visitor.completed_rides, {key: 1})
                self.assertEqual(run.completed_courses, 0)
                self.assertEqual(run.exited_total, 1)
                self.assertFalse(run.visitors)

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
                    side = (pz - z) * dx - (px - x) * dz
                    self.assertGreaterEqual(sign * side + 1e-8, routes.bridge_spacing_m / 2)

        ends = [routes.bridge_crossing(lane, entering=entering).points[0 if entering else -1]
                for entering in (False, True) for lane in range(routes.bridge_lane_count)]
        for a, b in combinations(ends, 2):
            self.assertGreaterEqual(dist(a, b) + 1e-8, routes.bridge_spacing_m)

    def test_ground_paths_keep_background_and_qr_characters_apart_between_frames(self):
        crowd = CrowdPositions(self.store.routes, 6)
        start, _ = crowd.frame(0, {1: ((71, 101), 'walking_to_queue', ()),
                                   'qr': ((73, 99), 'moving', ())}, {})
        end, trails = crowd.frame(2.4, {1: ((74.2, 101), 'walking_to_queue', ()),
                                        'qr': ((73, 102.2), 'moving', ())}, {})
        before = tuple(a - b for a, b in zip(start[1], start['qr']))
        after = tuple(a - b for a, b in zip(end[1], end['qr']))
        self.assertGreaterEqual(distance_to_segment((0, 0), before, after) + 1e-8, crowd.spacing)
        self.assertTrue(all(start[key] != end[key] for key in start))
        self.assertEqual(trails['qr'][-1], [2.4, *end['qr']])

    def test_published_walking_does_not_fall_behind_when_frames_are_late(self):
        crowd = CrowdPositions(self.store.routes, 6)
        for frame in range(8):
            now = 4.8 * frame
            point = (100 + 1.4 * now, 164)
            positions, _ = crowd.frame(now, {1: (point, 'walking_to_queue', ())}, {})
            self.assertEqual(positions[1], point)

    def test_waiting_visitors_choose_new_walkable_points_near_their_ride(self):
        routes = self.store.routes
        for key in ('comet-express', 'gyro-drop'):
            gate = routes.facilities[key].queue.points[1]
            current = previous = gate
            visited = {current}
            rng = Random(10)
            for _ in range(12):
                walk = routes.roaming_path(current, rng, lambda point: 0, around=gate, previous=previous)
                self.assertIsNotNone(walk)
                self.assertEqual(walk.points[0], current)
                self.assertNotIn(walk.points[-1], visited)
                for a, b in pairwise(walk.points):
                    self.assertTrue(routes._public_segment_clear(a, b, margin=0))
                previous, current = walk.points[-2:]
                visited.add(current)

    def test_full_queues_start_walking_before_the_gate_and_return_without_reserving(self):
        store = self.store
        pair = LiveAdoption(store.continuous, store.routes, self.options, lambda: 0)
        for run, key in zip(pair.runs, ('comet-express', 'gyro-drop')):
            queue = run.queues[key]
            gate = run.gates[key]
            queue.members[:] = [None] * queue.capacity
            origin = tuple(store.routes.nodes['west-castle'])
            visitor = ComparisonVisitor(1, 0, 3600, motion=Motion(Path([origin]), 0, 0, 0))
            run._walk = Mock()
            approach = store.routes.roaming_return(origin, gate)
            run._walk_to_queue(0, visitor, key, approach, 0)
            target = run._walk.call_args.kwargs['target']
            self.assertLess(target, approach.length)
            self.assertEqual(queue.approaching_people, 1)
            visitor.motion = Motion(approach, 0, 0, target)
            arrived = visitor.motion.end
            run._arrive_near_queue(arrived, visitor)
            self.assertEqual(queue.approaching_people, 0)
            self.assertIn(visitor.visitor_id, run.interested[key])
            walk, callback = run._walk.call_args.args[3:5]
            self.assertEqual(callback, run._check_queue_wait)
            self.assertEqual(walk.points[0], approach.point_at(target))
            self.assertNotEqual(walk.points[-1], walk.points[0])
            queue.members.pop()
            visitor.motion = Motion(walk, arrived, 0, walk.length)
            run._check_queue_wait(visitor.motion.end, visitor)
            self.assertTrue(run._has_queue_space(key))
            self.assertEqual(run._walk.call_args.args[4], run._arrive_back_at_queue)
            self.assertEqual(run._walk.call_args.args[3].points[0], walk.points[-1])
            self.assertEqual(run._walk.call_args.args[3].points[-1], gate)

    def test_first_to_reach_gate_gets_last_place_even_if_they_started_waiting_later(self):
        store = self.store
        now = [0.0]
        run = ComparisonRun({**store.continuous, 'target_people': 0, 'time_scale': 1}, store.routes,
                            lambda: now[0], self.options, 0, Mock())
        key = 'atlantis'
        queue = run.queues[key]
        # 입구 도착 순서만 검사하도록 차량 운행을 제외한다.
        del run.rides[key]
        queue.members[:] = [None] * (queue.capacity - 1)
        point = tuple(store.routes.nodes['west-castle'])
        slow, fast = (ComparisonVisitor(i, 0, 3600, facility_id=key, phase='walking_to_queue',
                                        public_speed_m_s=speed, motion=Motion(Path([point]), 0, 0, 0))
                      for i, speed in ((1, 1.15), (2, 1.65)))
        queue.approaching_people = 2
        run._arrive_near_queue(0, slow)
        run._arrive_near_queue(1, fast)
        self.assertTrue(run._has_queue_space(key))
        self.assertLess(slow.wait_started, fast.wait_started)
        self.assertLess(fast.motion.end, slow.motion.end)
        previous_return = slow.motion
        now[0] = fast.motion.end
        self.assertLess(now[0], previous_return.end)
        run.advance()
        self.assertIs(queue.members[-1], fast)
        self.assertFalse(run._has_queue_space(key))
        self.assertIsNot(slow.motion, previous_return)
        self.assertEqual(slow.motion.path.points[0], previous_return.path.point_at(previous_return.distance_at(now[0])))
        self.assertFalse(run.returning_to_queue[key])
        now[0] = previous_return.end
        run.advance()
        self.assertIs(queue.members[-1], fast)
        self.assertEqual(len(queue.members), queue.capacity)
        self.assertEqual(list(run.interested[key]), [slow.visitor_id])
        self.assertEqual(slow.wait_started, 0)
        self.assertGreater(slow.motion.end, now[0])

    def test_one_open_place_sends_only_two_nearby_walkers_toward_the_gate(self):
        store = self.store
        run = ComparisonRun({**store.continuous, 'target_people': 0}, store.routes, lambda: 0, self.options, 0, Mock())
        key = 'atlantis'
        queue = run.queues[key]
        queue.members[:] = [None] * (queue.capacity - 1)
        point = tuple(store.routes.nodes['west-castle'])
        visitors = [ComparisonVisitor(i, 0, 3600, facility_id=key, phase='walking_to_queue',
                                      motion=Motion(Path([point]), 0, 0, 0)) for i in range(1, 7)]
        queue.approaching_people = len(visitors)
        for visitor in visitors:
            run._arrive_near_queue(0, visitor)
        self.assertEqual(set(run.returning_to_queue[key]), {1, 2})
        self.assertEqual(set(run.interested[key]), {1, 2, 3, 4, 5, 6})
        self.assertTrue(run._has_queue_space(key))
        self.assertFalse(queue.entrance_waiters)

        queue.next_entry = 2
        arrival = ComparisonVisitor(10, 0, 3600, facility_id=key, phase='walking_to_queue',
                                    motion=Motion(Path([run.gates[key]]), 0, 0, 0))
        queue.approaching_people += 1
        run._arrive_at_queue(1, arrival)
        self.assertEqual(list(queue.entrance_waiters), [arrival])
        self.assertFalse(run.returning_to_queue[key])
        self.assertFalse(run._has_queue_space(key))

    def test_server_spaces_visitors_in_the_same_lane_and_removes_them_at_the_far_end(self):
        store = self.store
        now = [0.0]
        config = {**store.continuous, 'time_scale': 1, 'target_people': 0}
        run = ComparisonRun(config, store.routes, lambda: now[0], self.options, 100, Mock())
        anchor = run.stroll_nodes[0]
        point = run.routes.nodes[anchor]
        lane_count = run.routes.bridge_lane_count
        visitors = [ComparisonVisitor(1 + index * lane_count, 0, 0, walking_variant=0,
                                      public_speed_m_s=speed, finished=True,
                                      motion=Motion(Path([point]), 0, 0, 0))
                    for index, speed in enumerate((1.2, 1.6, 1.4, 1.35))]
        for visitor in visitors:
            run.visitors[visitor.visitor_id] = visitor
            run._stroll(now[0], visitor, anchor)

        steps = tuple(run.bridge_exit_slots[0])
        self.assertEqual(len(steps), len(visitors))
        self.assertTrue(all(b - a + 1e-8 >= run.routes.bridge_headway_s for a, b in zip(steps, steps[1:])))
        crossing = run.routes.bridge_crossing(0, entering=False)
        now[0] = steps[-1] + 1
        run.advance()
        bridge_positions = [visitor.motion.path.point_at(visitor.motion.distance_at(now[0])) for visitor in visitors]
        for a, b in combinations(bridge_positions, 2):
            self.assertGreaterEqual(dist(a, b) + 1e-8, run.routes.bridge_spacing_m)

        for frame_time in (now[0], now[0] + .8, now[0] + 1.6):
            now[0] = frame_time
            published = run.space_pedestrians(run.snapshot(with_motion=True))
            for row in published['background']['visitors']:
                walker = run.visitors[row['visitor_id']]
                self.assertEqual(row['point'], walker.motion.path.point_at(walker.motion.distance_at(frame_time)))

        first_exit = min(visitor.exit_at_sim_s for visitor in visitors)
        first = next(visitor for visitor in visitors if visitor.exit_at_sim_s == first_exit)
        now[0] = first_exit - .01
        run.advance()
        pose = first.snapshot(now[0], 1)
        self.assertEqual(pose['exit_at_sim_s'], first_exit)
        self.assertLess(dist(pose['point'], crossing.points[-1]), .02)
        self.assertEqual(run.exited_total, 0)
        now[0] = first_exit
        run.advance()
        self.assertNotIn(first.visitor_id, run.visitors)
        self.assertEqual(run.exited_total, 1)
        now[0] = max(visitor.exit_at_sim_s for visitor in visitors)
        run.advance()
        self.assertEqual(run.exited_total, len(visitors))

    def test_both_runs_admit_the_same_initial_preferences_up_to_six_rides(self):
        store = self.store
        pair = LiveAdoption(store.continuous, store.routes, self.options, lambda: 0)
        without, with_pass = pair.runs
        for run in pair.runs:
            run.admit = Mock(wraps=run.admit)
        pair._advance_to(300)
        self.assertGreater(without.admit.call_count, 256)
        self.assertEqual(without.admit.call_args_list, with_pass.admit.call_args_list)
        choices = set()
        for call in without.admit.call_args_list:
            _, guest, _, _, _, scenic = call.args
            self.assertEqual(len(guest.preferred), len(set(guest.preferred)))
            if not scenic:
                choices.add(len(guest.preferred))
        self.assertEqual(choices, {2, 3, 4, 5, 6})

    def test_each_run_refills_only_its_own_vacancy_and_keeps_the_same_next_guest(self):
        store = self.store
        pair = LiveAdoption({**store.continuous, 'target_people': 1}, store.routes, self.options, lambda: 0)
        left, right = pair.runs
        for run in pair.runs:
            run.admit = Mock(wraps=run.admit)
        pair._advance_to(1)
        for run, leave_at in ((left, 1000), (right, 0)):
            run.visitors[1].remaining = ()
            run.visitors[1].leave_at_sim_s = leave_at
        pair._advance_to(700)
        self.assertEqual((left.entered_total, left.exited_total, set(left.visitors)), (1, 0, {1}))
        self.assertEqual((right.entered_total, right.exited_total, set(right.visitors)), (2, 1, {2}))
        pair._advance_to(1600)
        self.assertEqual((left.entered_total, left.exited_total, set(left.visitors)), (2, 1, {2}))
        self.assertGreater(left.admit.call_args_list[1].args[0], right.admit.call_args_list[1].args[0])
        self.assertEqual(left.admit.call_args_list[1].args[1:], right.admit.call_args_list[1].args[1:])

    def test_independent_admissions_and_moving_crowds_keep_the_park_populated(self):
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

        now[0] = pair.started + (120 * 60 - pair.start_sim_s) / store.continuous['time_scale']
        left, right = (pair.snapshot(percent) for percent in (0, 100))
        self.assertEqual(left['clock'], right['clock'])
        self.assertEqual(left['comparison']['atlantis_substitutions'], 0)
        facilities = set(store.routes.facilities)
        self.assertEqual(len(facilities), 6)
        self.assertEqual(left['comparison']['reward_substitutions'], dict.fromkeys(facilities, 0))
        substitutions = right['comparison']['reward_substitutions']
        self.assertGreater(sum(substitutions.values()), 0)
        self.assertEqual(substitutions, {key: pair.runs[1].reward_substitutions[key] for key in facilities})
        self.assertNotEqual(left['background']['entered_total'], right['background']['entered_total'])
        self.assertGreater(left['comparison']['trend']['samples'][0][0], first_trend['samples'][-1][0])
        self.assertEqual(left['comparison']['trend'], right['comparison']['trend'])
        for snapshot, initial in ((left, without), (right, with_pass)):
            self.assertGreaterEqual(snapshot['background']['present_people'], 1475)
            self.assertLessEqual(snapshot['background']['present_people'], 1500)
            for key in facilities:
                self.assertGreater(snapshot['rides'][key]['dispatch_count'], initial['rides'][key]['dispatch_count'], key)
                self.assertTrue(any(v['completed_rides'].get(key) for v in snapshot['background']['visitors']), key)
            self.assertGreater(snapshot['background']['exited_total'], initial['background']['exited_total'])
            self.assertEqual(snapshot['background']['entered_total'],
                             snapshot['background']['present_people'] + snapshot['background']['exited_total'])
        left_run, right_run = pair.runs
        self.assertTrue(any(v.used_alternative for v in right_run.visitors.values()))
        self.assertFalse(any(v.used_alternative for v in left_run.visitors.values()))
        for guest_id in left_run.visitors.keys() & right_run.visitors.keys():
            a, b = left_run.visitors[guest_id], right_run.visitors[guest_id]
            self.assertAlmostEqual(a.leave_at_sim_s - a.entered_at_sim_s, b.leave_at_sim_s - b.entered_at_sim_s)
            self.assertAlmostEqual(a.max_stay_at_sim_s - a.entered_at_sim_s,
                                   b.max_stay_at_sim_s - b.entered_at_sim_s)
            if a.expired or b.expired:
                # 입구 도착 전 체류가 끝나면 대체 추천 없이도 진행 중이던 시설이 빠진다.
                continue
            original, actual = self.facilities(a), self.facilities(b)
            if original != actual:
                self.assertTrue(b.used_alternative)
                self.assertTrue(b.accepts_alternative)
                self.assertEqual(len(original - actual), 1)
                self.assertEqual(len(actual - original), 1)
                self.assertLessEqual(original | actual, facilities)

    def test_baseline_reads_the_same_clock_without_restarting_the_reward_run(self):
        store = self.store
        config = {**store.continuous, 'target_people': 12, 'time_scale': 11}
        now = [0.0]
        pair = LiveAdoption(config, store.routes, self.options, lambda: now[0],
                            start_sim_s=PRESENTATION_START_SECONDS)
        initial = pair.snapshot(100)
        self.assertAlmostEqual(initial['clock']['sim_time_s'], PRESENTATION_START_SECONDS)
        now[0] += 10
        advanced = pair.snapshot(100)
        self.assertGreater(advanced['clock']['sim_time_s'], PRESENTATION_START_SECONDS)
        baseline = pair.snapshot(0)
        self.assertNotEqual(baseline['run_id'], initial['run_id'])
        self.assertEqual(baseline['clock'], advanced['clock'])
        now[0] += 90
        pair.advance()
        reopened = pair.snapshot(0)
        reward = pair.snapshot(100)
        self.assertEqual(reopened['run_id'], baseline['run_id'])
        self.assertEqual(reward['run_id'], initial['run_id'])
        self.assertEqual(reopened['clock'], reward['clock'])
        self.assertGreater(reward['clock']['sim_time_s'], advanced['clock']['sim_time_s'])

    def test_reward_replaces_the_busiest_planned_ride_with_a_less_crowded_ride(self):
        store = self.store
        run = ComparisonRun(store.continuous, store.routes, lambda: 0, self.options, 100, Mock())
        for key in ('comet-express', 'arcana-ride'):
            queue = run.queues[key]
            queue.members[:] = [None] * queue.capacity
        run.queues['arcana-ride'].approaching_people = 300
        candidates = set(run.facility_ids) - {'comet-express', 'arcana-ride'}
        for i in range(1, len(candidates) + 1):
            visitor = ComparisonVisitor(i, 0, 3600, remaining=('comet-express', 'arcana-ride'),
                                        accepted=True, accepts_alternative=True, walking_variant=i)
            run._seek_queue(0, visitor, run.routes.bridge_landing)
            self.assertEqual(visitor.remaining, ('comet-express',))
            self.assertTrue(visitor.used_alternative)
            self.assertIsNone(run._reward_alternative(visitor, 'comet-express'))

        self.assertEqual(run.reward_substitutions, dict.fromkeys(candidates, 1))
        for key in candidates:
            self.assertEqual(run.queues[key].approaching_people, 1)

    def test_all_six_rides_can_be_replaced_by_any_other_eligible_ride(self):
        store = self.store
        run = ComparisonRun(store.continuous, store.routes, lambda: 0, self.options, 100, Mock())
        self.assertEqual(len(run.facility_ids), 6)
        for crowded in run.facility_ids:
            for spare in run.facility_ids:
                if spare == crowded:
                    continue
                with self.subTest(crowded=crowded, spare=spare):
                    for key, queue in run.queues.items():
                        queue.approaching_people = 0
                        queue.members[:] = [] if key == spare else [None] * queue.capacity
                    visitor = ComparisonVisitor(1, 0, 3600, remaining=(crowded,), walking_variant=0,
                                                accepted=True, accepts_alternative=True)
                    run._seek_queue(0, visitor, run.routes.bridge_landing)
                    self.assertEqual(visitor.facility_id, spare)
                    self.assertEqual(visitor.remaining, ())
                    self.assertTrue(visitor.used_alternative)
                    self.assertEqual(run.queues[spare].approaching_people, 1)

    def test_reward_keeps_planned_rides_when_the_visitor_or_facility_is_ineligible(self):
        store = self.store
        run = ComparisonRun(store.continuous, store.routes, lambda: 0, self.options, 100, Mock())
        source = run.queues['comet-express']
        source.members[:] = [None] * source.capacity
        visitor = ComparisonVisitor(1, 0, 3600, remaining=('comet-express', 'gyro-swing'))
        self.assertIsNone(run._reward_alternative(visitor, 'comet-express'))
        visitor.accepts_alternative = True
        visitor.completed_rides = {'gyro-drop': 1, 'arcana-ride': 1, 'gyro-spin': 1}
        self.assertEqual(run._reward_alternative(visitor, 'comet-express'), 'atlantis')
        queue = run.queues['atlantis']
        queue.approaching_people = int(queue.capacity * .8)
        self.assertIsNone(run._reward_alternative(visitor, 'comet-express'))
        queue.approaching_people = 0
        visitor.completed_rides['atlantis'] = 1
        self.assertIsNone(run._reward_alternative(visitor, 'comet-express'))
        del visitor.completed_rides['atlantis']
        source.members.pop()
        self.assertGreater(run._projected_wait('comet-express'), 12 * 60)
        self.assertIsNone(run._reward_alternative(visitor, 'comet-express'))

    def test_operator_full_flag_counts_only_members_and_people_at_the_gate(self):
        store = self.store
        pair = LiveAdoption(store.continuous, store.routes, self.options, lambda: 0, start_sim_s=0)
        for run in pair.runs:
            key = 'gyro-drop'
            queue = run.queues[key]
            queue.approaching_people = queue.capacity * 2
            waiter = ComparisonVisitor(1, 0, 0)
            queue.entrance_waiters.extend([waiter] * (queue.capacity - 1))
            self.assertFalse(pair.snapshot(run.percent)['background']['queues'][key]['full'])
            queue.entrance_waiters.append(waiter)
            self.assertTrue(pair.snapshot(run.percent)['background']['queues'][key]['full'])

    def test_only_full_queues_are_replaced_even_when_an_open_ride_has_a_longer_wait(self):
        store = self.store
        run = ComparisonRun(store.continuous, store.routes, lambda: 0, self.options, 100, Mock())
        slow, fast = 'comet-express', 'gyro-drop'
        run.queues[slow].approaching_people = 300
        queue = run.queues[fast]
        queue.members[:] = [None] * (queue.capacity - 1)
        visitor = ComparisonVisitor(1, 0, 3600, remaining=(slow, fast), walking_variant=0,
                                    accepted=True, accepts_alternative=True)
        self.assertIsNone(run._reward_alternative(visitor, fast))
        self.assertIsNone(run._reward_alternative(visitor, slow))
        queue.entrance_waiters.append(visitor)
        self.assertLess(run._projected_wait(fast), 12 * 60)
        self.assertIsNotNone(run._reward_alternative(visitor, fast))
        self.assertFalse(run._has_queue_space(fast))
        queue.entrance_waiters.clear()
        queue.members.append(None)
        run._seek_queue(0, visitor, run.routes.bridge_landing)
        self.assertEqual(visitor.remaining, (slow,))
        self.assertNotIn(visitor.facility_id, (slow, fast))
        self.assertTrue(visitor.used_alternative)

    def test_reward_redirects_a_roaming_visitor_without_leaving_a_queue_reservation(self):
        store = self.store
        run = ComparisonRun(store.continuous, store.routes, lambda: 0, self.options, 100, Mock())
        key = 'comet-express'
        queue = run.queues[key]
        queue.members[:] = [None] * queue.capacity
        run.queues['arcana-ride'].approaching_people = 200
        run.queues['gyro-spin'].approaching_people = 200
        run.interested[key].update(dict.fromkeys(range(1, 201)))
        point = run.gates[key]
        visitor = ComparisonVisitor(1, 0, 3600, facility_id=key, remaining=('gyro-swing', 'gyro-drop'),
                                    phase='walking_to_queue', motion=Motion(Path([point]), 0, 0, 0),
                                    accepted=True, accepts_alternative=True, wait_started=10)

        run._check_queue_wait(30, visitor)

        self.assertNotIn(visitor.visitor_id, run.interested[key])
        self.assertEqual(len(queue.members), queue.capacity)
        self.assertEqual(visitor.facility_id, 'atlantis')
        self.assertEqual(visitor.remaining, ('gyro-swing', 'gyro-drop'))
        self.assertEqual(visitor.total_wait, 20)
        self.assertEqual(visitor.motion.path.points[0], point)
        self.assertEqual(run.queues['atlantis'].approaching_people, 1)

    @staticmethod
    def facilities(visitor):
        return set(visitor.remaining) | visitor.completed_rides.keys() | ({visitor.facility_id} if visitor.facility_id else set())
