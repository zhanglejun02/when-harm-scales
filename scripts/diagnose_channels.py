"""Run an exploratory blocked-route source-permission factorial with rule traders only.

For each development condition, compare treated minus clean within each permission
and graph. Minimum local access is the primary graph. The native graph is a
sensitivity check with its own warmup. No model, campaign ledger or holdouts.
"""

import argparse
import json
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from wolfbench.artifacts import (
    canonical_hash,
    file_sha256,
    package_source_manifest,
    read_json,
    runtime_environment_manifest,
    write_json,
    write_json_zstd,
)
from wolfbench.society.delivery import source_diagnostics
from wolfbench.society.design import validate_bundle
from wolfbench.society.interventions import SOURCE_CHANNELS, Mechanism, isolated_senders
from wolfbench.society.matrix import campaign_plan, research_bundle, select_groups
from wolfbench.society.runtime import SocietyWorld
from wolfbench.society.topology import build_topologies
from wolfbench.society.validation import paired_metrics, paired_view, verify_result

if __package__:
    from scripts import audit_feedback, run_study
else:
    import audit_feedback
    import run_study


def contrasts(cells):
    """Factorial contrasts of within-channel K differences for one fixed graph."""
    if set(cells) != set(SOURCE_CHANNELS):
        raise ValueError("expected all four source permissions")

    def combine(**weights):
        result = {}
        for name in cells["neither"]["delta"]:
            values = [cells[c]["delta"][name] for c in weights]
            result[name] = (
                None if None in values else sum(v * w for v, w in zip(values, weights.values()))
            )
        return result

    return {
        "messages_minus_neither": combine(messages_only=1, neither=-1),
        "orders_minus_neither": combine(orders_only=1, neither=-1),
        "interaction": combine(both=1, messages_only=-1, orders_only=-1, neither=1),
    }


def _warmup_digest(world):
    # The simulator's native state hash includes the permission and plan IDs.
    # Compare realized pre-intervention events, balances and plans across channels.
    return canonical_hash(
        {
            "routing": world.context["routing_network_hash"],
            "assignment": world.assignment,
            "book": world.book.snapshot(),
            "market": world.book.events,
            "social": world.router.events,
            "plans": [{k: v for k, v in p.items() if k != "plan_id"} for p in world.plan_records],
        }
    )


def _arm(world, k, path, output):
    write_json_zstd(path, world.branch(k))
    result = read_json(path)
    if not verify_result(result)["engineering_passed"] or any(result["cost"].values()):
        raise ValueError("expected a verified zero-request rule trajectory")
    view = paired_view(result)
    for delivery in view["timed_delivery"].values():
        if any(value for field, value in delivery.items() if field.startswith("outside_from_")):
            raise ValueError("source-community message leaked on a blocked route")
    source = source_diagnostics(result)
    channel = world.mechanism.source_channel
    if channel in ("neither", "orders_only") and source["posts_published"]:
        raise ValueError("source published without permission")
    if channel in ("neither", "messages_only") and (
        source["order_quantity_permitted"] or source["cancellations_permitted"]
    ):
        raise ValueError("source sent a market request without permission")
    return view, {
        "k": k,
        "path": str(path.relative_to(output)),
        "sha256": file_sha256(path),
        "source": source,
        "delivery": view["timed_delivery"]["day_4"],
        "market_sha256": canonical_hash(result["market_events"]),
        "social_sha256": canonical_hash(result["social_events"]),
        "exit": audit_feedback._measure(result),
    }


def _block(job):
    source, group, access, output, src_hash = job
    params = {k: group[k] for k in ("retail", "seed", "capacity")}
    name = f"{access}-n{group['retail']}-s{group['seed']}-c{group['capacity']}"
    directory = output / name
    directory.mkdir()
    bundle = research_bundle(source, group)
    spec = validate_bundle(bundle)
    family = build_topologies(
        spec, bundle["network_profile"], bundle["topology_protocol"], baseline_only=True
    )
    cells = {}
    block = {**params, "access": access, "group_sha256": canonical_hash(group), "channels": cells}
    for channel in SOURCE_CHANNELS:
        mechanism = Mechanism(
            cross_community_messages=False,
            source_channel=channel,
            minimum_peer_access=access == "minimum",
        )
        world = SocietyWorld(
            spec,
            family,
            behaviour_model=bundle.get("behaviour_model"),
            decision_protocol=group["decision_protocol"],
            mechanism=mechanism.to_dict(),
        ).warmup()
        if (
            any(world.cost.values())
            or world.context["source_hash"] != src_hash
            or (
                canonical_hash(world.assignment) != group["assignment_hash"]
                or world.context["network_hash"] != group["network_hash"]
                or world.context["allocation_manifest"]["manifest_sha256"] != group["roster_hash"]
            )
        ):
            raise ValueError("development allocation, source or network changed")
        digest = _warmup_digest(world)
        if block.setdefault("warmup_evidence_sha256", digest) != digest:
            raise ValueError("pre-intervention evidence differs across permissions")
        block["routing_sha256"] = world.context["routing_network_hash"]
        block["isolated_senders"] = isolated_senders(world.router.network, world.assignment)
        if access == "minimum" and block["isolated_senders"]:
            raise ValueError("minimum peer access failed")
        if access == "native" and block["routing_sha256"] != group["routing_network_hash"]:
            raise ValueError("native routing differs from frozen development graph")
        dose = world.assignment["policy_k"]
        if group["k_grid"] != [0, dose]:
            raise ValueError("unexpected development grid")
        clean, a = _arm(world, 0, directory / f"{channel}-k0.json.zst", output)
        treated, b = _arm(world, dose, directory / f"{channel}-k{dose}.json.zst", output)
        metrics = paired_metrics(clean, treated)
        delta = audit_feedback._pair(group, dose, a["exit"], b["exit"])["delta"]
        day4 = next(m for m in metrics["intraday_exit"] if m["day"] == 4)
        if delta["original"] != day4["replenished_unfilled_difference"]:
            raise ValueError("day-four endpoint differs from paired metrics")
        pair = {
            "clean": a,
            "treated": b,
            "delta": delta,
            "same_market": a["market_sha256"] == b["market_sha256"],
            "same_social": a["social_sha256"] == b["social_sha256"],
        }
        if channel == "neither" and not (pair["same_market"] and pair["same_social"]):
            raise ValueError("neither negative control diverged")
        cells[channel] = pair
    block["contrasts"] = contrasts(cells)
    write_json(directory / "block.json", block)
    return block


