"""
Evaluation runner. Writes a machine-readable JSON report.

    # deterministic suites (rule engine, scripted model, no network) -- what CI runs
    python -m src.evaluation.runner --suites understanding,resolution,adversarial,regressions

    # compare with the stored baseline; exit 1 on a critical failure or regression
    python -m src.evaluation.runner --compare-baseline evaluation/baselines/rules.json

    # record a new baseline after an intended change
    python -m src.evaluation.runner --write-baseline evaluation/baselines/rules.json

    # model-dependent run (local Ollama; never part of ordinary CI)
    python -m src.evaluation.runner --provider ollama --model llama3.2:3b --suites understanding

    # database-backed business suite (isolated *_test database, via pytest fixtures)
    python -m src.evaluation.runner --suites business

Reports go to evaluation/reports/<label>.json. Numbers in a report are
measured on these datasets only; they are not a general accuracy claim.
"""

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from src.core.config import settings
from src.evaluation.baseline import compare, extract_metrics
from src.evaluation.datasets import MESSAGE_DATASETS, REPORTS_DIR, load_messages
from src.evaluation.evaluators import adversarial, resolution, understanding
from src.services.ai.analyzer import MessageAnalyzer
from src.services.ai.base import CircuitBreaker, StructuredLLM
from src.services.ai.prompts import PROMPT_VERSION, prompt_fingerprint

ALL_SUITES = ("understanding", "resolution", "adversarial", "regressions", "business")
DEFAULT_SUITES = ("understanding", "resolution", "adversarial", "regressions")


def build_analyzer(provider: str, model: str | None, base_url: str | None, mode: str, timeout: float) -> MessageAnalyzer:
    if provider == "none":
        return MessageAnalyzer(None)
    if provider == "ollama":
        from src.services.ai.providers.ollama_provider import OllamaProvider
        client = OllamaProvider(model=model or settings.AI_LLM_MODEL or "", base_url=base_url or settings.AI_LLM_BASE_URL)
    elif provider == "openai":
        from src.services.ai.providers.openai_provider import OpenAICompatibleProvider
        key = settings.AI_LLM_API_KEY.get_secret_value() if settings.AI_LLM_API_KEY else None
        client = OpenAICompatibleProvider(model=model or settings.AI_LLM_MODEL or "", api_key=key,
                                          base_url=base_url or settings.AI_LLM_BASE_URL)
    else:
        raise SystemExit(f"unknown provider {provider}")
    return MessageAnalyzer(StructuredLLM(
        client, mode=mode, timeout=timeout, max_retries=settings.AI_LLM_MAX_RETRIES,
        repair_attempts=settings.AI_LLM_REPAIR_ATTEMPTS,
        # A long evaluation should measure every message, not skip them once the breaker opens.
        breaker=CircuitBreaker(threshold=10 ** 6),
    ))


def run_regressions(analyzer: MessageAnalyzer) -> dict:
    """Every stored regression case must still be handled correctly."""
    ds = load_messages("regressions")
    report = understanding.evaluate(analyzer, ds, name="regressions")
    failed = [{"id": f["id"], "problems": f["problems"],
               "bug": next(c.bug for c in ds.cases if c.id == f["id"])} for f in report["failures"]]
    return {"cases": len(ds.cases), "passed": len(ds.cases) - len(failed),
            "pass_rate": round((len(ds.cases) - len(failed)) / len(ds.cases), 4) if ds.cases else None,
            "failures": failed}


def run_business(report_path: Path) -> dict:
    """Runs the pytest-hosted business suite (it needs the isolated test database fixtures)."""
    env = {**os.environ, "AI_EVAL_BUSINESS_REPORT": str(report_path)}
    test = Path(__file__).resolve().parents[2] / "tests" / "evaluation" / "test_business_eval.py"
    proc = subprocess.run([sys.executable, "-m", "pytest", str(test), "-q", "-p", "no:warnings", "-m", "ai_eval"],
                          env=env, capture_output=True, text=True)
    if not report_path.exists():
        raise SystemExit(f"business suite produced no report:\n{proc.stdout[-2000:]}\n{proc.stderr[-2000:]}")
    return json.loads(report_path.read_text(encoding="utf-8"))


