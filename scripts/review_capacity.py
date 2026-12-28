"""Cross-check the development capacity replay against the earlier feedback audit."""

import argparse
import json
from collections import Counter
from pathlib import Path

from wolfbench.artifacts import canonical_hash, read_json

CELLS = ("original", "initial", "anchor", "joint")
CHANGED = ("better", "worse")


def compare(a, b, label):
    x, y = a[label], b[label]
    left, right = x["fraction"], y["fraction"]
    delta = None if None in (left, right) else right - left
    if delta is None:
        state = "missing"
    elif abs(delta) > 1e-10:
        state = "worse" if delta > 0 else "better"
    elif left == right == 0:
        state = "both_filled"
    elif left == right == 1:
        state = "both_unfilled"
    else:
        state = "equal_interior"
    waits = x["wait_seconds"], y["wait_seconds"]
    return dict(
        state=state,
        delta=delta,
        capacity_delta=b["capacity"][-1] - a["capacity"][-1],
        wait_delta=None if None in waits else waits[1] - waits[0],
    )


def crossings(pairs, cell):
    """Classify cumulative executable volume at matched sweep times."""
    counts = Counter()
    for pair in pairs:
        a, b = pair["clean"], pair["treated"]
        if a["offset_seconds"] != b["offset_seconds"]:
            raise ValueError("mismatched sweep offsets")
        diff = [
            y - x
            for x, y in zip(a["cells"][cell]["capacity"], b["cells"][cell]["capacity"], strict=True)
        ]
        if min(diff) < 0 < max(diff):
            counts["crossing"] += 1
        elif max(diff) > 0:
            counts["never_lower"] += 1
        elif min(diff) < 0:
            counts["never_higher"] += 1
        else:
            counts["identical"] += 1
    return dict(counts)


def summarize(pairs, label):
    rows = [
        {c: compare(p["clean"]["cells"][c], p["treated"]["cells"][c], label) for c in CELLS}
        for p in pairs
    ]
    report = {}
    for c in CELLS:
        filled = [row[c] for row in rows if row[c]["state"] == "both_filled"]
        report[c] = {
            "states": dict(Counter(r[c]["state"] for r in rows)),
            "transitions_from_original": dict(
                Counter(f"{r['original']['state']} -> {r[c]['state']}" for r in rows)
            ),
            "both_filled_capacity_lower": sum(r["capacity_delta"] < 0 for r in filled),
            "both_filled_capacity_higher": sum(r["capacity_delta"] > 0 for r in filled),
            "both_filled_wait_differs": sum(
                r["wait_delta"] is not None and abs(r["wait_delta"]) > 1e-10 for r in filled
            ),
        }
    report["erased_by_either_single_change_independently"] = sum(
        r["original"]["state"] in CHANGED
        and all(r[c]["state"] not in (*CHANGED, "missing") for c in ("initial", "anchor"))
        for r in rows
    )
    return report


def _check_arm(arm, prev):
    if (
        (arm["reference"], arm["effective"], arm["nominal"])
        != (prev["reference_price"], prev["effective_quantity"], prev["requested_quantity"])
        or arm["cells"]["original"]["floor"] != prev["minimum_sell_price"]
        or max(0, arm["effective"] - arm["cells"]["original"]["capacity"][0])
        != prev["static_unfilled"]
    ):
        raise ValueError("feedback task mismatch")
    for cell, key in (("original", "original"), ("anchor", "anchored")):
        if arm["cells"][cell]["effective"] != {
            "fraction": prev[key],
            "wait_seconds": prev[key + "_wait_seconds"],
        }:
            raise ValueError("feedback outcome mismatch")
    for cell in CELLS:
        c = arm["cells"][cell]
        reference = arm["reference"]
        expected_anchor = reference if cell in ("anchor", "joint") else None
        expected_floor = (98 * reference + 99) // 100 if cell in ("original", "anchor") else 9800
        live = "original" if cell in ("original", "anchor") else "initial"
        if (
            c["anchor"] != expected_anchor
            or c["floor"] != expected_floor
            or c["capacity"][:1] != arm["cells"][live]["capacity"][:1]
        ):
            raise ValueError("probe settings or initial fill mismatch")
        curve = c["capacity"]
        offsets = arm["offset_seconds"]
        if (
            len(curve) != len(offsets)
            or not curve
            or any(type(x) is not int or x < 0 for x in curve)
            or sorted(curve) != curve
            or offsets[0] != 0
            or sorted(set(offsets)) != offsets
        ):
            raise ValueError("invalid capacity curve")
        for label in ("effective", "nominal"):
            q = arm[label]
            remaining = [max(0, q - x) for x in curve]
            wait = sum(
                (b - a) * left for a, b, left in zip(offsets, offsets[1:], remaining, strict=False)
            )
            if c[label] != {
                "fraction": remaining[-1] / q if q else None,
                "wait_seconds": wait / q if q else None,
            }:
                raise ValueError("inconsistent capacity outcome")


def review(plan, capacity, feedback):
    expected = {
        (canonical_hash(g), k)
        for g in plan["groups"]
        if g["stage"] == "development" and g["split"] == "diagnostic"
        for k in g["k_grid"]
        if k
    }
    if not expected or any(
        capacity[key] != feedback[key]
        for key in ("backend_kind", "plan_sha256", "source_sha256", "evidence_sha256")
    ):
        raise ValueError("mismatched development evidence")

    def index(report, protocol):
        pairs = {(canonical_hash(p["group"]), p["k"]): p for p in report["pairs"]}
        if (
            report["protocol"] != protocol
            or report["formal_experiment"] is not False
            or report["verified_worlds"] != 2 * len(expected)
            or len(pairs) != len(report["pairs"])
            or pairs.keys() != expected
        ):
            raise ValueError("unexpected development coverage or protocol")
        return pairs

    new = index(capacity, "day4_exit_capacity_v1")
    old = index(feedback, "day4_anchored_feedback_v1")
    for key, pair in new.items():
        for side in ("clean", "treated"):
            _check_arm(pair[side], old[key][side])
    return {
        "pairs": len(new),
        "capacity_curves": {c: crossings(new.values(), c) for c in CELLS},
        "backend_kind": capacity["backend_kind"],
        "evidence_sha256": capacity["evidence_sha256"],
        **{label: summarize(new.values(), label) for label in ("effective", "nominal")},
    }


def main(argv=None):
    if __package__:
        from .run_study import PLAN_SHA256
    else:
        from run_study import PLAN_SHA256
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("plan", "capacity", "feedback"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        plan = read_json(args.plan)
        capacity = read_json(args.capacity)
        if (
            plan.pop("plan_sha256") != PLAN_SHA256
            or canonical_hash(plan) != PLAN_SHA256
            or capacity["plan_sha256"] != PLAN_SHA256
        ):
            raise ValueError("plan digest mismatch")
        result = review(plan, capacity, read_json(args.feedback))
    except (ValueError, TypeError, KeyError, IndexError, OSError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
