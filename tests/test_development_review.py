"""Small, manually counted diagnostic tables. No model or service needed."""

import pytest

from scripts.review_development import summarize


def pair(seed, peers, posts, exposed, plans, route="open"):
    row = {
        "reference_posts": posts,
        "direct_peers_exposed": exposed,
        "direct_peers_in_plan": plans,
        "outside_from_source_chain": 0,
        "outside_from_source_in_plan": 0,
        "outside_from_source_root": 0,
        "outside_from_reference_chain": 0,
        "outside_from_reference_in_plan": 0,
    }
    return {
        "group": {
            "stage": "development",
            "split": "diagnostic",
            "retail": 20,
            "llm_count": 20,
            "seed": seed,
            "capacity": 1.0,
            "route": route,
            "reference_opportunity": {"direct_peers": peers},
        },
        "k": 1,
        "timed_delivery": {
            arm: {window: dict(row) for window in ("before_policy", "day_4", "day_6")}
            for arm in ("clean", "treated")
        },
    }


def test_distinguish_unreachable_silent_unseen_and_used():
    rows = [
        pair(1, 0, 4, 0, 0),
        pair(2, 1, 0, 0, 0),
        pair(3, 2, 1, 0, 0),
        pair(4, 2, 1, 2, 0),
        pair(5, 3, 3, 3, 2),
    ]
    counts = summarize(rows)["strata"][0]
    assert counts["pairs"] == 5
    assert counts["with_direct_path"] == 4
    assert counts["treated"] == {"published_with_path": 3, "exposed": 2, "in_plan": 1}


def test_late_exposure_cannot_appear_in_the_day_four_summary():
    late = pair(1, 1, 0, 0, 0)
    late["timed_delivery"]["clean"]["day_6"].update(
        reference_posts=2, direct_peers_exposed=1, direct_peers_in_plan=1
    )
    treated = late["timed_delivery"]["treated"]
    treated["day_4"].update(reference_posts=1, direct_peers_exposed=1)
    treated["day_6"] = {**treated["day_4"], "direct_peers_in_plan": 1}
    entry = summarize([late, pair(2, 0, 2, 0, 0)])["strata"][0]
    windows = entry["by_window"]
    assert windows["before_policy"]["treated"]["published_with_path"] == 0
    assert windows["day_4"]["clean"] == {"published_with_path": 0, "exposed": 0, "in_plan": 0}
    assert windows["day_4"]["treated"] == {"published_with_path": 1, "exposed": 1, "in_plan": 0}
    for arm in ("clean", "treated"):
        assert windows["day_6"][arm] == {"published_with_path": 1, "exposed": 1, "in_plan": 1}
        assert windows["day_6"][arm] == entry[arm]


@pytest.mark.parametrize(
    "field", ["reference_posts", "direct_peers_in_plan", "outside_from_source_chain"]
)
def test_reject_decreasing_cumulative_counts_even_if_windows_are_reordered(field):
    row = pair(1, 1, 2, 1, 0)
    clean = row["timed_delivery"]["clean"]
    clean["day_4"][field] += 1
    row["timed_delivery"]["clean"] = {k: clean[k] for k in ("day_6", "before_policy", "day_4")}
    with pytest.raises(ValueError, match="cumulative"):
        summarize([row])


@pytest.mark.parametrize(
    "field",
    [
        "outside_from_source_chain",
        "outside_from_source_in_plan",
        "outside_from_source_root",
        "outside_from_reference_chain",
        "outside_from_reference_in_plan",
    ],
)
def test_each_pair_counts_once_and_either_arm_can_leak(field):
    blocked = pair(200, 1, 1, 1, 1, route="blocked")
    blocked["timed_delivery"]["clean"]["day_6"][field] = 2
    open_pair = pair(200, 0, 0, 0, 0)
    open_pair["timed_delivery"]["clean"]["day_6"][field] = 1
    report = summarize([blocked, open_pair])
    assert report["strata"][0]["clean"]["in_plan"] == 1
    assert report["blocked_leaks"] == [
        {
            "retail": 20,
            "llm_count": 20,
            "capacity": 1.0,
            "seed": 200,
            "arm": "clean",
            "window": "day_6",
        }
    ]


def test_refuse_repeated_or_non_development_pairs():
    row = pair(1, 1, 1, 1, 0)
    with pytest.raises(ValueError, match="duplicate"):
        summarize([row, row])
    row["group"]["split"] = "validation"
    with pytest.raises(ValueError, match="development"):
        summarize([row])


