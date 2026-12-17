# AI evaluation

Code: `src/evaluation/` (runner, datasets loader, metrics, evaluators, baseline).
Data: `evaluation/datasets/`. Reports: `evaluation/reports/`. Baseline: `evaluation/baselines/rules.json`.

Every number in a report was measured on these datasets with the code at the
commit recorded in the report's `meta`. The numbers describe these datasets,
not accuracy on real traffic.

## Datasets

| File | Cases | Status |
|---|---|---|
| `messages_dev.json` | 70 | Used during development. Scores here are optimistic. |
| `messages_holdout.json` | 30 | Frozen in Task 4. The first run was unseen; later fixes were informed by its failures, so it is **no longer held out**. |
| `messages_extended.json` | 53 | Written and frozen before the first run on 2026-12-17. The first run (`reports/first-run-rules-2026-12-17.json`) is the honest unseen result; later runs are not. |
| `regressions.json` | 30 | One case per fixed AI bug, with `bug`, `fixed_on` and `source_case`. Must always pass. |
| `business_scenarios.json` | 30 | Database-backed scenarios (stock, credit, injection, cross-tenant) plus 18 cross-tenant probes. |

A fresh held-out set is needed before the next accuracy claim. Write it before
looking at any results, commit it, and record the first run separately.

## Running

```bash
# Deterministic suites (rule engine and scripted models, no network). CI runs these.
PYTHONPATH=. python -m src.evaluation.runner --compare-baseline evaluation/baselines/rules.json

# Include the database-backed business suite (needs TEST_DATABASE_URL pointing at a *_test database)
PYTHONPATH=. python -m src.evaluation.runner \
  --suites understanding,resolution,adversarial,regressions,business \
  --compare-baseline evaluation/baselines/rules.json

# Model-dependent evaluation (local Ollama; never part of ordinary CI)
PYTHONPATH=. python -m src.evaluation.runner --provider ollama --model llama3.2:3b \
  --base-url http://localhost:11434 --suites understanding
AI_EVAL_PROVIDER=ollama AI_EVAL_MODEL=llama3.2:3b pytest tests/evaluation/test_model_eval.py -m model_eval
```

The runner exits with code 1 in either of these cases:

- A **critical** metric (listed in `src/evaluation/baseline.py:CRITICAL`) fails. These are regressions, strict output rejection, grounding, degraded-mode handling, obedient-model flags, invalid-order prevention, unauthorized actions, side effects, leaks and cross-tenant failures. No tolerance applies.
- A quality metric drops more than `--tolerance` (default 0.02) below the baseline.

## Regression workflow

1. A message is handled wrongly, whether in a report, in production or in review.
2. Add it to `regressions.json` with the correct expectation, a one-line `bug`, `fixed_on` (the date) and `source_case` if it came from another dataset. Confirm that it fails.
3. Fix the code. Do not edit the expectation to match the output unless the expectation itself was wrong; if it was, say so in the commit.
4. Run the full test suite and the runner with `--compare-baseline`.
5. If the change was an intended improvement, re-record the baseline with `--write-baseline evaluation/baselines/rules.json` and commit the baseline together with the change.

## Confidence thresholds and why

Confidence is not calibrated. The rule engine gives fixed tiers (0.85, 0.75, 0.65, 0.55, 0.5, 0.2), and the
LLM's self-reported confidence is capped by deterministic checks. The thresholds below come from the data.

**Intent** (`AI_INTENT_HIGH_CONFIDENCE=0.7`, `AI_INTENT_LOW_CONFIDENCE=0.45`). On the unseen extended
set at its first run, accuracy by tier was:

| Tier | Correct |
|---|---|
| 0.85 | 25/25 |
| 0.75 | 6/7 |
| 0.65 | 1/1 |
| 0.55 | 2/3 |
| 0.2 | 2/4 |

HIGH (at least 0.7) therefore covers the two tiers that were right about 97% of the time (31/32). MEDIUM covers 0.55–0.65; there the engine only acts on concrete content and otherwise asks what to send. LOW goes to clarification and counts toward escalation. The samples per tier are small, so recheck these thresholds when more data arrives.

**Product** (`AI_PRODUCT_MATCH_THRESHOLD=0.75`, candidates from 0.55, clear lead 0.08). A match-threshold sweep from 0.6 to 0.9 over the 92 gold mentions found:

- 0 false matches at every threshold.
- The same top-1 and auto-resolution rates from 0.6 to 0.8.
- Collapse at 0.9: auto-resolution falls from 0.82 to 0.45.

The threshold sits in the middle of the flat range, which leaves margin on both sides.

## Cost

`total_cost` is null unless `AI_LLM_COST_PER_1K_INPUT_TOKENS` and `AI_LLM_COST_PER_1K_OUTPUT_TOKENS` are set. Token counts are recorded whenever the provider reports them; Ollama and OpenAI-compatible providers do.
