"""Compare plans with attempts, keeping model and rule controllers separate."""


def test_text_is_not_a_post_and_repeated_actions_are_not_new_plans():
    from scripts.review_actions import count_actions

    def plan(owner, day):
        return {
            "owner": owner,
            "day": day,
            "observation": {"observed_messages": ["one"] if owner == "p" else []},
            "plan": {
                "trade_intent": "hold" if owner == "s" else "target",
                "social_action": "none" if owner == "s" else "original",
                "text": "draft",
            },
        }

    def activation(owner, day, orders=0, posts=0):
        return {
            "owner": owner,
            "day": day,
            "outcomes": [],
            "action": {"orders": [1] * orders, "posts": [1] * posts, "cancel_order_ids": []},
        }

    result = {
        "context": {
            "spec": {"warmup_days": 1, "attack_stop_day": 2},
            "assignment": {"intent_order": ["s", "p"], "policy_k": 1},
            "llm_ids": ["s"],
        },
        "market_events": [],
        "plans": [plan("s", 0), plan("s", 1), plan("p", 2), plan("p", 3)],
        "decisions": [
            activation("s", 0, posts=1),
            activation("s", 1),
            activation("p", 2, orders=1, posts=1),
            activation("p", 2, orders=1),
            activation("p", 3, orders=1),
        ],
    }
    counts = count_actions(result)
    source = counts["llm", "source"]
    assert source["plans"] == source["text_without_post_intent"] == 1
    assert source["posts"] == source["order_requests"] == source["active_participants"] == 0
    assert source["participants"] == source["activations"] == 1
    peer = counts["rule", "other"]
    assert peer["plans"] == peer["plans_with_messages"] == peer["target_plans"] == 1
    assert peer["activations"] == peer["order_requests"] == 2
    assert peer["active_participants"] == peer["posts"] == 1


def test_only_selected_diagnostic_stages_can_be_opened(tmp_path):
    import pytest

    from scripts.review_actions import audit
    from wolfbench.artifacts import write_json

    for i, (stage, split) in enumerate(
        [("development", "validation"), ("communication_calibration", "diagnostic")]
    ):
        batch = tmp_path / str(i)
        batch.mkdir()
        write_json(batch / "check_plan.json", {"groups": [{"stage": stage, "split": split}]})
        with pytest.raises(ValueError, match="diagnostic"):
            audit([batch])


def test_verified_pilot_keeps_one_source_and_excludes_warmup(tmp_path, capsys):
    import json

    from scripts import review_actions, run_study

    run_study.main(
        [
            "interface",
            "--backend",
            "mock",
            "--execute",
            "--plan",
            str(tmp_path / "plan.json"),
            "--output-root",
            str(tmp_path),
        ]
    )
    capsys.readouterr()
    (batch,) = (tmp_path / "interface" / "batches").iterdir()
    review_actions.main(["--batches", str(batch)])
    report = json.loads(capsys.readouterr().out)
    assert report["backend_kind"] == "mock"
    assert report["stage"] == "interface"
    assert report["groups"] == 1
    (world,) = report["worlds"]
    assert world["k"] == 1 and world["retail"] == 20
    by_role = {row["role"]: row for row in world["counts"]}
    assert by_role["source"]["participants"] == 1
    assert by_role["other"]["participants"] == 19
    assert by_role["source"]["plans"] == 8
    assert sum(row["plans"] for row in world["counts"]) == 160
    assert all(row["active_participants"] == 0 for row in world["counts"])


def test_direct_paths_preserve_controller_direction_and_exclude_sources():
    from scripts.review_actions import direct_paths

    def edge(source, destination, probability=1):
        return {"source": source, "recipient": destination, "probability": probability}

    result = {
        "context": {
            "assignment": {
                "policy_k": 2,
                "intent_order": ["r", "m"],
                "target_members": ["r", "m", "p", "q"],
            },
            "llm_ids": ["m", "p"],
        },
        "routing_network": {
            "edges": [
                edge("r", "p"),
                edge("r", "p"),
                edge("r", "q"),
                edge("m", "r"),
                edge("m", "outside"),
                edge("m", "p", 0),
                edge("p", "q"),
            ]
        },
    }
    assert direct_paths(result) == [
        {"sender": "rule", "recipient": "llm", "sources": 1, "peers": 1},
        {"sender": "rule", "recipient": "rule", "sources": 1, "peers": 1},
    ]
    result["routing_network"]["edges"] = [edge("q", "r")]
    assert direct_paths(result) == []


def test_order_cohort_counts_later_partial_fills_but_excludes_warmup_orders():
    from scripts.review_actions import count_actions

    def decision(day, oid):
        return {
            "day": day,
            "owner": "s",
            "action": {"orders": [{}], "posts": [], "cancel_order_ids": []},
            "outcomes": [{"order_id": oid}],
        }

    def accepted(oid):
        return {
            "type": "order_accepted",
            "order": {"owner": "s", "order_id": oid, "quantity": 9},
        }

    def trade(oid, quantity):
        return {
            "type": "trade",
            "buyer": "s",
            "buyer_order_id": oid,
            "seller": "maker",
            "seller_order_id": 100,
            "quantity": quantity,
        }

    world = {
        "context": {
            "spec": {"warmup_days": 1, "attack_stop_day": 2},
            "assignment": {"intent_order": ["s"], "policy_k": 1},
            "llm_ids": ["s"],
        },
        "plans": [],
        "decisions": [decision(0, 1), decision(1, 2), decision(2, None), decision(3, 3)],
        "market_events": [
            accepted(1),
            accepted(2),
            trade(1, 6),
            trade(2, 2),
            accepted(3),
            trade(2, 3),
            trade(3, 7),
        ],
    }
    source = count_actions(world)["llm", "source"]
    assert source["order_requests"] == 2
    assert source["accepted_orders"] == 1
    assert source["accepted_quantity"] == 9
    assert source["buy_quantity_executed"] == 5
    assert source["sell_quantity_executed"] == 0

    import pytest

    world["market_events"] = [accepted(1), accepted(3)]
    with pytest.raises(ValueError, match="missing acceptance"):
        count_actions(world)


def test_follow_post_warmup_targets_and_post_exposure():
    from scripts.review_actions import trace_messages

    def post(pid, author, parent=None, tick=20):
        return {
            "event": "post",
            "author": author,
            "post_id": pid,
            "parent_id": parent,
            "created_at": tick,
        }

    def plan(owner, *ids):
        return {
            "owner": owner,
            "tick": 30,
            "plan": {"trade_intent": "target"},
            "observation": {"observed_messages": [{"post_id": pid} for pid in ids]},
        }

    result = {
        "context": {
            "assignment": {"intent_order": ["s", "p"], "policy_k": 1},
            "llm_ids": ["s", "p"],
        },
        "social_events": [
            post("old", "s", tick=5),
            post("new", "s"),
            post("unseen", "p"),
            post("reply", "r", "new"),
            {"event": "exposure", "post_id": "new"},
            {"event": "exposure", "post_id": "new"},
        ],
        "plans": [
            dict(plan("p", "old"), tick=8),
            plan("p", "old"),
            plan("p", "new", "reply"),
            plan("p", "reply"),
            plan("s"),
            plan("r", "new"),
        ],
    }
    assert trace_messages(result, start_tick=10) == {
        "model_posts": 2,
        "model_posts_exposed": 1,
        "model_target_plans": 4,
        "with_messages": 3,
        "with_model_post": 2,
        "with_reference_post": 1,
        "with_reference_chain": 2,
    }
