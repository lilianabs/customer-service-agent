"""Regression check for the product questions node, against the saved baseline.

Scores the frozen golden set and compares each metric's mean with the baseline. Exits
with 1 if any metric drops by more than max_drop.

    uv run --group notebook python evals/rag/run_product_eval.py                 # check
    uv run --group notebook python evals/rag/run_product_eval.py --save-baseline # new baseline

Run --save-baseline on the current system to record the baseline; run the plain check
after each change to the RAG system or the product node.
"""

import argparse
import json
import sys
import time
from datetime import datetime

import pandas as pd
from ragas_common import (
    load_config,
    mean_scores,
    resolve,
    run_product_node,
    score_answers,
)
from regression import compare_to_baseline

EXIT_OK, EXIT_REGRESSION, EXIT_NO_BASELINE = 0, 1, 2


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--save-baseline", action="store_true", help="record this run as the baseline")
    parser.add_argument("--max-drop", type=float, help="override max_drop from the config")
    args = parser.parse_args()

    config = load_config()
    max_drop = args.max_drop if args.max_drop is not None else config["max_drop"]
    golden_path = resolve(config["golden_set_path"])
    baseline_path = resolve(config["baseline_path"])
    results_dir = resolve(config["results_dir"])

    if not golden_path.exists():
        print(f"golden set not found: {golden_path}. Run evals/rag/build_golden_set.py first.")
        return EXIT_NO_BASELINE
    if not args.save_baseline and not baseline_path.exists():
        print(f"no baseline at {baseline_path}. Run with --save-baseline on a known-good system first.")
        return EXIT_NO_BASELINE

    golden = pd.read_csv(golden_path)
    started = time.time()
    print(f"scoring {len(golden)} golden questions", flush=True)
    answers = run_product_node(golden["user_input"].tolist())
    golden_with_answers = golden.merge(answers, on="user_input")
    scored = score_answers(golden_with_answers, config)
    current = mean_scores(scored)

    run_id = datetime.now().strftime("%Y%m%d_%H%M%S")
    results_dir.mkdir(parents=True, exist_ok=True)
    scored.to_csv(results_dir / f"product_questions_regression_{run_id}.csv", index=False)
    summary = {
        "run": run_id,
        "golden_set": config["golden_set_path"],
        "questions": len(scored),
        "metrics": current,
        "seconds": round(time.time() - started),
    }

    if args.save_baseline:
        baseline_path.write_text(json.dumps(summary, indent=2) + "\n")
        print(f"baseline saved to {baseline_path}")
        print(json.dumps(current, indent=2))
        return EXIT_OK

    baseline = json.loads(baseline_path.read_text())
    if baseline["questions"] != len(scored):
        print(f"warning: baseline has {baseline['questions']} questions, this run {len(scored)}")
    checks, failed = compare_to_baseline(current, baseline["metrics"], max_drop)

    print(f"\n{'metric':22} {'baseline':>9} {'current':>9} {'drop':>7}")
    for check in checks:
        flag = "  FAIL" if check in failed else ""
        print(f"{check.name:22} {check.baseline:9.3f} {check.current:9.3f} {check.drop:7.3f}{flag}")
    print(f"\nmax allowed drop: {max_drop}  (run {run_id}, {summary['seconds']}s)")

    results_dir.joinpath(f"product_questions_regression_{run_id}.json").write_text(
        json.dumps(summary, indent=2) + "\n"
    )
    if failed:
        print("REGRESSION: " + ", ".join(c.name for c in failed))
        return EXIT_REGRESSION
    print("no regression")
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
