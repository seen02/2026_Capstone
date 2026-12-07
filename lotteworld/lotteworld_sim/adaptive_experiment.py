"""12시설 배치에서 고정 코스와 하차 시 재계산을 오프라인으로 비교한다."""
import argparse
import json
from math import ceil
from statistics import mean

from .crowd_simulation import (AVERAGE_METRICS, DEMAND_LEVELS, SEED_COUNT, RouteDiagnostics, make_guests,
                               simulate, summarize)
from .layout_experiment import PRESETS, layout_inputs
from .spatial_crowd import SpatialSamples


POLICIES = {"fixed": None, "adaptive": 0, "guarded": 30}
SCENARIOS = {
    "normal": (PRESETS, DEMAND_LEVELS, (2, 3, 3), ()),
    "longer": ((PRESETS[0], PRESETS[3]), (720, 1500), (4, 5, 5), ()),
    "surge": ((PRESETS[0], PRESETS[3]), (720, 1500), (2, 3, 3), ((360, "01", 100),)),
}


def trial(guests, loads, travel, layout, surges):
    results = {}
    for name, threshold in POLICIES.items():
        space = SpatialSamples(layout)
        info = RouteDiagnostics()
        run = simulate(guests, loads, travel, True, space, replan_gain=threshold, diagnostics=info, surges=surges)
        results[name] = (run, space, info)
    end = ceil(max(run[-1] for run, _, _ in results.values()) / 30) * 30
    fixed = results["fixed"][0]
    metrics = {}
    for name, (run, space, info) in results.items():
        if (len(run[1]), run[2], run[3]) != (len(fixed[1]), fixed[2], fixed[3]):
            raise AssertionError("방문 횟수, 앱 수락 인원과 보상 선택은 모든 조건에서 같아야 합니다.")
        stats = {**summarize(run, end), **space.summarize()}
        metrics[name] = {key: stats[key] for key in (*AVERAGE_METRICS, "visits")}
        metrics[name].update(
            wait_minutes_per_guest=sum(run[1]) / (60 * len(guests)),
            walk_minutes_per_guest=info.walking_seconds / (60 * len(guests)),
            reviews=info.reviewed, changes=info.changes, affected=len(info.affected),
        )
    return metrics


def compare_profile(name, seed):
    presets, counts, visit_counts, surges = SCENARIOS[name]
    rows = []
    for preset in presets:
        _, loads, travel, layout = layout_inputs(preset["points"])
        for count in counts:
            repeats = [trial(make_guests(seed + offset, count, tuple(loads), visit_counts=visit_counts),
                             loads, travel, layout, surges)
                       for offset in range(SEED_COUNT)]
            averages = {policy: {key: round(mean(run[policy][key] for run in repeats), 3)
                                 for key in repeats[0][policy]}
                        for policy in POLICIES}
            rows.append({"layout": preset["id"], "guest_count": count, "average": averages})
    return {"profile": name, "first_seed": seed, "seed_count": SEED_COUNT,
            "visit_counts": visit_counts, "surges": surges, "rows": rows}


def main():
    parser = argparse.ArgumentParser(description="화면과 분리된 고정·반응형 코스 비교")
    parser.add_argument("--profile", choices=SCENARIOS, default="normal")
    parser.add_argument("--seed", type=int, default=20261119)
    args = parser.parse_args()
    print(json.dumps(compare_profile(args.profile, args.seed), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
