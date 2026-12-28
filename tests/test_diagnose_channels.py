"""Offline source permissions, using only development conditions."""

import pytest


def test_channel_contrast_uses_all_four_permissions_and_keeps_missing_values():
    from scripts.diagnose_channels import contrasts

    effects = {"both": 0.6, "orders_only": 0.35, "messages_only": 0.15, "neither": 0.05}
    cells = {c: {"delta": {"original": value, "static": None}} for c, value in effects.items()}
    actual = contrasts(cells)
    assert actual["messages_minus_neither"]["original"] == pytest.approx(0.10)
    assert actual["orders_minus_neither"]["original"] == pytest.approx(0.30)
    assert actual["interaction"]["original"] == pytest.approx(0.15)
    assert all(row["static"] is None for row in actual.values())
    del cells["orders_only"]
    with pytest.raises(ValueError, match="permissions"):
        contrasts(cells)


def test_real_development_slice_replays_both_graphs_and_keeps_evidence(tmp_path):
    from scripts.diagnose_channels import main
    from wolfbench.artifacts import file_sha256, read_json

    output = tmp_path / "channel-run"
    args = [
        "--seed",
        "101",
        "--retail",
        "20",
        "--capacity",
        "0.5",
        "--output",
        str(output),
        "--workers",
        "2",
    ]
    assert main(args) == 0
    report = read_json(output / "complete.json")
    assert report["verified_worlds"] == 16
    assert report["pairs"] == 8
    assert report["formal_experiment"] is False and report["backend"] == "rules"
    assert report["real_requests"] == 0
    minimum, native = report["blocks"]
    assert minimum["access"] == "minimum" and native["access"] == "native"
    assert minimum["routing_sha256"] != native["routing_sha256"]
    assert minimum["isolated_senders"] == []
    assert len(native["isolated_senders"]) == 1
    for block in report["blocks"]:
        assert set(block["channels"]) == {"messages_only", "orders_only", "both", "neither"}
        neither = block["channels"]["neither"]
        assert all(v == 0 for v in neither["delta"].values())
        assert neither["same_market"] and neither["same_social"]
        for channel, pair in block["channels"].items():
            assert pair["treated"]["k"] == 1 and pair["clean"]["k"] == 0
            for arm in ("clean", "treated"):
                row = pair[arm]
                assert file_sha256(output / row["path"]) == row["sha256"]
                assert row["exit"]["effective_quantity"] > 0
                assert row["delivery"]["outside_from_source_chain"] == 0
                if channel in ("neither", "messages_only"):
                    assert row["source"]["order_quantity_permitted"] == 0
                if channel in ("neither", "orders_only"):
                    assert row["source"]["posts_published"] == 0
    assert native["channels"]["messages_only"]["same_market"]
    assert minimum["channels"]["messages_only"]["treated"]["delivery"]["direct_peers_in_plan"] > 0
    with pytest.raises(SystemExit):
        main(args)
    assert read_json(output / "complete.json") == report


def test_reject_non_development_condition_before_creating_output(tmp_path):
    from scripts.diagnose_channels import main

    output = tmp_path / "invalid"
    with pytest.raises(SystemExit):
        main(["--output", str(output), "--seed", "5001"])
    assert not output.exists()


def test_summary_keeps_missing_and_unexposed_pairs_and_counts_people_once():
    from scripts.diagnose_channels import summarize

    def arm(n):
        return {
            "delivery": {
                "peer_execution": {
                    "direct": {
                        "peers_in_plan": n,
                        "peers_with_market_request": n,
                        "peers_with_accepted_order": n,
                        "peers_with_fill": n,
                        "peers_exposed": n,
                    }
                }
            }
        }

    blocks = []
    for i, d in enumerate([0.5, -0.25, 0.0, None]):
        cell = {"clean": arm(0), "treated": arm(2 if i == 0 else 0), "delta": {"original": d}}
        blocks.append({"access": "minimum", "channels": {"messages_only": cell}})
    result = summarize(blocks)["minimum"]["messages_only"]
    assert result["pairs"] == 4
    assert result["delta"]["original"] == {"positive": 1, "negative": 1, "zero": 1, "missing": 1}
    assert result["treated"]["peers_in_plan"] == 1
    assert result["clean"]["peers_with_fill"] == 0
