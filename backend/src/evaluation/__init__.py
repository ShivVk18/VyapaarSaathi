"""
Reusable AI evaluation framework.

    src/evaluation/datasets.py      dataset schemas and loaders (evaluation/datasets/*.json)
    src/evaluation/metrics/         classification, rates, calibration/threshold sweeps, reliability
    src/evaluation/evaluators/      understanding, resolution, adversarial (structured output,
                                    safety, fault injection), business (database-backed)
    src/evaluation/baseline.py      compare a report with a stored baseline
    src/evaluation/runner.py        CLI; writes machine-readable reports to evaluation/reports/

Datasets and reports live outside the package (evaluation/), so they can
be reviewed and versioned as data. Model-dependent runs (Ollama/OpenAI)
are separate from the deterministic suites that CI runs.
"""