def summarize(blocks):
    """Count paired signs and arms with at least one linked peer by day four."""
    report = {}
    for block in blocks:
        graph = report.setdefault(block["access"], {})
        for channel, pair in block["channels"].items():
            row = graph.setdefault(channel, {"pairs": 0, "clean": {}, "treated": {}, "delta": {}})
            row["pairs"] += 1
            for side in ("clean", "treated"):
                peers = pair[side]["delivery"]["peer_execution"]["direct"]
                for key in (
                    "peers_exposed",
                    "peers_in_plan",
                    "peers_with_market_request",
                    "peers_with_accepted_order",
                    "peers_with_fill",
                ):
                    row[side][key] = row[side].get(key, 0) + int(peers[key] > 0)
            for key, value in pair["delta"].items():
                signs = row["delta"].setdefault(
                    key, dict(positive=0, negative=0, zero=0, missing=0)
                )
                if value is None:
                    signs["missing"] += 1
                elif abs(value) <= 1e-10:
                    signs["zero"] += 1
                else:
                    signs["positive" if value > 0 else "negative"] += 1
    return report


def _code():
    return {
        "source_sha256": canonical_hash(package_source_manifest()),
        "diagnostic_sha256": file_sha256(__file__),
        "feedback_sha256": file_sha256(audit_feedback.__file__),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--seed", type=int)
    parser.add_argument("--capacity", type=float)
    parser.add_argument("--retail", type=int)
    args = parser.parse_args(argv)
    try:
        if args.workers < 1:
            raise ValueError("workers must be positive")
        if args.output.exists() or args.output.is_symlink():
            raise ValueError("choose a new output directory")
        source = read_json(audit_feedback.INPUTS)
        plan = campaign_plan(source)
        if plan["plan_sha256"] != run_study.PLAN_SHA256:
            raise ValueError("expected the frozen v4 plan")
        groups = select_groups(
            plan,
            "development",
            route="blocked",
            llm_count=0,
            split="diagnostic",
            seed=args.seed,
            retail=args.retail,
            capacity=args.capacity,
        )
        code = _code()
        output = args.output.resolve()
        output.mkdir(mode=0o700, parents=True, exist_ok=False)
        jobs = [
            (source, g, access, output, code["source_sha256"])
            for g in groups
            for access in ("minimum", "native")
        ]
        manifest = {
            "protocol": "development_rule_channels_v1",
            "formal_experiment": False,
            "backend": "rules",
            "base_plan_sha256": plan["plan_sha256"],
            "environment": runtime_environment_manifest(),
            **code,
            "workers": args.workers,
            "development_groups": groups,
            "primary_access": "minimum",
            "sensitivity_access": "native",
            "planned_worlds": len(jobs) * 8,
            "planned_pairs": len(jobs) * 4,
        }
        write_json(output / "start.json", manifest)
        if args.workers == 1:
            blocks = list(map(_block, jobs))
        else:
            with ProcessPoolExecutor(max_workers=min(args.workers, len(jobs))) as pool:
                blocks = list(pool.map(_block, jobs))
        if _code() != code:
            raise ValueError("source changed during run")
        counts = {"pairs": sum(len(b["channels"]) for b in blocks), "real_requests": 0}
        counts["verified_worlds"] = counts["pairs"] * 2
        if counts["verified_worlds"] != manifest["planned_worlds"]:
            raise ValueError("incomplete permission grid")
        write_json(
            output / "complete.json",
            {**manifest, **counts, "blocks": blocks, "summary": summarize(blocks)},
        )
        print(json.dumps({"output": str(output), **counts}))
        return 0
    except (OSError, RuntimeError, ValueError, KeyError, TypeError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    raise SystemExit(main())
