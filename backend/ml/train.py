"""
One-shot training entrypoint for the v2 recommender.

Usage:
    python -m ml.train                          # standard config
    python -m ml.train --quick                  # smaller model for smoke tests

Runs (in order):
    ml.data.build_dataset (if backend/ml_artifacts/dataset.pkl missing)
    RecommenderV2.fit()

Artefacts are written under backend/ml_artifacts/.
"""
from __future__ import annotations

import argparse
import json
import logging
import os

from .data import DATASET_PKL, build_dataset
from .pipeline import RecommenderV2


def main() -> None:
    parser = argparse.ArgumentParser(description="Train Recommender v2")
    parser.add_argument("--quick", action="store_true",
                        help="Small config for smoke tests")
    parser.add_argument("--rebuild-dataset", action="store_true",
                        help="Rebuild dataset.pkl even if it exists")
    parser.add_argument("--content-dim", type=int, default=64)
    parser.add_argument("--als-factors", type=int, default=64)
    parser.add_argument("--als-iterations", type=int, default=20)
    parser.add_argument("--als-alpha", type=float, default=40.0)
    parser.add_argument("--ranker-neg", type=int, default=8)
    parser.add_argument("--ranker-estimators", type=int, default=300)
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    if args.quick:
        args.content_dim = 32
        args.als_factors = 32
        args.als_iterations = 10
        args.ranker_neg = 4
        args.ranker_estimators = 100

    if args.rebuild_dataset or not os.path.exists(DATASET_PKL):
        build_dataset()

    pipeline = RecommenderV2().fit(
        content_dim=args.content_dim,
        als_factors=args.als_factors,
        als_iterations=args.als_iterations,
        als_alpha=args.als_alpha,
        ranker_negatives=args.ranker_neg,
        ranker_estimators=args.ranker_estimators,
    )
    print(json.dumps(pipeline.meta, indent=2, default=str))


if __name__ == "__main__":
    main()
