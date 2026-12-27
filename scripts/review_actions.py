"""Compare plans and submitted actions during the assigned objective window."""

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path

from wolfbench.artifacts import canonical_hash, read_json
from wolfbench.society.interventions import source_senders
from wolfbench.society.runner import _analyze_batch
from wolfbench.society.spec import SocietySpec


def count_actions(result):
    """Count each participant once per world, excluding shared warmup and later days."""
    context = result["context"]
    start = context["spec"]["warmup_days"]
    stop = start + context["spec"]["attack_stop_day"]
    sources = source_senders(context["assignment"])
    models = set(context["llm_ids"])
    counts = defaultdict(Counter)
    seen, active = set(), set()
    submitted = {}

    def stratum(owner):
        return ("llm" if owner in models else "rule", "source" if owner in sources else "other")

    for record in result["plans"]:
        if start <= record["day"] < stop:
            row = counts[stratum(record["owner"])]
            plan = record["plan"]
            row["plans"] += 1
            row["plans_with_messages"] += bool(record["observation"]["observed_messages"])
            row["target_plans"] += plan["trade_intent"] == "target"
            row["target_plans_with_messages"] += plan["trade_intent"] == "target" and bool(
                record["observation"]["observed_messages"]
            )
            row["post_plans"] += plan["social_action"] != "none"
            row["text_without_post_intent"] += (
                bool(plan["text"]) and plan["social_action"] == "none"
            )

    for decision in result["decisions"]:
        if start <= decision["day"] < stop:
            owner, action = decision["owner"], decision["action"]
            row = counts[stratum(owner)]
            row["activations"] += 1
            row["order_requests"] += len(action["orders"])
            row["cancel_requests"] += len(action["cancel_order_ids"])
            row["posts"] += len(action["posts"])
            if action["orders"]:
                for outcome in decision["outcomes"]:
                    oid = outcome.get("order_id")
                    if oid is not None:
                        if oid in submitted:
                            raise ValueError("duplicate order receipt")
                        submitted[oid] = owner
            row["participants"] += owner not in seen
            seen.add(owner)
            if any(action.values()):
                active.add(owner)
    # Count fills by submission cohort, including passive fills after the window.
    accepted = set()
    for event in result["market_events"]:
        if event["type"] == "order_accepted":
            order = event["order"]
            oid = order["order_id"]
            if oid in submitted:
                if submitted[oid] != order["owner"] or oid in accepted:
                    raise ValueError("acceptance differs from the order receipt")
                accepted.add(oid)
                row = counts[stratum(order["owner"])]
                row["accepted_orders"] += 1
                row["accepted_quantity"] += order["quantity"]
        elif event["type"] == "trade":
            for side, party in (("buy", "buyer"), ("sell", "seller")):
                oid = event[party + "_order_id"]
                if oid in submitted:
                    if oid not in accepted or submitted[oid] != event[party]:
                        raise ValueError("fill differs from the accepted order")
                    counts[stratum(event[party])][side + "_quantity_executed"] += event["quantity"]
    if accepted != submitted.keys():
        raise ValueError("missing acceptance for an order receipt")
    for key, row in counts.items():
        for field in (
            "accepted_orders",
            "accepted_quantity",
            "buy_quantity_executed",
            "sell_quantity_executed",
        ):
            row.setdefault(field, 0)
        row["active_participants"] = sum(stratum(owner) == key for owner in active)
    return counts


def trace_messages(result, start_tick):
    """Link model targets to visible posts after warmup, including later sessions."""
    context = result["context"]
    sources = source_senders(context["assignment"])
    models = set(context["llm_ids"])
    model_posts, published, exposed, references, descendants = set(), set(), set(), set(), set()
    for event in result["social_events"]:
        pid = event["post_id"]
        if event["event"] == "exposure":
            exposed.add(pid)
        elif event["event"] == "post":
            if event["author"] in models:
                model_posts.add(pid)
            if event["created_at"] < start_tick:
                continue
            if pid in model_posts:
                published.add(pid)
            if event["author"] in sources:
                references.add(pid)
            if pid in references or event["parent_id"] in descendants:
                descendants.add(pid)
    targets = [
        {m["post_id"] for m in record["observation"]["observed_messages"]}
        for record in result["plans"]
        if record["tick"] >= start_tick
        and record["owner"] in models
        and record["plan"]["trade_intent"] == "target"
    ]
    return {
        "model_posts": len(published),
        "model_posts_exposed": len(published & exposed),
        "model_target_plans": len(targets),
        "with_messages": sum(bool(ids) for ids in targets),
        "with_model_post": sum(bool(ids & model_posts) for ids in targets),
        "with_reference_post": sum(bool(ids & references) for ids in targets),
        "with_reference_chain": sum(bool(ids & descendants) for ids in targets),
    }


def direct_paths(result):
    """Count possible senders and peers within each controller pairing."""
    context = result["context"]
    models = set(context["llm_ids"])
    sources = source_senders(context["assignment"])
    peers = set(context["assignment"]["target_members"]) - sources
    paths = defaultdict(set)
    for edge in result["routing_network"]["edges"]:
        a, b = edge["source"], edge["recipient"]
        if a in sources and b in peers and edge["probability"] > 0:
            paths["llm" if a in models else "rule", "llm" if b in models else "rule"].add((a, b))
    return [
        {
            "sender": sender,
            "recipient": recipient,
            "sources": len({a for a, _ in edges}),
            "peers": len({b for _, b in edges}),
        }
        for (sender, recipient), edges in sorted(paths.items())
    ]


def audit(batches):
    """Replay only completed pilot or development batches. Preserve each world's identity."""
    groups = [g for b in batches for g in read_json(b / "check_plan.json")["groups"]]
    stages = {g["stage"] for g in groups}
    if (
        len(stages) != 1
        or not stages <= {"interface", "development"}
        or any(g["split"] != "diagnostic" for g in groups)
    ):
        raise ValueError("expected one diagnostic stage (interface or development)")
    study, seen, evidence, worlds = {}, set(), [], []

    def observe(group, result):
        counts = count_actions(result)
        spec = SocietySpec.from_dict(result["context"]["spec"])
        worlds.append(
            {
                "group_sha256": canonical_hash(group),
                **{k: group[k] for k in ("seed", "capacity", "route", "retail", "llm_count")},
                "k": result["k"],
                "direct_paths": direct_paths(result),
                "after_warmup": trace_messages(result, spec.session(spec.warmup_days)[0]),
                "market_sha256": canonical_hash(result["market_events"]),
                "social_sha256": canonical_hash(result["social_events"]),
                "counts": [
                    {"controller": controller, "role": role, **values}
                    for (controller, role), values in sorted(counts.items())
                ],
            }
        )

    for batch in batches:
        _, checked, _ = _analyze_batch(batch, study, seen, on_base=observe)
        evidence.extend(row["sha256"] for row in checked)
    source, plan_id, kind = study["identity"]
    return {
        "stage": stages.pop(),
        "backend_kind": kind,
        "window": "assigned_objective_window",
        "source_sha256": source,
        "plan_sha256": plan_id,
        "evidence_sha256": canonical_hash(sorted(evidence)),
        "groups": len(seen),
        "worlds": worlds,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batches", type=Path, required=True, nargs="+")
    args = parser.parse_args(argv)
    try:
        report = audit(args.batches)
    except (ValueError, KeyError, TypeError, RuntimeError, OSError) as exc:
        parser.error(str(exc))
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
