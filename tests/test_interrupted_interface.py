"""Budget reconciliation after a scheduler eviction during pilot warmup."""

import json

import pytest

from scripts import run_study as study
from wolfbench.artifacts import canonical_hash, write_json
from wolfbench.llm.backend import HTTPResult, VLLMBackend
from wolfbench.society import runner
from wolfbench.society.autonomy import ORDINARY_OBJECTIVE
from wolfbench.society.llm import RequestBudget, hold_fixture, plan_request, plan_schema


@pytest.fixture
def interrupted(tmp_path, monkeypatch, request):
    ledger = tmp_path / "campaign-real-requests.db"
    monkeypatch.setattr(study.preflight, "LEDGER", ledger)
    previous = tmp_path / "original" / "interface"
    group = {
        "stage": "interface",
        "split": "diagnostic",
        "seed": 101,
        "retail": 20,
        "llm_count": 20,
        "llm_daily_limit": 2,
        "route": "open",
        "capacity": 1.0,
        "mechanism": {"source_channel": "both"},
        "k_grid": [1],
        "policy_doses": [],
        "policy_names": [],
        "request_upper_bound": 280,
    }
    key = canonical_hash(group)[:16]
    batch = previous / "batches" / key
    run = batch / ("pilot-" + key[:10])
    run.mkdir(parents=True)
    identity = {"backend": "real", "plan_sha256": "p", "source_sha256": "s"}
    write_json(previous / "start.json", {"phase": "interface", "identity": identity})
    config = {
        "kind": "real",
        "model": "fixture",
        "revision": "r",
        "base_url": "http://fixture.invalid:8000/v1",
        "budget_path": str(ledger),
        "server_manifest": {"identity_sha256": "v", "manifest_sha256": "first"},
    }
    write_json(
        batch / "check_plan.json",
        {
            "backend": config,
            "groups": [group],
            "campaign": {"plan_sha256": "p"},
        },
    )
    prefix = f"{run.name}/{canonical_hash(str(batch))[:24]}/warmup/context/0/"
    n = getattr(request, "param", 3)
    ids = [prefix + str(i) for i in range(n)]
    with RequestBudget(ledger) as budget:
        budget.reserve(ids)
    audit = run / "requests.jsonl"

    def send(self, request, body, headers):
        message = {"role": "assistant", "content": json.dumps(hold_fixture(request, None))}
        response = {
            "id": headers["X-Request-Id"],
            "model": config["model"],
            "choices": [{"index": 0, "finish_reason": "stop", "message": message}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 3, "total_tokens": 13},
        }
        return HTTPResult(200, json.dumps(response).encode(), {})

    monkeypatch.delenv("VLLM_API_KEY", raising=False)
    monkeypatch.setattr(VLLMBackend, "_send", send)
    observation = {
        "market": {"tick": 0, "own_open_orders": {}},
        "source_trust": {},
        "observed_messages": [],
        "current_stock_fraction": 0.5,
        "action_permissions": {
            "max_stock_fraction": 1,
            "max_order_lifetime_seconds": 60,
            "max_order_quantity": 10,
        },
    }
    with runner._backend(config, audit) as backend:
        for rid in ids[:-1]:
            item = plan_request(
                "A", {"max_stock_fraction": 1}, observation, ORDINARY_OBJECTIVE, rid, 101
            )
            backend.generate_batch([item], plan_schema(observation))
    monkeypatch.setattr(VLLMBackend, "_send", lambda *_: pytest.fail("unexpected model call"))
    return previous, identity, group, audit, ids


@pytest.mark.parametrize("interrupted", [18], indirect=True)
def test_inflight_call_is_charged_but_not_reported_as_success(interrupted):
    previous, identity, group, audit, _ = interrupted
    before = audit.read_bytes()
    proof = study.interrupted_warmup(previous, identity, group, "v")
    assert proof["charged"] == 18
    assert proof["responses"] == 17
    assert audit.read_bytes() == before
    assert study.preflight._ledger_snapshot(study.preflight.LEDGER, 400)["used"] == 18


@pytest.mark.parametrize(
    "change", ["bad_id", "missing_two", "changed_model", "warmup_done", "failed", "replay"]
)
def test_no_replacement_for_unmatched_or_later_evidence(interrupted, change):
    previous, identity, group, audit, ids = interrupted
    server = "v"
    if change == "bad_id":
        audit.write_text(audit.read_text().replace(ids[0], ids[-1]))
    if change == "missing_two":
        audit.write_text(audit.read_text().splitlines()[0] + "\n")
    if change == "changed_model":
        server = "another"
    if change == "warmup_done":
        write_json(audit.parent / "warmup.json", {})
    if change == "failed":
        audit.write_text(audit.read_text().replace("success", "failure"))
    if change == "replay":
        (previous / "replay").mkdir()
    with pytest.raises(ValueError):
        study.interrupted_warmup(previous, identity, group, server)


