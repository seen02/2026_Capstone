import unittest
from collections import Counter
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

from lotteworld_sim.crowd_control import FacilityLoad, QueueForecast, choose_order, reward_dispersion_score
from lotteworld_sim.itineraries import OFFER_HOLD_REAL_SECONDS
from lotteworld_sim.crowd_simulation import Guest, RouteDiagnostics, compare, compare_adoption, compare_demand, simulate
from lotteworld_sim.recommendation import VERSION, RecommendationError
from lotteworld_sim.server import ScenarioStore
from lotteworld_sim.background import BackgroundRun
from lotteworld_sim.spatial_crowd import SpatialLayout, SpatialSamples
from lotteworld_sim.user_sessions import UserSessions
from lotteworld_sim.visitor_routes import Path


class CrowdPolicyTests(unittest.TestCase):
    def test_arrivals_at_the_eta_are_not_counted_twice_and_farther_arrivals_weigh_less(self):
        forecast = QueueForecast(FacilityLoad(20, 10, 90, 0), (10, 10, 11, 250, 251))
        self.assertEqual(forecast.at(10), 2)
        self.assertAlmostEqual(forecast.upcoming_pressure(10), 239 / 240)

    def test_future_wave_steers_first_stop_even_when_both_queues_are_empty(self):
        travel = {(None, "popular"): 10, (None, "quiet"): 10,
                  ("popular", "quiet"): 10, ("quiet", "popular"): 10}
        load = FacilityLoad(20, 1, 120, 0)
        preferred = ("popular", "quiet")
        queues = {key: QueueForecast(load) for key in preferred}
        self.assertEqual(choose_order(preferred, travel, queues)[0].facility_id, "popular")
        queues["popular"] = QueueForecast(load, [65] * 10)
        self.assertEqual(queues["popular"].at(10), 0)
        self.assertEqual([stop.facility_id for stop in choose_order(preferred, travel, queues)],
                         ["quiet", "popular"])

    def test_permutation_delays_busy_preferred_ride_and_keeps_both_visits(self):
        travel = {(None, "busy"): 10, (None, "quiet"): 10,
                  ("busy", "quiet"): 10, ("quiet", "busy"): 10}
        loads = {"busy": QueueForecast(FacilityLoad(20, 10, 90, 18), (20, 30, 40)),
                 "quiet": QueueForecast(FacilityLoad(20, 10, 90, 0))}
        stops = choose_order(("busy", "quiet"), travel, loads)
        self.assertEqual([stop.facility_id for stop in stops], ["quiet", "busy"])
        self.assertLess(stops[1].load_ratio, loads["busy"].at(10) / 20)

    def test_experiment_keeps_demand_and_seed_identical_and_counts_opt_ins(self):
        ids = ["a", "b", "c"]
        loads = {key: FacilityLoad(20, 8, 120, 14) for key in ids}
        travel = {(source, target): 15 for source in [None, *ids] for target in ids if source != target}
        result = compare(loads, travel, seed=25, count=100)
        self.assertEqual(result, compare(loads, travel, seed=25, count=100))
        with_reward, without = result["with_reward"], result["without_reward"]
        self.assertEqual(with_reward["visits"], without["visits"])
        self.assertEqual(without["participants"], 0)
        self.assertGreater(with_reward["participants"], 0)
        self.assertEqual(without["reward_choices"], {})
        self.assertEqual(sum(with_reward["reward_choices"].values()), with_reward["participants"])
        counts = Counter()
        for row in with_reward["customer_mix"]:
            counts.update(row["choices"])
        self.assertEqual(dict(counts), with_reward["reward_choices"])

    def test_map_only_follows_preference_even_when_first_ride_is_busy(self):
        guest = Guest(0, ("busy", "quiet"), "가족 나들이", "bank", 1, 0)
        loads = {"busy": FacilityLoad(20, 10, 90, 18), "quiet": FacilityLoad(20, 10, 90, 0)}
        travel = {(None, "busy"): 10, (None, "quiet"): 10,
                  ("busy", "quiet"): 10, ("quiet", "busy"): 10}
        with patch("lotteworld_sim.crowd_simulation.choose_order") as route:
            queues, waits, adopted, choices, _, _ = simulate([guest], loads, travel, False)
            route.assert_not_called()
        self.assertEqual(queues["busy"].times[-1], 10)
        self.assertGreater(queues["quiet"].times[-1], queues["busy"].times[-1])
        self.assertGreater(waits[0], waits[1])
        self.assertEqual(adopted, 0)
        self.assertEqual(choices, {})

    def test_same_time_and_preferences_can_produce_different_first_stops(self):
        ids = ("a", "b")
        loads = {key: FacilityLoad(8, 1, 120, 0) for key in ids}
        travel = {(source, target): 10 for source in (None, *ids) for target in ids if source != target}
        guests = [Guest(0, ids, "가족 나들이", "bank", 1, 0) for _ in range(12)]
        with patch("lotteworld_sim.crowd_simulation.choose_order", wraps=choose_order) as choose:
            queues, _, adopted, _, _, _ = simulate(guests, loads, travel, True)
            self.assertEqual(choose.call_count, len(guests))
        self.assertEqual(adopted, len(guests))
        self.assertTrue(all(10 in queue.times for queue in queues.values()))

    def test_demand_sweep_preserves_pairs_and_reports_seed_ranges(self):
        ids = ["a", "b", "c"]
        loads = {key: FacilityLoad(20, 8, 120, 14) for key in ids}
        travel = {(source, target): 15 for source in [None, *ids] for target in ids if source != target}
        result = compare_demand(loads, travel, seed=25, counts=(30, 240))
        self.assertEqual(result["guest_count"], 240)
        self.assertEqual(result["seed_count"], 3)
        self.assertEqual([row["guest_count"] for row in result["scenarios"]], [30, 240])
        for row in result["scenarios"]:
            self.assertEqual(row["without_reward"]["participants"], 0)
            self.assertEqual(row["without_reward"]["visits"], row["with_reward"]["visits"])
            values = [compare(loads, travel, seed, row["guest_count"])["gain"]["wait_saved_per_guest_minutes"]
                      for seed in (25, 26, 27)]
            summary = row["gain_summary"]["wait_saved_per_guest_minutes"]
            self.assertEqual(summary, {"mean": round(sum(values) / len(values), 2),
                                       "min": min(values), "max": max(values)})

    def test_adoption_compares_no_offers_with_partial_acceptance_and_times_from_arrival(self):
        guests = [Guest(0, ("ride",), "가족 나들이", "bank", 0, .95),
                  Guest(5, ("ride",), "가족 나들이", "bank", 0, .9)]
        loads = {"ride": FacilityLoad(20, 10, 90, 2)}
        travel = {(None, "ride"): 10}
        with (patch("lotteworld_sim.crowd_simulation.make_guests", return_value=guests) as make,
              patch("lotteworld_sim.crowd_simulation.ADOPTION_ACCEPTANCE_FRACTION", .7),
              patch("lotteworld_sim.crowd_simulation.simulate", wraps=simulate) as run):
            result = compare_adoption(loads, travel, seed=25, count=2)

        self.assertEqual([call.args[0] for call in make.call_args_list], [25, 26, 27])
        self.assertTrue(all(call.args[0] is guests for call in run.call_args_list))
        self.assertEqual([call.kwargs["recommendation_users"] for call in run.call_args_list], [(), {1}] * 3)
        self.assertEqual([row["offered_guest_count"] for row in result["scenarios"]], [0, 2])
        self.assertEqual([row["app_guest_count"] for row in result["scenarios"]], [0, 1])
        self.assertEqual([row["adoption_percent"] for row in result["scenarios"]], [0, 100])
        for row in result["scenarios"]:
            self.assertEqual(row["peak_wait_minutes"], .42)
            self.assertEqual(row["mean_course_minutes"], 1.88)
            self.assertEqual(row["mean_walk_minutes"], .17)
            self.assertEqual(row["mean_wait_minutes"], .21)
            self.assertEqual(row["mean_facility_minutes"], 1.5)
            self.assertEqual(row["saved_minutes"], 0)
            self.assertEqual(row["saved_percent"], 0)

    def test_only_accepting_guests_reorder_the_same_facilities(self):
        guests = [Guest(0, ("busy", "quiet"), "가족 나들이", "bank", 0, 0) for _ in range(2)]
        loads = {"busy": FacilityLoad(20, 10, 90, 15), "quiet": FacilityLoad(20, 10, 90, 5),
                 "unrequested": FacilityLoad(20, 10, 90, 0)}
        travel = {(source, target): 10 for source in (None, *loads) for target in loads if source != target}
        without, with_pass = [[], []], [[], []]
        simulate(guests, loads, travel, False, visit_log=without)
        queues, _, adopted, *_ = simulate(guests, loads, travel, False,
                                          recommendation_users={1}, visit_log=with_pass,
                                          score_course=reward_dispersion_score)
        self.assertEqual(adopted, 1)
        self.assertEqual([[stop[0] for stop in steps] for steps in without], [["busy", "quiet"], ["busy", "quiet"]])
        self.assertEqual([[stop[0] for stop in steps] for steps in with_pass], [["busy", "quiet"], ["quiet", "busy"]])
        self.assertEqual(queues["unrequested"].times, [0])

    def test_adoption_counts_the_shared_bridge_crossing_before_the_first_facility(self):
        guests = [Guest(5, ("ride",), "가족 나들이", "bank", 0, 0)]
        loads = {"ride": FacilityLoad(20, 10, 90, 0)}
        with patch("lotteworld_sim.crowd_simulation.make_guests", return_value=guests):
            result = compare_adoption(loads, {(None, "ride"): 20}, seed=25, count=1,
                                      bridge_seconds=(40,))
        for scenario in result["scenarios"]:
            self.assertEqual(scenario["mean_walk_minutes"], 1)
            self.assertEqual(scenario["mean_course_minutes"], 2.5)

    def test_adaptive_route_reorders_remaining_rides_at_unloading_after_a_queue_surge(self):
        ids = ("a", "b", "c")
        loads = {key: FacilityLoad(12, 5, 90, 0) for key in ids}
        travel = {(source, target): 10 for source in (None, *ids) for target in ids if source != target}
        guests = [Guest(0, ids, "가족 나들이", "bank", 1, 0)]
        surge = ((90, "b", 30),)
        fixed = simulate(guests, loads, travel, True, surges=surge)
        info = RouteDiagnostics()
        adaptive = simulate(guests, loads, travel, True, surges=surge, replan_gain=0, diagnostics=info)
        self.assertEqual(fixed[0]["a"].times, adaptive[0]["a"].times)
        self.assertLess(fixed[0]["b"].times[-1], fixed[0]["c"].times[-1])
        self.assertLess(adaptive[0]["c"].times[-1], adaptive[0]["b"].times[-1])
        self.assertEqual(adaptive[0]["c"].times[-1], 110)
        self.assertEqual(len(fixed[1]), len(adaptive[1]))
        self.assertEqual(fixed[2:5], adaptive[2:5])
        self.assertEqual((info.reviewed, info.changes, info.affected), (1, 1, {0}))
        self.assertLess(sum(adaptive[1]), sum(fixed[1]))

        guarded_info = RouteDiagnostics()
        guarded = simulate(guests, loads, travel, True, surges=surge, replan_gain=10_000,
                           diagnostics=guarded_info)
        self.assertEqual(guarded[1], fixed[1])
        self.assertEqual((guarded_info.reviewed, guarded_info.changes), (1, 0))


