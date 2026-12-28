"""Counterfactual exit capacity on a detached day-four book."""

import pytest
from test_audit_feedback import _world

from scripts import audit_capacity as audit
from wolfbench.artifacts import canonical_hash, write_json


def test_one_tick_separates_depth_from_deadline_capacity():
    world = _world(9831)
    before = canonical_hash(world)
    a = audit.measure(world)
    b = audit.measure(_world(9832))
    assert canonical_hash(world) == before
    assert a["reference"] == 10000 and a["effective"] == a["nominal"] == 160
    assert a["cells"]["original"]["capacity"][0] == 6
    assert a["cells"]["original"]["capacity"][-1] == 122
    assert b["cells"]["original"]["capacity"][-1] >= 160
    assert a["cells"]["anchor"]["capacity"][-1] >= 160
    assert a["cells"]["initial"] == a["cells"]["original"]
    assert a["cells"]["joint"] == a["cells"]["anchor"]


def test_larger_probe_checks_every_historical_offset_and_missing_inventory():
    world = _world(9831, empty=True)
    a = audit.measure(world)
    assert a["effective"] == 0
    cell = a["cells"]["original"]
    assert cell["effective"]["fraction"] is None
    assert cell["effective"]["wait_seconds"] is None
    assert cell["nominal"]["fraction"] == 38 / 160
    world["daily"][4]["intraday"]["fixed_quantity_task"]["unfilled_path"]["unfilled_quantity"][
        1
    ] += 1
    with pytest.raises(ValueError, match="reproduce"):
        audit.measure(world)


def test_no_held_out_input(tmp_path):
    write_json(
        tmp_path / "check_plan.json", {"groups": [{"stage": "development", "split": "validation"}]}
    )
    with pytest.raises(ValueError, match="development"):
        audit.audit([tmp_path])


def test_pair_review_separates_boundary_waits_capacity_and_sign_reversal():
    from scripts.review_capacity import compare

    def side(capacity, left, wait):
        return {"capacity": [0, capacity], "effective": {"fraction": left, "wait_seconds": wait}}

    a = side(180, 0, 1)
    b = side(166, 0, 4)
    assert compare(a, b, "effective") == {
        "state": "both_filled",
        "delta": 0,
        "capacity_delta": -14,
        "wait_delta": 3,
    }
    assert compare(a, side(180, 0, None), "effective")["wait_delta"] is None
    assert compare(a, side(0, None, None), "effective")["state"] == "missing"
    assert compare(side(0, 1, 300), side(0, 1, 300), "effective")["state"] == "both_unfilled"
    assert compare(side(90, 0.1, 2), side(90, 0.1, 3), "effective")["state"] == "equal_interior"
    assert compare(a, side(90, 0.1, 3), "effective")["state"] == "worse"


def test_review_verifies_both_paths_and_original_feedback_evidence():
    from scripts.audit_feedback import _measure
    from scripts.review_capacity import review

    group = dict(stage="development", split="diagnostic", k_grid=[0, 1])
    plan = {"groups": [group]}

    def make(protocol, func):
        pair = {"group": group, "k": 1, "clean": func(_world(9831)), "treated": func(_world(9832))}
        return dict(
            protocol=protocol,
            formal_experiment=False,
            verified_worlds=2,
            backend_kind="mock",
            source_sha256="s",
            plan_sha256="p",
            evidence_sha256="e",
            pairs=[pair],
        )

    current = make("day4_exit_capacity_v1", audit.measure)
    previous = make("day4_anchored_feedback_v1", _measure)
    report = review(plan, current, previous)
    assert report["effective"]["original"]["states"] == {"better": 1}
    assert report["nominal"]["anchor"]["transitions_from_original"] == {"better -> both_filled": 1}
    with pytest.raises(ValueError, match="evidence"):
        review(plan, current, {**previous, "evidence_sha256": "other"})
    for pairs in ([], current["pairs"] * 2):
        with pytest.raises(ValueError, match="coverage"):
            review(plan, {**current, "pairs": pairs}, previous)
    arm = current["pairs"][0]["clean"]
    arm["cells"]["joint"]["nominal"]["fraction"] = 1
    with pytest.raises(ValueError, match="inconsistent"):
        review(plan, current, previous)
    previous["pairs"][0]["clean"]["original"] = 0
    with pytest.raises(ValueError, match="feedback outcome"):
        review(plan, current, previous)


def test_crossings_require_both_signs_and_matching_times():
    from scripts.review_capacity import crossings

    def side(curve):
        return {"offset_seconds": [0, 1, 61], "cells": {"original": {"capacity": curve}}}

    def pair(curve):
        return {"clean": side([4, 10, 15]), "treated": side(curve)}

    examples = [
        pair([3, 10, 16]),
        pair([5, 11, 14]),
        pair([4, 10, 15]),
        pair([4, 9, 15]),
        pair([4, 10, 16]),
    ]
    assert crossings(examples, "original") == {
        "crossing": 2,
        "identical": 1,
        "never_lower": 1,
        "never_higher": 1,
    }
    examples[0]["treated"]["offset_seconds"][1] = 2
    with pytest.raises(ValueError, match="offset"):
        crossings(examples, "original")
