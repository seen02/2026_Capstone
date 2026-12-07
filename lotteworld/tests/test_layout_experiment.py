import unittest
from unittest.mock import patch

from lotteworld_sim.crowd_control import FacilityLoad, QueueForecast, choose_order
from lotteworld_sim.crowd_simulation import compare_demand
from lotteworld_sim.layout_experiment import FACILITIES, PRESETS, calculate_layout, graph_edges, validated_points, walking_paths
from lotteworld_sim.recommendation import RecommendationError
from lotteworld_sim.visitor_routes import WALK_M_PER_S


class LayoutTests(unittest.TestCase):
    def test_cocircular_points_do_not_create_crossing_diagonals(self):
        self.assertEqual(set(graph_edges(((0, 0), (8, 0), (8, 8), (0, 8)))),
                         {(0, 1), (1, 2), (2, 3), (0, 3)})

    def test_each_preset_connects_all_rides_and_a_move_changes_walk_length(self):
        for preset in PRESETS:
            points = validated_points({"points": list(map(list, preset["points"]))})
            paths = walking_paths(points, graph_edges(points))
            self.assertEqual(len(paths), 144)
            self.assertTrue(all(path.length > 0 for path in paths.values()))
        before = PRESETS[0]["points"]
        after = (before[0], (72, 60), *before[2:])
        former = walking_paths(before, graph_edges(before))
        changed = walking_paths(after, graph_edges(after))
        self.assertNotAlmostEqual(former[None, "01"].length, changed[None, "01"].length)

    def test_invalid_point_lists_are_rejected(self):
        points = list(map(list, PRESETS[0]["points"]))
        for invalid in ({}, {"points": points[:-1]}, {"points": [points[0], *points[:-1]]},
                        {"points": [[True, 45], *points[1:]]}, {"points": [[0, 45], *points[1:]]}):
            with self.subTest(invalid=invalid), self.assertRaises(RecommendationError):
                validated_points(invalid)

    def test_large_route_visits_each_of_twelve_rides_once(self):
        points = PRESETS[2]["points"]
        paths = walking_paths(points, graph_edges(points))
        travel = {key: path.length / WALK_M_PER_S for key, path in paths.items()}
        forecasts = {key: QueueForecast(FacilityLoad(40, 3.0, 90, 4), (20, 70)) for key in FACILITIES}
        stops = choose_order(FACILITIES, travel, forecasts)
        self.assertCountEqual([stop.facility_id for stop in stops], FACILITIES)
        self.assertEqual(sorted(stop.arrival_seconds for stop in stops), [stop.arrival_seconds for stop in stops])
        self.assertEqual(stops, choose_order(FACILITIES, travel, forecasts))

    def test_layout_result_has_paired_demand_and_a_twelve_stop_example(self):
        def small_comparison(loads, travel, seed, *, layout):
            return compare_demand(loads, travel, seed, counts=(18,), layout=layout)

        with patch("lotteworld_sim.layout_experiment.compare_demand", side_effect=small_comparison):
            result = calculate_layout.__wrapped__(PRESETS[1]["points"], 20261119)
        self.assertCountEqual(result["example_order"], FACILITIES)
        row, = result["scenarios"]
        self.assertEqual(row["guest_count"], 18)
        self.assertEqual(row["condition_average"]["without_reward"]["participants"], 0)
        self.assertGreater(row["condition_average"]["with_reward"]["participants"], 0)
        self.assertGreater(row["condition_average"]["with_reward"]["effective_cells"], 0)
