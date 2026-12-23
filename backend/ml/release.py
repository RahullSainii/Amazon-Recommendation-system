"""Validate a training snapshot, compare against production and stage a versioned bundle."""
import argparse
import json
import math
import os
from pathlib import Path
import shutil

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
SERVING = ROOT / "serving"


def validate_data(data):
    frame = pd.read_csv(data / "reviews_5core.csv",
                        usecols=["user_id", "parent_asin", "rating", "timestamp"])
    if (frame.empty or frame.isna().any().any() or not frame.rating.between(1, 5).all()
            or not frame.timestamp.between(1e11, 1e13).all()):
        raise ValueError("Invalid review schema, timestamps or ratings")
    ids = set()
    with (data / "meta.jsonl").open(encoding="utf8") as stream:
        for line in stream:
            ids.add(json.loads(line)["parent_asin"])
    if not set(frame.parent_asin).issubset(ids):
        raise ValueError("Missing metadata")
    return {"interactions": len(frame), "items": frame.parent_asin.nunique(),
            "ratings": frame.rating.value_counts(normalize=True).reindex(range(1, 6), fill_value=0).tolist()}


def metrics(report):
    model = report["models"]["hybrid_als"]
    return {"ndcg": model["ndcg@10"]["mean"], "recall": model["recall@10"]["mean"],
            "coverage": model["coverage@10"], "baseline": report["models"]["popularity"]["ndcg@10"]["mean"]}


def gate(report, previous, snapshot, reference):
    current, old = metrics(report), metrics(previous)
    drift = sum(abs(a-b) for a, b in zip(snapshot["ratings"], reference["ratings"])) / 2
    if (not all(math.isfinite(x) and 0 <= x <= 1 for x in current.values())
            or report["n_test_users"] < 6000 or report["k"] != 10
            or report["pipeline_meta"]["dataset_stats"]["split_mode"] != "leave_last_out"
            or current["ndcg"] <= current["baseline"]
            or any(current[k] < old[k] * .95 for k in ("ndcg", "recall", "coverage"))
            or snapshot["items"] != reference["items"] or drift > .1):
        raise ValueError(f"Release rejected, candidate metrics {current}, rating drift {drift:.4f}")
    return dict(current, rating_drift=drift)


def stage():
    from .export_serving import export
    from .service import load_serving
    report = json.loads((ROOT / "ml_artifacts/eval_report.json").read_text())
    previous = json.loads((SERVING / "evaluation.json").read_text())
    reference = json.loads((SERVING / "reference.json").read_text())
    snapshot = validate_data(ROOT / "data")
    scores = gate(report, previous, snapshot, reference)
    # Run only in a disposable checkout. The deployed revision stays immutable.
    export()
    model = load_serving()
    key = model.items_df.iloc[0]["item_key"]
    results = model.recommend_for_seeds([key], k=8)
    if len(results) != 8 or any(r["item_key"] == key for r in results):
        raise ValueError("Serving smoke test failed")
    (SERVING / "reference.json").write_text(json.dumps(snapshot, indent=2) + "\n")
    print(json.dumps(scores))
    if os.getenv("MLFLOW_TRACKING_URI"):
        import mlflow
        mlflow.set_experiment("playshelf")
        with mlflow.start_run():
            mlflow.log_metrics(scores)
            mlflow.log_params({k: v for k, v in report["pipeline_meta"].items() if not isinstance(v, dict)})
            mlflow.log_artifact(str(SERVING / "evaluation.json"))
    if os.getenv("MODEL_BUCKET"):
        import boto3
        key = f"playshelf/{os.environ['GITHUB_SHA']}/{os.environ['GITHUB_RUN_ID']}-{os.environ['GITHUB_RUN_ATTEMPT']}.zip"
        bundle = shutil.make_archive(str(ROOT / "ml_artifacts/candidate"), "zip", SERVING)
        boto3.client("s3").upload_file(bundle, os.environ["MODEL_BUCKET"], key)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["validate", "stage"])
    if parser.parse_args().action == "validate":
        print(json.dumps(validate_data(ROOT / "data")))
    else:
        stage()