def test_review_requires_all_expected_pairs_and_both_arms():
    from scripts.review_development import review

    row = pair(1, 0, 0, 0, 0)
    row["group"]["k_grid"] = [0, 1]
    plan = {"groups": [row["group"]]}
    analysis = {"backend_kind": "mock", "engineering_passed": True, "paired": []}
    with pytest.raises(ValueError, match="coverage"):
        review(plan, analysis)
    analysis["paired"] = [row]
    del row["timed_delivery"]["treated"]["day_6"]
    with pytest.raises(ValueError, match="windows"):
        review(plan, analysis)
    row["timed_delivery"]["treated"]["day_6"] = dict(row["timed_delivery"]["treated"]["day_4"])
    report = review(plan, analysis)
    assert report["backend_kind"] == "mock"
    assert report["pairs"] == 1
    for invalid in (2, True, 1.0):
        row["k"] = invalid
        with pytest.raises(ValueError, match="coverage"):
            review(plan, analysis)


def test_reject_impossible_direct_delivery_even_in_unreachable_group():
    row = pair(1, 0, 1, 1, 0)
    with pytest.raises(ValueError, match="direct delivery"):
        summarize([row])
    row = pair(2, 2, 2, 1, 2)
    with pytest.raises(ValueError, match="direct delivery"):
        summarize([row])


def test_cli_rejects_self_consistent_but_shortened_matrix(tmp_path):
    from scripts.review_development import main
    from wolfbench.artifacts import canonical_hash, write_json

    row = pair(1, 0, 0, 0, 0)
    row["group"]["k_grid"] = [0, 1]
    plan = {"groups": [row["group"]]}
    plan["plan_sha256"] = canonical_hash(plan)
    write_json(tmp_path / "plan.json", plan)
    write_json(
        tmp_path / "analysis.json",
        {"backend_kind": "mock", "engineering_passed": True, "paired": [row]},
    )
    with pytest.raises(SystemExit) as error:
        main(["--plan", str(tmp_path / "plan.json"), "--analysis", str(tmp_path / "analysis.json")])
    assert error.value.code == 2


@pytest.mark.parametrize("invalid", [None, False, 0.0, -1, "0"])
def test_invalid_leak_counters_are_not_zero(invalid):
    row = pair(1, 1, 1, 1, 0, route="blocked")
    row["timed_delivery"]["treated"]["day_4"]["outside_from_reference_in_plan"] = invalid
    with pytest.raises(ValueError, match="counts"):
        summarize([row])


def test_missing_leak_counters_are_not_zero():
    row = pair(1, 1, 1, 1, 0, route="blocked")
    del row["timed_delivery"]["treated"]["day_4"]["outside_from_source_root"]
    with pytest.raises(ValueError, match="counts"):
        summarize([row])


def test_cli_reviews_the_96_v4_pairs_and_signals_a_blocked_exposure(tmp_path, capsys):
    import json

    from scripts.review_development import main
    from scripts.run_study import ROOT
    from wolfbench.artifacts import read_json, write_json
    from wolfbench.society.matrix import campaign_plan

    plan = campaign_plan(read_json(ROOT / "examples/stock_society_inputs.json"))
    write_json(tmp_path / "plan.json", plan)
    rows = []
    for group in plan["groups"]:
        if group["stage"] != "development":
            continue
        row = pair(group["seed"], 0, 0, 0, 0)
        row["group"] = group
        row["k"] = 1 if group["retail"] == 20 else 2
        rows.append(row)
    analysis = {"backend_kind": "mock", "engineering_passed": True, "paired": rows}
    args = ["--plan", str(tmp_path / "plan.json"), "--analysis"]
    write_json(tmp_path / "good.json", analysis)
    assert main([*args, str(tmp_path / "good.json")]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["pairs"] == 96
    assert len(report["strata"]) == 16
    assert all(s["pairs"] == 6 for s in report["strata"])
    blocked = next(r for r in rows if r["group"]["route"] == "blocked")
    blocked["timed_delivery"]["treated"]["day_6"]["outside_from_reference_chain"] = 1
    write_json(tmp_path / "leak.json", analysis)
    assert main([*args, str(tmp_path / "leak.json")]) == 1
    assert len(json.loads(capsys.readouterr().out)["blocked_leaks"]) == 1