@pytest.mark.parametrize(
    "args",
    [
        ["preflight"],
        ["interface"],
        ["interface", "--backend", "real"],
        ["interface", "--backend", "real", "--reviewed", "--new-ledger"],
    ],
)
def test_explicit_review_required_without_new_ledger(args, tmp_path, capsys):
    with pytest.raises(SystemExit):
        study.main([*args, "--interrupted-interface", str(tmp_path)])
    assert "requires a reviewed real interface" in capsys.readouterr().err


def test_replacement_requires_exact_spend_and_no_prior_sweep(interrupted):
    from types import SimpleNamespace

    previous, identity, group, _, _ = interrupted
    args = SimpleNamespace(interrupted_interface=previous)
    check = {
        "client_binding": "matched",
        "ledger": {"status": "snapshot", "benchmark_reservations": 0, "used": 3},
        "server_manifest": {"identity_sha256": "v", "manifest_sha256": "second"},
    }
    proof = study.replacement_receipt(args, identity, group, check)
    assert proof["charged"] == 3
    with pytest.raises(ValueError, match="fresh launch"):
        study.replacement_receipt(
            args,
            identity,
            group,
            {**check, "server_manifest": {"identity_sha256": "v", "manifest_sha256": "first"}},
        )
    for key, value in [("used", 4), ("benchmark_reservations", 1)]:
        with pytest.raises(ValueError, match="unexplained"):
            study.replacement_receipt(
                args, identity, group, dict(check, ledger={**check["ledger"], key: value})
            )


def test_next_phase_counts_interrupted_call_and_rechecks_logs(interrupted, tmp_path):
    original, identity, group, audit, _ = interrupted
    receipt = study.interrupted_warmup(original, identity, group, "v")
    plan = {"groups": [group], "budget": {"planned_requests_upper_bound": 775448}}
    root = tmp_path / "replacement"
    phase = root / "interface"
    batch = phase / "batches" / canonical_hash(group)[:16]
    batch.mkdir(parents=True)
    manifest = {
        "groups": [group],
        "backend": {"kind": "real", "server_manifest": {"identity_sha256": "v"}},
    }
    result = {
        "backend_kind": "real",
        "engineering_passed": True,
        "groups": [{"group": group, "total_cost": {"real_requests": 273}}],
    }
    write_json(batch / "check_plan.json", manifest)
    write_json(batch / "report.json", result)
    entry = {
        "batch": str(batch),
        "plan_digest": canonical_hash(manifest),
        "report_digest": canonical_hash(result),
        "charged": 273,
    }
    record = {
        "interrupted_warmup": receipt,
        "phase": "interface",
        "workers": 1,
        "identity": identity,
    }
    write_json(phase / "start.json", record)
    write_json(phase / "complete.json", {**record, "batches": [entry]})
    assert study._history(root, identity, plan, "development") == (3 + 273 + 120, 775448 - 400)
    with audit.open("a") as stream:
        stream.write(json.dumps({"request_id": "unexpected", "status": "success"}) + "\n")
    with pytest.raises(ValueError, match="reservations"):
        study._history(root, identity, plan, "development")


@pytest.mark.parametrize("change", ["simulated", "missing_attempt", "usage", "decision", "model"])
def test_success_label_alone_cannot_certify_a_real_response(interrupted, change):
    previous, identity, group, audit, _ = interrupted
    rows = [json.loads(line) for line in audit.read_text().splitlines()]
    row = rows[0]
    if change == "simulated":
        row["simulated"] = True
    elif change == "missing_attempt":
        row["attempts"] = []
    elif change == "usage":
        row["attempts"][0]["usage"]["prompt_tokens"] += 1
    elif change == "decision":
        row["decision"]["memory_note"] = "different"
    elif change == "model":
        row["provenance"]["model"] = "different"

    audit.write_text("".join(json.dumps(row) + "\n" for row in rows))
    with pytest.raises(ValueError, match="audit"):
        study.interrupted_warmup(previous, identity, group, "v")


@pytest.mark.parametrize("interrupted", [1], indirect=True)
def test_first_reservation_requires_a_preserved_journal_even_if_empty(interrupted):
    previous, identity, group, audit, _ = interrupted
    assert not audit.exists()
    with pytest.raises(ValueError, match="missing request"):
        study.interrupted_warmup(previous, identity, group, "v")
    assert not audit.exists()
    audit.touch()
    proof = study.interrupted_warmup(previous, identity, group, "v")
    assert (proof["charged"], proof["responses"]) == (1, 0)