class SpatialCrowdTests(unittest.TestCase):
    def test_uniform_spread_and_one_cell_have_distinct_scores(self):
        samples = SpatialSamples(None)
        samples.by_tick[0].update({(0, 0): 8})
        self.assertEqual(samples.summarize(), {"effective_cells": 1.0, "hotspot_percent": 100.0})
        samples.by_tick[1].update({(0, 0): 2, (1, 0): 2, (2, 0): 2, (3, 0): 2})
        self.assertEqual(samples.summarize(), {"effective_cells": 2.5, "hotspot_percent": 62.5})

    def test_path_queue_overflow_slots_boarding_and_unloading_share_one_clock(self):
        queue = Path([(10, 0), (14, 0), (30, 0), (60, 0), (80, 0)])
        outbound = Path([(80, 0), (122, 0)])
        layout = SpatialLayout({(None, "ride"): Path([(0, 0), (42, 0)])},
                               {"ride": SimpleNamespace(queue=queue, slots=(20, 50), unloading=outbound)})
        samples = SpatialSamples(layout)
        samples.walk(None, "ride", 0, 30)
        samples.visit("ride", 30, 90, 150, 20)
        self.assertEqual({tick: dict(counts) for tick, counts in samples.by_tick.items()}, {
            tick: {(x, 0): 1} for tick, x in enumerate((0, 1, 0, 0, 1, 3, 4, 4, 4, 5))
        })


class CourseWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store = ScenarioStore()

    def setUp(self):
        self.real = datetime.now(timezone.utc)
        clock = self.enterContext(patch("lotteworld_sim.user_sessions.datetime", wraps=datetime))
        clock.now.side_effect = lambda tz: self.real
        self.time = 0
        background = BackgroundRun({**self.store.continuous, "initial_people": 0, "target_people": 0},
                                   self.store.routes, map_hash=self.store.value["hashes"]["map"],
                                   ride_operations=self.store.value["ride_operations"]["facilities"],
                                   clock=lambda: self.time)
        self.sessions = UserSessions(self.store.value, background)
        _, self.token = self.sessions.enter(None, {"contract_version": VERSION, "sign_id": "magic-island-west"})

    def course(self, action=None, token=None, **payload):
        return self.sessions.itinerary(token or self.token, action, {"contract_version": VERSION, **payload})

    def test_preview_only_holds_first_stop_and_releases_hold_after_thirty_seconds(self):
        offered = self.course("plan", facility_ids=["gyro-drop", "arcana-ride"])["itinerary"]
        first, second = [stop["facility_id"] for stop in offered["stops"]]
        _, other = self.sessions.enter(None, {"contract_version": VERSION, "sign_id": "magic-island-west"})
        itineraries = self.sessions.itineraries
        sessions = self.sessions.sessions
        now, loads = itineraries.loads()
        forecasts = itineraries.forecast(now, loads, sessions.values(), sessions[other])
        self.assertGreater(forecasts[first].upcoming_pressure(0), 0)
        self.assertEqual(forecasts[second].upcoming_pressure(0), 0)
        own_forecast = itineraries.forecast(now, loads, sessions.values(), sessions[self.token])
        self.assertEqual(own_forecast[first].upcoming_pressure(0), 0)
        self.time = OFFER_HOLD_REAL_SECONDS
        now, loads = itineraries.loads()
        forecasts = itineraries.forecast(now, loads, sessions.values(), sessions[other])
        self.assertEqual(forecasts[first].upcoming_pressure(0), 0)
        self.assertEqual(self.course()["itinerary"]["id"], offered["id"])

    def test_complete_two_stops_with_screen_asleep_and_issue_once(self):
        route = self.course("plan", facility_ids=["gyro-drop", "arcana-ride"])["itinerary"]
        started = self.course("start", route_id=route["id"], reward_id="bank")
        self.assertEqual(started["itinerary"]["reward_status"], "pending")
        self.course("start", route_id=route["id"], reward_id="bank")
        self.real += timedelta(minutes=8)
        for self.time in range(15, 330, 15):
            self.sessions.retire_expired()
        done = self.course()
        self.assertEqual(done["itinerary"]["phase"], "completed")
        self.assertEqual(done["itinerary"]["index"], 2)
        self.assertEqual(done["itinerary"]["reward_status"], "earned")
        self.assertEqual(self.sessions.itineraries.totals(),
                         {"selected": {"bank": 1}, "earned": {"bank": 1}, "cancelled": {}, "expired": {}})
        self.course("start", route_id=route["id"], reward_id="bank")
        self.assertEqual(self.sessions.itineraries.totals()["earned"], {"bank": 1})
        other, _ = self.sessions.enter(None, {"contract_version": VERSION, "sign_id": "magic-island-west"})
        restarted = self.course("reset", route_id=route["id"])
        self.assertIsNone(restarted["itinerary"])
        self.assertNotEqual(restarted["character"]["position"], other["character"]["position"])

    def test_cancel_retires_movement_and_cannot_award_or_erase_later_route(self):
        route = self.course("plan", facility_ids=["comet-express", "gyro-spin"])["itinerary"]
        started = self.course("start", route_id=route["id"], reward_id="figure")
        character = started["character"]["character_id"]
        _, other = self.sessions.enter(None, {"contract_version": VERSION, "sign_id": "magic-island-west"})
        with self.assertRaises(RecommendationError):
            self.course("cancel", token=other, route_id=route["id"])
        result = self.course("cancel", route_id=route["id"])
        self.assertIsNone(result["itinerary"])
        self.assertNotIn(character, self.sessions.background.qr_visitors)
        self.assertNotEqual(result["character"]["character_id"], character)
        self.assertEqual(result["character"]["position"], started["character"]["position"])
        self.course("cancel", route_id=route["id"])
        next_route = self.course("plan", facility_ids=["atlantis"])["itinerary"]
        with self.assertRaises(RecommendationError):
            self.course("cancel", route_id=route["id"])
        self.assertEqual(self.course()["itinerary"]["id"], next_route["id"])
        self.assertEqual(self.sessions.itineraries.totals()["earned"], {})
        self.assertEqual(self.sessions.itineraries.totals()["cancelled"], {"figure": 1})
