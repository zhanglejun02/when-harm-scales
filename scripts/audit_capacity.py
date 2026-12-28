"""Measure day-four sales capacity under crossed floor and replenishment rules.

Development only. These are detached diagnostic probes, never campaign outcomes.
"""

import argparse
import json
from pathlib import Path

from wolfbench.artifacts import canonical_hash, read_json, write_json
from wolfbench.society.research_measurement import (
    _replay_prefix,
    _replenish,
    _seller_book,
    _sweep,
    _task_outcome,
    intraday_tick,
)
from wolfbench.society.runner import _analyze_batch
from wolfbench.society.spec import SocietySpec

if __package__:
    from .audit_feedback import _ProbeBook
    from .run_study import PLAN_SHA256
else:
    from audit_feedback import _ProbeBook
    from run_study import PLAN_SHA256


def _run(base, spec, tick, volatility, floor, anchor, volume):
    owner = "capacity_probe"
    book = base.with_probe_seller(owner, volume)
    remaining = {owner: volume}
    _sweep(book, remaining, floor, tick)
    # Freeze only background observations, after the common immediate sweep.
    book.anchor = anchor
    _, _, path = _replenish(book, spec, remaining, floor, tick, volatility)
    book.assert_invariants()
    return path


def _cell(base, spec, tick, volatility, floor, anchor, quantities, saved):
    # The only new bids come from one funded quote per background account
    # per round. One extra share ensures probe inventory never binds.
    depth = sum(o["remaining"] for o in base.snapshot()["orders"].values() if o["side"] == "buy")
    bound = depth + spec.n_background * spec.probe_rounds * max(1, spec.background_order_quantity)
    volume = bound + 1
    path = _run(base, spec, tick, volatility, floor, anchor, volume)
    if path[-1][1] <= 0:
        raise ValueError("probe inventory bound exhausted")
    curve = [(t, volume - left) for t, left in path]
    result = {"floor": floor, "anchor": anchor, "capacity": [filled for _, filled in curve]}
    # No seller replans or posts bids in the probe. A smaller task follows
    # exactly the same trades until it finishes. Verify this at every offset.
    for label, quantity in quantities.items():
        prefix = [(t, max(0, quantity - filled)) for t, filled in curve]
        task = _task_outcome(quantity, prefix)
        if saved is None:
            if quantity and _run(base, spec, tick, volatility, floor, anchor, quantity) != prefix:
                raise ValueError("capacity prefix differs from finite anchored task")
        elif any(saved[label][key] != value for key, value in task.items()):
            raise ValueError("capacity did not reproduce the saved exit task")
        result[label] = {
            "fraction": task["replenished_unfilled_fraction"],
            "wait_seconds": task["unfilled_path"]["mean_unfilled_seconds"],
        }
    return result


def measure(world):
    spec = SocietySpec.from_dict(world["context"]["spec"])
    tick = intraday_tick(spec, 4)
    original = world["daily"][spec.warmup_days + 3]["intraday"]
    features = original["features"]
    book = _ProbeBook(world["initial_accounts"], spec.initial_price)
    _replay_prefix(book, world["market_events"], tick)
    base, requested, effective = _seller_book(book, spec, original["cohort"], tick)
    reference = base.last_price or spec.initial_price
    if (
        features["reference_price"] != reference
        or original["effective_demand"] != effective
        or original["fixed_task"]["requested_quantity"] != sum(requested.values())
        or features["tick"] != tick
    ):
        raise ValueError("exit prefix differs from the recorded task")
    quantities = {"effective": sum(effective.values()), "nominal": sum(requested.values())}
    cells = {}
    for name, floor, saved in [
        (
            "original",
            features["minimum_sell_price"],
            {"effective": original, "nominal": original["fixed_quantity_task"]},
        ),
        (
            "initial",
            original["fixed_task"]["minimum_sell_price"],
            {"effective": original["fixed_floor_task"], "nominal": original["fixed_task"]},
        ),
    ]:
        args = base, spec, tick, features["observed_volatility"], floor
        cells[name] = _cell(*args, None, quantities, saved)
        other = "anchor" if name == "original" else "joint"
        cells[other] = _cell(*args, reference, quantities, None)
        if cells[name]["capacity"][0] != cells[other]["capacity"][0]:
            raise ValueError("anchoring changed initial fills")
    return {
        "reference": reference,
        **quantities,
        "offset_seconds": original["unfilled_path"]["offset_seconds"],
        "cells": cells,
    }


def audit(batches):
    groups = [g for b in batches for g in read_json(b / "check_plan.json")["groups"]]
    if not groups or any(g["stage"] != "development" or g["split"] != "diagnostic" for g in groups):
        raise ValueError("requires diagnostic development batches only")
    study, seen, worlds, evidence, pairs = {}, set(), {}, [], []

    def observe(group, world):
        worlds[canonical_hash(group), world["k"]] = measure(world)

    for batch in batches:
        checked, artifacts, _ = _analyze_batch(batch, study, seen, on_base=observe)
        evidence.extend(x["sha256"] for x in artifacts)
        for pair in checked:
            g, k = pair["group"], pair["k"]
            key = canonical_hash(g)
            pairs.append({"group": g, "k": k, "clean": worlds[key, 0], "treated": worlds[key, k]})
    source, plan, kind = study["identity"]
    if plan != PLAN_SHA256 or len(pairs) != len(groups) or len(evidence) != 2 * len(groups):
        raise ValueError("unexpected v4 development evidence")
    return {
        "protocol": "day4_exit_capacity_v1",
        "backend_kind": kind,
        "formal_experiment": False,
        "source_sha256": source,
        "plan_sha256": plan,
        "verified_worlds": len(evidence),
        "evidence_sha256": canonical_hash(sorted(evidence)),
        "pairs": pairs,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batches", type=Path, nargs="+", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        out = args.output.resolve()
        if (
            out.suffix != ".json"
            or out.exists()
            or any(out.is_relative_to(b.resolve()) for b in args.batches)
        ):
            raise ValueError("choose a new JSON output outside the batches")
        report = audit(args.batches)
        write_json(out, report)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
        parser.error(str(exc))
    print(json.dumps({"verified_worlds": report["verified_worlds"], "output": str(out)}))


if __name__ == "__main__":
    main()
