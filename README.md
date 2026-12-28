# WolfSociety

**Can a message you never received make it harder to sell?**

![Five communities share one order book. Messages stop at community boundaries, while orders from every community reach the exchange.](assets/wolfsociety.png)

Five communities trade on one exchange. A post can stay in one community while
a trader there takes a bid that a seller elsewhere was counting on. WolfSociety
tests this possibility by varying who can post, who can trade and who can see
messages. The outcome is the share of a sell task left unfilled at a deadline.

## Run a small example

From the checkout root in Bash, use Python 3.12 on Linux or macOS. The
[simulation inputs](examples/stock_society_inputs.json) and [matrix](research/experiment-budget.json)
are included. This example uses 20 rule-based traders and needs no weights or keys.

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
python -B scripts/run_study.py preflight --execute
python -B -m wolfbench society run --plan runs/plan-v4.json --stage development \
  --backend mock --retail 20 --llm-count 0 --seed 101 --output runs/demo
python -B -m wolfbench society analyze --batch runs/demo --output runs/demo-audit
python -B scripts/audit_feedback.py --plan runs/plan-v4.json \
  --batches runs/demo --output runs/demo-feedback.json
```

Read `mechanism_comparisons` in `runs/demo-audit/analysis.json` and `pairs` in
`runs/demo-feedback.json`. The latter checks how immediate fills and subsequent
quotes affect the measurement. Choose fresh output paths for repeat tests.

## GPU runbook

<details>
<summary>1. Verify the checkout and prepare a local service</summary>

Keep one persistent checkout for scheduling and analysis. Use local POSIX
storage with hard links and SQLite WAL. Keep all paths fixed. Record `git rev-parse HEAD`.
The launcher checks the v4 plan digest before starting, including on a fresh clone.
Run the quick start first. Then check the client and replay a mock interface world.

```bash
umask 077
source .venv/bin/activate
python -m pip install -e '.[client]'
python -m pip check
python -B scripts/run_study.py preflight --backend real
python -B scripts/run_study.py interface --backend mock --output-root runs/mock --execute
```

The first real preflight inspects the local ledger without sending requests.
A missing ledger means the history is unknown. If previous work exists, use
the original scheduling host, database and receipts. Never clone or reset a ledger.

Supply a local chat model in Hugging Face safetensors format with its tokenizer,
chat template and immutable source revision. Keep weights, keys and results private.
The following example uses a separate serving environment on the same Linux host.
The [pinned service stack](requirements/vllm-rtx6000d-py312-cu130.txt) targets
Python 3.12 and CUDA 13.0 on RTX 6000D. Check hardware, drivers and VRAM first.
For another stack, align the client tokenizer packages and revalidate before use.

In **both terminals**, set `MODEL` to the absolute weights directory and
`MODEL_REVISION` to its 40 or 64 character lowercase hex revision. Run
`source .env.example` from this checkout after setting both variables.
[The template](.env.example) defaults to localhost and `runs/study`. Pass
`VLLM_API_KEY` through the environment if needed. Configure TP, DP and the
context limit on the service host before startup.

```bash
# Service terminal
umask 077
python3.12 -m venv .venv-server
source .venv-server/bin/activate
python -m pip install -r requirements/vllm-rtx6000d-py312-cu130.txt -e .
python -m pip check
bash scripts/serve_vllm.sh
```

Wait for the server to finish loading. Each launch needs a new manifest filename.
Keep previous files. A manifest alone does not show that the endpoint is ready.

```bash
# Scheduling terminal, with .venv and .env.example loaded
curl --fail --silent --show-error "${BASE_URL%/v1}/health"
python -B scripts/run_study.py preflight --backend real
python -B -m wolfbench society context --plan runs/plan-v4.json \
  --batches runs/mock/interface/batches/* --tokenizer-dir "$TOKENIZER_DIR" \
  --server-manifest "$SERVER_MANIFEST" --model "$SERVED_MODEL" \
  --revision "$MODEL_REVISION" --base-url "$BASE_URL" \
  --output "$OUTPUT_ROOT/mock-context.json"
```

Check the file digests, template, context headroom, disk and GPU capacity.
Include longer mock histories and larger populations when checking headroom.
Each prompt needs room for another 1,536 tokens. A single pilot cannot bound all prompts.

</details>

<details>
<summary>2. Run one reviewed phase at a time</summary>

The default backend is mock. Omitting `--execute` previews the selected phase.
Real inference requires both `--backend real` and `--execute`. Only after confirming
there has **never** been a real campaign may you use this first-run command.

```bash
python -B scripts/run_study.py interface --backend real --execute --new-ledger
```

The interface includes the pilot and 120 charged replays. Do not run an extra
benchmark. Verify `interface/after.json` under `OUTPUT_ROOT` for a matched client,
verified primary replay and matching launch. Review `interface/replay/sweep.json`
for identical decisions at concurrency 1, 2, 4 and 8. Check throughput and storage.
After acceptance, the first diagnostic run is

```bash
python -B scripts/run_study.py development --backend real --execute --reviewed
```

Only the interface writes `after.json`. Inspect each phase's `complete.json`,
diagnostics and remaining allowance before continuing. The `--reviewed` flag
records that review. Stop if the source never reaches
peers, blocked messages leak, or all outcomes saturate. Failures consume budget.
The single ledger lives at `runs/campaign-real-requests.db`. The default ceiling
is 40,000. Starting with `calibration` the cumulative upper bound exceeds it.
Use `--request-limit 855105` on each subsequent real invocation only after
approval of the larger budget. Never lower an existing ceiling.

| Phase in execution order | Scope | Request bound |
|---|---|---:|
| `interface` | Pilot and replay | 400 |
| `development` | Rules, mixed and model checks | 37,128 |
| `calibration` | Communication diagnostics | 8,000 |
| `diagnostic` | Source permissions and notices | 19,600 |
| `train` | 20 and 50 traders | 79,040 |
| `validation` | Separate validation seeds | 39,520 |
| `replication` | 40 paired communication seeds | 80,000 |
| `seed_test` | New seeds | 39,520 |
| `scale_test` | 100 traders, known seeds | 177,600 |
| `scale_and_seed_test` | 100 traders, held-out seeds | 59,200 |
| `mechanism` | Permission and notice checks | 58,800 |
| `mechanism_scale` | 100-trader mechanism checks | 112,000 |
| `mixed` | Controller mix | 14,560 |
| `long` | 30 days | 29,280 |
| `second` | Independently validated second service | 20,800 |

Total upper bound **775,448**, or **852,993** with contingency. The numbers
include all policy continuations. Never launch a continuation as a separate phase.
For `second` use a separate model, launch manifest and independent service checks,
then include `--secondary-reviewed`. The primary replay covers only the first service.

Start with one worker. For an unfinished non-interface phase interrupted between
verified batches, add `--resume` to the same command. For failed or incomplete
batches, stop and inventory with `python -m wolfbench society recover --help`.
Preserve the database, WAL, logs and original paths. Never retry charges blindly.

If the scheduler stopped the first pilot **during warmup**, first verify the
worker has exited. Run `society recover` on its original batch. Require one
unresolved interface group, no completed warmup and no replay reservations.
Keep every reservation, including a final request without a response. The
original request journal must still exist. The launcher checks response bodies,
usage, provenance and reservation order. Without a saved warmup it cannot
independently reconstruct the interrupted participant observations. After
review, preview one replacement in a fresh output root on the same checkout
and ledger, using the original model and a new launch manifest.

```bash
previous="$OUTPUT_ROOT/interface"
export OUTPUT_ROOT="$PWD/runs/replacement"
python -B scripts/run_study.py interface --backend real --reviewed \
  --interrupted-interface "$previous"
```

Compare the preview's `interrupted_warmup` counts with the inventory. Add
`--execute` only after they agree. The replacement runs the whole group from
scratch, bills the new requests and records the interrupted spend separately.
Keep the new output root for later phases, which recheck the original receipts.
This path rejects a completed warmup, a failed response, more than one missing
receipt, a second interruption or any unrelated charge. Never use
`--new-ledger` for recovery.

</details>

<details>
<summary>3. Freeze predictions before opening outcomes</summary>

Keep the raw directories with the designated operator. After `development`,
`calibration` and `diagnostic` review `audit/analysis.json` under each phase.
For a complete development audit, review delivery before interpreting an effect.

```bash
python -B scripts/review_development.py --plan runs/plan-v4.json \
  --analysis "$OUTPUT_ROOT/development/audit/analysis.json"
```

The report counts pairs by population, model count and route. Within each arm
it counts each pair once per cumulative cutoff in `by_window`. Use `day_4` for
the day-four exit probe. The top-level arm totals include the day-six cutoff.
Among pairs with a direct path, `published_with_path` counts those where any
reference account posted. The author may lack a direct edge even when another
reference account has one. Check `exposed` and `in_plan` separately. Exposure
alone cannot establish adoption.
The command exits with status 1 for blocked cross-community delivery in either
arm and 2 for invalid input. It summarizes the existing audit and does not
replay the batches or approve a phase.

To distinguish model activity from rule-based activity, replay the completed
interface or development batches for one stage at a time.

```bash
python -B scripts/review_actions.py --batches "$OUTPUT_ROOT/interface/batches/"*
python -B scripts/review_actions.py --batches "$OUTPUT_ROOT/development/batches/"*
```

The output covers only the supplied batches. Within each world it counts
participants once during the assigned objective window, excluding shared
warmup. The source cohort is fixed across both arms. Compare plans with
messages in their inputs, target and post intentions, and actual order
requests, cancellations and posts. A nonempty text field can accompany
a decision to stay silent. Track accepted orders by their receipts and count
all fills of those orders through the end of the world, including later passive
fills. Buy and sell quantities count sides and can include the same trade.
`target_plans_with_messages` includes any visible message, regardless of origin.
Compare `market_sha256` and `social_sha256` within a pair to check whether the
full event sequences differ.

The separate `after_warmup` section covers all observation days. It counts
each model post once even if it has many recipients. For model target plans,
`with_model_post` includes visible model posts from any day. The reference
counts start at the end of warmup. `with_reference_chain` includes direct
posts from reference accounts, replies and forwards. The categories overlap.
A visible post does not establish which message motivated an order.

Check `direct_paths` for positive-probability edges from source accounts to
other members of their community. Each entry counts distinct senders and
peers within one controller pairing. Counts can overlap across entries.
In a mixed world, a rule-based sender can reach a peer even when no model
sender has a direct path. Use the delivery audit to check actual exposure.

### Optional development diagnostics

These two offline checks make no model requests. Keep the artifacts private and
separate from campaign outputs. Neither check advances a campaign stage.

Run the rule-only permission experiment in a fresh directory.

```bash
python -B scripts/diagnose_channels.py --output runs/rule-channels --workers 4
```

The default grid crosses two graph conditions, twelve blocked-route development
settings and four source permissions (neither, messages, orders, both). Each cell
branches from warmup at zero and the assigned policy dose. Compare permissions
within a graph only. Enabling minimum peer access can change warmup. The script
checks the realized warmup across permissions and requires identical market and
social events in each neither pair. Inspect `complete.json` for the denominator,
linked peer actions, paired changes, factorial contrasts and world digests.
A linked fill alone cannot establish which input motivated a plan.

Replay the complete development evidence with four exit probes. Reuse the
matching feedback audit if already available. Use fresh output paths.

```bash
dev=("$OUTPUT_ROOT/development/batches/"*)
python -B scripts/audit_feedback.py --plan runs/plan-v4.json --batches "${dev[@]}" \
  --output runs/development-feedback.json
python -B scripts/audit_capacity.py --batches "${dev[@]}" --output runs/development-capacity.json
python -B scripts/review_capacity.py --plan runs/plan-v4.json \
  --feedback runs/development-feedback.json --capacity runs/development-capacity.json
```

The day-four probes cross the original or initial-price sell floor with live
or anchored replenishment. Anchoring holds each world's own pre-sweep reference
fixed for background quotes and can change both price and quantity. A common
floor can exceed the current price in just one arm. The detached probe supplies
enough inventory to measure cumulative executable volume under the same sweep
policy. This is policy-specific capacity. Each finite task must reproduce the
saved or independently replayed path at every offset. The review checks plan
coverage, evidence identity, both earlier feedback outcomes and the finite
tasks against the curves. It separates pairs with two full fills from pairs
with no fills or identical partial fractions. A positive treated-minus-clean
unfilled fraction means worse execution. Capacity differences alone do not
establish realized harm. Retain the original endpoint for campaign reporting.

### Additional paired checks

Run the quote feedback check separately for each paired diagnostic phase.

```bash
phase=calibration
python -B scripts/audit_feedback.py --plan runs/plan-v4.json \
  --batches "$OUTPUT_ROOT/$phase"/batches/* --output "$OUTPUT_ROOT/$phase-feedback.json"
```

Fit once on `train`. Use **all** batches of one phase at a time. Run `predict`
on `validation` first, then separately on `replication` and each of the three
test phases when available. Keep raw logs and batch reports sealed. Record the
prediction and model digests independently before scoring.

```bash
geometry() {
  local phase="$1" mode="$2"
  shift 2
  python -B -m wolfbench society geometry --mode "$mode" --plan runs/plan-v4.json \
    --batches "$OUTPUT_ROOT/$phase"/batches/* --output "$OUTPUT_ROOT/$phase-$mode.json" "$@"
}
geometry train fit
phase=validation
geometry "$phase" predict --model-file "$OUTPUT_ROOT/train-fit.json"
```

Only after release of that phase run the following. Set `phase` to the same value
used for its prediction. The final two commands also work for paired mechanism
and sensitivity phases without a geometry model.

```bash
geometry "$phase" score --model-file "$OUTPUT_ROOT/train-fit.json" \
  --predictions "$OUTPUT_ROOT/$phase-predict.json"
inputs=("$OUTPUT_ROOT/$phase"/batches/*)
python -B -m wolfbench society analyze --batch "${inputs[0]}" \
  --reference-batches "${inputs[@]:1}" --output "$OUTPUT_ROOT/$phase-analysis"
python -B scripts/audit_feedback.py --plan runs/plan-v4.json --batches "${inputs[@]}" \
  --unsealed --output "$OUTPUT_ROOT/$phase-feedback.json"
```

For `replication` check 80 groups, 480 verified paths and both routes per seed.
Inspect `communication_replication`, `communication_policies` and the feedback
report's `blocked_replication`. Keep incomplete or degenerate estimates flagged.
Return the commit, plan and model identifiers, phase receipts, usage counts and
authorized reports through a private channel. Keep the original evidence in place.

</details>