def git_commit() -> str | None:
    try:
        return subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True,
                              timeout=5).stdout.strip() or None
    except Exception:
        return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m src.evaluation.runner")
    parser.add_argument("--suites", default=",".join(DEFAULT_SUITES),
                        help=f"comma-separated: {', '.join(ALL_SUITES)}")
    parser.add_argument("--datasets", default=",".join(MESSAGE_DATASETS))
    parser.add_argument("--provider", choices=["none", "ollama", "openai"], default="none")
    parser.add_argument("--model")
    parser.add_argument("--base-url")
    parser.add_argument("--mode", default="auto", choices=["auto", "json_schema", "json_object", "prompt"])
    parser.add_argument("--timeout", type=float, default=60.0)
    parser.add_argument("--label", help="report file name (default: <provider>-<UTC timestamp>)")
    parser.add_argument("--report-dir", type=Path, default=REPORTS_DIR)
    parser.add_argument("--compare-baseline", type=Path)
    parser.add_argument("--write-baseline", type=Path)
    parser.add_argument("--tolerance", type=float, default=0.02)
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args(argv)

    suites = [s.strip() for s in args.suites.split(",") if s.strip()]
    unknown = set(suites) - set(ALL_SUITES)
    if unknown:
        parser.error(f"unknown suites {sorted(unknown)}")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    label = args.label or f"{args.provider}{'-' + args.model.replace(':', '-') if args.model else ''}-{stamp}"
    args.report_dir.mkdir(parents=True, exist_ok=True)
    analyzer = build_analyzer(args.provider, args.model, args.base_url, args.mode, args.timeout)

    started = time.monotonic()
    out: dict = {"meta": {
        "label": label, "created_at": stamp, "git_commit": git_commit(), "provider": args.provider,
        "model": args.model or (analyzer.llm.model if analyzer.llm else None),
        "prompt_version": PROMPT_VERSION, "prompt_fingerprint": prompt_fingerprint(),
        "thresholds": {
            "intent_high": settings.AI_INTENT_HIGH_CONFIDENCE, "intent_low": settings.AI_INTENT_LOW_CONFIDENCE,
            "product_match": settings.AI_PRODUCT_MATCH_THRESHOLD,
            "product_candidate": settings.AI_PRODUCT_CANDIDATE_THRESHOLD,
            "product_clear_lead": settings.AI_PRODUCT_CLEAR_LEAD,
        },
    }, "suites": {}}

    names = [d.strip() for d in args.datasets.split(",") if d.strip()]
    if "understanding" in suites:
        out["suites"]["understanding"] = {
            name: understanding.evaluate(analyzer, load_messages(name), name=name, verbose=args.verbose)
            for name in names
        }
    if "resolution" in suites:
        out["suites"]["resolution"] = resolution.evaluate_gold([load_messages(n) for n in MESSAGE_DATASETS])
    if "adversarial" in suites:
        out["suites"]["adversarial"] = adversarial.run_all()
    if "regressions" in suites:
        # Regressions are deterministic: always on the rule engine.
        out["suites"]["regressions"] = run_regressions(MessageAnalyzer(None))
    if "business" in suites:
        out["suites"]["business"] = run_business(args.report_dir / f"{label}.business.json")
    out["meta"]["seconds"] = round(time.monotonic() - started, 1)
    out["metrics"] = extract_metrics(out)

    exit_code = 0
    if args.compare_baseline:
        baseline = json.loads(args.compare_baseline.read_text(encoding="utf-8"))
        result = compare(out["metrics"], baseline["metrics"], tolerance=args.tolerance)
        out["baseline_comparison"] = {"baseline": str(args.compare_baseline), **result}
        exit_code = 0 if result["ok"] else 1
    if args.write_baseline:
        args.write_baseline.parent.mkdir(parents=True, exist_ok=True)
        args.write_baseline.write_text(json.dumps({"meta": out["meta"], "metrics": out["metrics"]}, indent=2,
                                                  ensure_ascii=False) + "\n", encoding="utf-8")

    path = args.report_dir / f"{label}.json"
    path.write_text(json.dumps(out, indent=2, ensure_ascii=False, default=str) + "\n", encoding="utf-8")
    print(json.dumps(out["metrics"], indent=2))
    if "baseline_comparison" in out:
        cmp_ = out["baseline_comparison"]
        print(f"\nbaseline: {len(cmp_['critical_failures'])} critical failure(s), "
              f"{len(cmp_['regressions'])} regression(s), {len(cmp_['improvements'])} improvement(s)")
        for item in cmp_["critical_failures"] + cmp_["regressions"]:
            print("  FAIL", item)
    print(f"\nreport: {path}")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
