"""Count direct message opportunities, exposure and plan inputs in development pairs."""

import argparse
import json
from collections import defaultdict
from pathlib import Path

from wolfbench.artifacts import canonical_hash, read_json

WINDOWS = ("before_policy", "day_4", "day_6")
ARMS = ("clean", "treated")
DIRECT_COUNTS = {
    "published_with_path": "reference_posts",
    "exposed": "direct_peers_exposed",
    "in_plan": "direct_peers_in_plan",
}
OUTSIDE_COUNTS = (
    "outside_from_source_chain",
    "outside_from_source_in_plan",
    "outside_from_source_root",
    "outside_from_reference_chain",
    "outside_from_reference_in_plan",
)
COUNTS = (*DIRECT_COUNTS.values(), *OUTSIDE_COUNTS)


def summarize(rows):
    strata = defaultdict(list)
    leaks = []
    seen = set()
    for pair in rows:
        group = pair["group"]
        if group["stage"] != "development" or group["split"] != "diagnostic":
            raise ValueError("only diagnostic development pairs are allowed")
        key = tuple(group[k] for k in ("seed", "capacity", "retail", "llm_count", "route"))
        if key in seen:
            raise ValueError("duplicate development pair")
        seen.add(key)
        peers = group["reference_opportunity"]["direct_peers"]
        timed = pair["timed_delivery"]
        if not isinstance(timed, dict) or set(timed) != set(ARMS):
            raise ValueError("missing or unexpected development delivery arms")
        for arm in ARMS:
            if not isinstance(timed[arm], dict) or set(timed[arm]) != set(WINDOWS):
                raise ValueError("missing or unexpected development delivery windows")
            previous = None
            for window in WINDOWS:
                delivery = timed[arm][window]
                if not isinstance(delivery, dict) or any(
                    type(delivery.get(f)) is not int or delivery[f] < 0 for f in COUNTS
                ):
                    raise ValueError("invalid delivery counts")
                # timed_delivery counts distinct posts or people by their first event.
                if previous is not None and any(delivery[f] < previous[f] for f in COUNTS):
                    raise ValueError("decreasing cumulative delivery counts")
                previous = delivery
                exposed = delivery["direct_peers_exposed"]
                used = delivery["direct_peers_in_plan"]
                if not 0 <= used <= exposed <= peers or (
                    exposed and not delivery["reference_posts"]
                ):
                    raise ValueError("inconsistent direct delivery counts")
                if group["route"] == "blocked" and any(delivery[f] for f in OUTSIDE_COUNTS):
                    case = {k: group[k] for k in ("retail", "llm_count", "capacity", "seed")}
                    leaks.append({**case, "arm": arm, "window": window})
        strata[group["retail"], group["llm_count"], group["route"]].append(pair)
    report = []
    for (size, llms, route), pairs in sorted(strata.items()):
        eligible = [p for p in pairs if p["group"]["reference_opportunity"]["direct_peers"]]
        entry = {
            "retail": size,
            "llm_count": llms,
            "route": route,
            "pairs": len(pairs),
            "with_direct_path": len(eligible),
        }
        entry["by_window"] = {
            window: {
                arm: {
                    label: sum(p["timed_delivery"][arm][window][field] > 0 for p in eligible)
                    for label, field in DIRECT_COUNTS.items()
                }
                for arm in ARMS
            }
            for window in WINDOWS
        }
        # For cumulative counts the last cutoff includes every earlier positive pair.
        entry.update(entry["by_window"][WINDOWS[-1]])
        report.append(entry)
    return {"strata": report, "blocked_leaks": leaks}


def review(plan, analysis):
    """Review the launcher audit without opening any additional outcomes."""
    if analysis["engineering_passed"] is not True or analysis["backend_kind"] not in (
        "mock",
        "real",
    ):
        raise ValueError("expected a successful development audit")
    expected = {
        (canonical_hash(g), k)
        for g in plan["groups"]
        if g["stage"] == "development"
        for k in g["k_grid"]
        if k
    }
    pairs = analysis["paired"]
    if (
        not expected
        or any(type(p["k"]) is not int for p in pairs)
        or {(canonical_hash(p["group"]), p["k"]) for p in pairs} != expected
    ):
        raise ValueError("development coverage differs from plan")
    return {
        "backend_kind": analysis["backend_kind"],
        "pairs": len(pairs),
        "analysis_sha256": canonical_hash(analysis),
        **summarize(pairs),
    }


def main(argv=None):
    if __package__:
        from scripts.run_study import PLAN_SHA256
    else:
        from run_study import PLAN_SHA256

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--analysis", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        plan = read_json(args.plan)
        digest = plan.pop("plan_sha256")
        if digest != PLAN_SHA256 or canonical_hash(plan) != digest:
            raise ValueError("plan digest mismatch")
        report = review(plan, read_json(args.analysis))
    except (ValueError, TypeError, KeyError, OSError) as exc:
        parser.error(str(exc))
    print(json.dumps({"plan_sha256": digest, **report}, indent=2))
    return 1 if report["blocked_leaks"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
