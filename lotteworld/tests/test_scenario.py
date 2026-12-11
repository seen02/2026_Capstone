from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
from time import monotonic, sleep
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from lotteworld_sim.scenario import CONTINUOUS_PATH, ROOT, load_continuous, load_inputs, validate, validate_ride_operations
from lotteworld_sim.server import make_server


class ScenarioTests(unittest.TestCase):
    def test_defaults_and_independent_loads(self):
        scenario = load_inputs()
        metadata = scenario.metadata()
        self.assertEqual(metadata["continuous"], load_continuous(ROOT))
        self.assertEqual(set(metadata["hashes"]), {"map", "preferences", "ride_operations", "continuous"})
        self.assertNotIn("config", metadata)
        self.assertFalse(metadata["runnable"])
        self.assertEqual(scenario.map["geometry"]["units"], "m")
        self.assertEqual(scenario.metadata()["hashes"], load_inputs().metadata()["hashes"])
        scenario.continuous["seed"] += 1
        self.assertNotEqual(scenario.metadata()["hashes"]["continuous"], metadata["hashes"]["continuous"])

    def test_invalid_structures_and_cross_references(self):
        scenario = load_inputs()
        def change(group, keys, value):
            parts = [deepcopy(scenario.map), deepcopy(scenario.preferences)]
            node = parts[group]
            for key in keys[:-1]:
                node = node[key]
            node[keys[-1]] = value
            return parts
        cases = [
            (0, ["scenario_id"], "aquarium"), (0, ["facilities", 0, "id"], "atlantis"),
            (0, ["geometry"], {}), (0, ["facilities"], None),
            (1, ["schema_version"], True), (1, ["tags", 0], "coast"),
            (1, ["profiles", 0, "preferences", "atlantis"], 6),
            (1, ["profiles", 0, "preferences", "atlantis"], True),
            (1, ["profiles", 0, "preferences", "atlantis"], float("nan")),
            (1, ["profiles"], []), (1, ["profiles", 0, "preferences"], {}),
            (1, ["behavior"], None), (1, ["behavior", "facility_weights"], {"atlantis": 1}),
            (1, ["behavior", "facility_weights", "atlantis"], 0),
            (1, ["behavior", "wait_patience_sim_s"], [1500, 300]),
            (1, ["behavior", "wait_patience_sim_s"], [False, 300]),
            (1, ["behavior", "repeat_weight"], 0), (1, ["behavior", "repeat_weight"], 1.01),
            (1, ["behavior", "time_cost_scale_sim_s"], 0),
        ]
        for group, keys, value in cases:
            with self.subTest(group=group, keys=keys, value=value), self.assertRaises(ValueError):
                validate(*change(group, keys, value))

    def test_legacy_preference_settings_without_behavior_still_validate(self):
        scenario = load_inputs()
        scenario.preferences.pop('behavior')
        scenario.preferences['profiles'] = scenario.preferences['profiles'][:1]
        validate(scenario.map, scenario.preferences)

    def test_custom_config_errors_and_hashes(self):
        scenario = load_inputs()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "custom.json"
            config = deepcopy(scenario.continuous)
            config["seed"] = 12
            config["initial_people"] = 0
            config["target_people"] = 13
            path.write_text(json.dumps(config), encoding="utf-8")
            loaded = load_inputs(config_path=path)
            self.assertEqual(loaded.continuous, config)
            self.assertEqual(loaded.metadata()["hashes"]["map"], scenario.metadata()["hashes"]["map"])
            self.assertEqual(loaded.ride_operations, scenario.ride_operations)
            self.assertNotEqual(loaded.metadata()["hashes"]["continuous"], scenario.metadata()["hashes"]["continuous"])
            with make_server(0, config_path=path) as server:
                self.assertEqual(server.background.snapshot()["background"]["target_people"], 13)
            for invalid in ('[]', '{', '{"scenario_id":"aquarium","schema_version":1}'):
                path.write_text(invalid, encoding="utf-8")
                with self.assertRaises(ValueError):
                    load_inputs(config_path=path)
            with self.assertRaises(ValueError):
                load_inputs(config_path=Path(directory) / "missing.json")

    def test_cli_requires_explicit_validation(self):
        result = subprocess.run([sys.executable, "-m", "lotteworld_sim.cli"], cwd=ROOT, capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn(b"Traceback", result.stderr)
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "metadata.json"
            result = subprocess.run([sys.executable, "-m", "lotteworld_sim.cli", "--validate-only", "--output", str(output)], cwd=ROOT, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            metadata = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(metadata["status"], "map_ready")
            self.assertEqual(metadata["ride_operations"], load_inputs().ride_operations)
            self.assertEqual(metadata["continuous"], load_inputs().continuous)

    def test_invalid_continuous_settings(self):
        defaults = load_inputs().continuous
        cases = [
            ("seed", True), ("seed", -1), ("target_people", 0), ("target_people", 10001),
            ("initial_people", -1), ("initial_people", defaults["target_people"] + 1),
            ("admission_interval_sim_s", 0), ("admission_interval_sim_s", 1.5),
            ("stay_sim_s", [10800, 7200]), ("stay_sim_s", [True, 10800]), ("stay_sim_s", [60, 10**400]),
            ("comparison_max_stay_sim_s", 0), ("comparison_max_stay_sim_s", True),
            ("comparison_max_stay_sim_s", 86401),
            ("time_scale", 0), ("time_scale", float("inf")), ("time_scale", "6"),
            ("schema_version", 2), ("scenario_id", "aquarium"), ("provenance", " "),
        ]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / CONTINUOUS_PATH
            path.parent.mkdir()
            for key, value in cases:
                with self.subTest(key=key, value=value):
                    path.write_text(json.dumps({**defaults, key: value}), encoding="utf-8")
                    with self.assertRaises(ValueError):
                        load_continuous(directory)

    def test_course_section_count_validation(self):
        scenario = load_inputs()
        facilities = {row['id'] for row in scenario.map['facilities']}
        for invalid in (True, None, 0, 2.5, 121):
            ops = deepcopy(scenario.ride_operations)
            ops['facilities']['atlantis']['course_section_count'] = invalid
            with self.subTest(count=invalid), self.assertRaisesRegex(ValueError, 'course_section_count'):
                validate_ride_operations(ops, facilities)
        del ops['facilities']['atlantis']['course_section_count']
        validate_ride_operations(ops, facilities)

    def test_crowd_result_is_prepared_without_a_request_and_readable_during_refresh(self):
        preparation_started = threading.Event()
        refresh_started = threading.Event()
        complete_preparation = threading.Event()
        complete_refresh = threading.Event()

        def prepared_result():
            preparation_started.set()
            self.assertTrue(complete_preparation.wait(15))
            return {"comparison_number": 1}

        def refreshed_result():
            refresh_started.set()
            self.assertTrue(complete_refresh.wait(15))
            return {"comparison_number": 2}

        def get(url):
            with urlopen(url, timeout=3) as response:
                return response.status, json.load(response)

        def wait_for_result(url):
            end = monotonic() + 3
            while True:
                status, data = get(url)
                if status != 202:
                    return status, data
                if monotonic() >= end:
                    self.fail("서버가 사전 계산 결과를 반환하지 않았습니다.")
                sleep(.02)

        with make_server(0, clock=lambda: 0) as server, ThreadPoolExecutor(max_workers=1) as clients:
            server.live_adoption.start_sim_s = 0
            url = f"http://127.0.0.1:{server.server_port}/api/operator/crowd"
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            results = iter((prepared_result, refreshed_result))
            with patch("lotteworld_sim.itineraries.compare_demand",
                       side_effect=lambda *args, **kwargs: next(results)()) as calculation:
                server.prepare_crowd_comparison()
                thread.start()
                try:
                    self.assertTrue(preparation_started.wait(15))
                    self.assertEqual(get(url), (202, {"status": "preparing"}))
                    self.assertEqual(calculation.call_count, 1)
                    complete_preparation.set()
                    status, first = wait_for_result(url)
                    self.assertEqual(status, 200)
                    self.assertEqual(first["experiment"]["comparison_number"], 1)

                    refresh = clients.submit(get, url + "?refresh=1")
                    self.assertTrue(refresh_started.wait(3))
                    self.assertEqual(get(url), (200, first))
                    complete_refresh.set()
                    status, next_result = refresh.result(timeout=3)
                    self.assertEqual(status, 200)
                    self.assertEqual(next_result["experiment"]["comparison_number"], 2)
                    self.assertEqual(get(url), (200, next_result))
                    self.assertEqual(calculation.call_count, 2)
                finally:
                    complete_preparation.set()
                    complete_refresh.set()
                    server.shutdown()
                    thread.join()

    def test_metadata_and_continuous_runtime_api(self):
        now = 0
        server = make_server(0, clock=lambda: now)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{server.server_port}"
        try:
            with urlopen(base + "/api/meta") as response:
                data = json.load(response)
            self.assertEqual(data["scenario_id"], "magic-island")
            self.assertTrue(data["runnable"])
            self.assertEqual(data["status"], "continuous_running")
            self.assertEqual(data["continuous"], load_inputs().continuous)
            self.assertIn("continuous", data["hashes"])
            self.assertNotIn("personas", data)
            self.assertEqual(data["signs"], [{
                "sign_id": "magic-island-west", "name": "서쪽 안내판", "map_hash": data["hashes"]["map"],
                "position": {"point": [123, 111], "node_id": None},
                "facility_ids": ["gyro-spin", "comet-express", "gyro-drop"],
            }, {
                "sign_id": "magic-island-east", "name": "동쪽 안내판", "map_hash": data["hashes"]["map"],
                "position": {"point": [242.8, 163.1], "node_id": None},
                "facility_ids": ["gyro-swing", "atlantis", "arcana-ride"],
            }])
            operations = data["ride_operations"]["facilities"]
            expected = {
                "atlantis": (120, 20, 40, 30, 8, 2),
                "gyro-drop": (60, 25, 50, 135, 1, 1),
                "gyro-swing": (100, 25, 50, 175, 1, 1),
                "gyro-spin": (130, 40, 80, 250, 1, 1),
                "comet-express": (140, 30, 60, 230, 1, 1),
                "arcana-ride": (90, 20, 40, 150, 1, 1),
            }
            fields = ("ride_seconds", "unloading_seconds", "boarding_and_check_seconds",
                      "dispatch_interval_seconds", "vehicle_count", "station_capacity")
            self.assertEqual({key: tuple(value[field] for field in fields) for key, value in operations.items()}, expected)
            with urlopen(base) as response:
                self.assertRegex(response.read().decode(), r"<h1(?:\s[^>]*)?>매직아일랜드</h1>")
            self.assertEqual(data['map_view'], 'guide-map-3d')
            with urlopen(base + "/api/state") as response:
                state = json.load(response)
            self.assertEqual(state["status"], "continuous_running")
            self.assertEqual(state["comparison"]["percent"], 100)
            self.assertEqual(state["clock"]["time_scale"], data["continuous"]["time_scale"])
            self.assertEqual(state["map_hash"], data["hashes"]["map"])
            self.assertEqual(state["ride_operations_hash"], data["hashes"]["ride_operations"])
            self.assertEqual(state["preferences_hash"], data["hashes"]["preferences"])
            self.assertEqual(set(state["rides"]), set(expected))
            people = state["background"]
            self.assertEqual(people["target_people"], data["continuous"]["target_people"])
            self.assertEqual(people["entered_total"], people["present_people"] + people["exited_total"])
            self.assertEqual(len(people["visitors"]), people["present_people"])
            self.assertEqual({key: queue['capacity'] for key, queue in people['queues'].items()},
                             {key: report['capacity'] for key, report in data['queue_report'].items()})
            self.assertTrue(all(visitor['point'] is None or len(visitor['point']) == 2
                                for visitor in people['visitors']))
            self.assertTrue(any(v['completed_rides'] for v in people['visitors']))
            with urlopen(base + '/api/adoption/0/state') as response:
                baseline = json.load(response)
            self.assertEqual(baseline['clock'], state['clock'])
            self.assertEqual(baseline['comparison']['percent'], 0)
            self.assertNotEqual(baseline['run_id'], state['run_id'])
            now = 600 / data['continuous']['time_scale']
            server.service_actions()
            self.assertTrue(all(ride.dispatch_count >= 2 for ride in server.background.rides.values()))
            with urlopen(base + "/api/state") as response:
                running = json.load(response)
            self.assertEqual(running['run_id'], state['run_id'])
            self.assertTrue(all(ride['dispatch_count'] >= 2 for ride in running['rides'].values()))
            self.assertTrue(any(v['completed_rides'] for v in running['background']['visitors']))
            for asset in ('/navigation.mjs','/queue.mjs'):
                with urlopen(base+asset) as response:
                    self.assertIn('text/javascript',response.headers['Content-Type'])
            for asset, mime in (("/map.js", "text/javascript"), ("/map3d.js", "text/javascript"), ("/rides.mjs", "text/javascript"), ("/geometry.mjs", "text/javascript"), ("/vendor/three/three.module.js", "text/javascript"), ("/vendor/three/three.core.js", "text/javascript"), ("/vendor/three/OrbitControls.js", "text/javascript"), ("/vendor/three/LICENSE", "text/plain"), ("/map.css", "text/css")):
                with urlopen(base + asset) as response:
                    self.assertIn(mime, response.headers["Content-Type"])
                    self.assertGreater(len(response.read()), 100)
            for path in ('/api/adoption/open', '/api/adoption/leave'):
                with self.assertRaises(HTTPError) as caught:
                    urlopen(Request(base + path, data=b'{}', headers={'Content-Type': 'application/json'}))
                self.assertEqual(caught.exception.code, 404)
            for forbidden in ("/../configs/map.json", "/%2e%2e/configs/map.json", "/scenario.py"):
                with self.assertRaises(HTTPError) as caught:
                    urlopen(base + forbidden)
                self.assertEqual(caught.exception.code, 404)
            removed_get_paths = ("/api/report", "/api/recommendation/mock", "/api/signs")
            removed_post_paths = ("/api/reset", "/api/advance", "/api/seek", "/api/recommendation")
            missing_assets = ("/configs/continuous.json", "/floorplan.svg")
            requests = [Request(base + path) for path in (*removed_get_paths, *missing_assets)]
            requests.extend(Request(base + path, data=b"{}") for path in removed_post_paths)
            for request in requests:
                with self.subTest(method=request.get_method(), path=request.selector):
                    with self.assertRaises(HTTPError) as caught:
                        urlopen(request)
                    self.assertEqual(caught.exception.code, 404)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()


if __name__ == "__main__":
    unittest.main()
