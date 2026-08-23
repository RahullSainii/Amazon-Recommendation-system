"""
Offline evaluation with proper baselines and bootstrap confidence intervals.

Baselines
---------
1. Random         - uniform over the item catalog
2. Popularity     - top-K by train interaction count (industry-standard "hard-to-beat"
                    on skewed catalogs)
3. Item-Item CF   - cosine over item-cooccurrence vectors (train-only)
4. ALS-only       - FAISS ANN over ALS user_factor  (retrieval, no re-ranker)
5. Hybrid+Ranker  - Full RecommenderV2 pipeline (ALS retrieval + LightGBM ranker + MMR)

Methodology
-----------
- Temporal train/test split (built in ml.data with `test_fraction=0.2`).
- For each test user, ground truth = set of items in their test window.
- K = 10.
- Metrics computed per user, then averaged.  95% bootstrap CIs over users.
- Exposure Gini and catalog coverage computed over the union of recommended items.
- Fair comparison: every model excludes items the user already interacted with in train.

Output
------
- backend/ml_artifacts/eval_report.json
- backend/docs/EVALUATION.md   (human-readable)
"""
from __future__ import annotations

import json
import logging
import os
import time
from collections import Counter

import numpy as np
import pandas as pd
from scipy.sparse import csr_matrix
from tqdm import tqdm

from .data import ARTIFACT_DIR, load_dataset
from .pipeline import RecommenderV2
from .utils import (
    bootstrap_ci,
    catalog_coverage,
    gini_exposure,
    map_at_k,
    ndcg_at_k,
    precision_at_k,
    recall_at_k,
)

logger = logging.getLogger(__name__)

EVAL_JSON = os.path.join(ARTIFACT_DIR, "eval_report.json")


K_DEFAULT = 10


# ============================================================ baselines
class RandomBaseline:
    def __init__(self, n_items: int, seed: int = 42):
        self.n_items = n_items
        self.rng = np.random.default_rng(seed)

    def recommend(self, seen: set, k: int) -> np.ndarray:
        # sample-then-filter
        picks = self.rng.integers(0, self.n_items, size=k * 3, dtype=np.int32)
        picks = [p for p in picks if p not in seen][:k]
        return np.asarray(picks, dtype=np.int32)


class PopularityBaseline:
    def __init__(self, train: pd.DataFrame, n_items: int):
        counts = np.zeros(n_items, dtype=np.int64)
        c = train.groupby("item_id").size()
        counts[c.index.to_numpy()] = c.to_numpy()
        self.order = np.argsort(-counts).astype(np.int32)

    def recommend(self, seen: set, k: int) -> np.ndarray:
        out = []
        for it in self.order:
            if int(it) in seen:
                continue
            out.append(int(it))
            if len(out) >= k:
                break
        return np.asarray(out, dtype=np.int32)


class ItemItemCFBaseline:
    """Cosine over item co-occurrence vectors (train-only, no ratings)."""

    def __init__(self, train: pd.DataFrame, n_users: int, n_items: int):
        rows = train["user_id"].to_numpy(dtype=np.int32)
        cols = train["item_id"].to_numpy(dtype=np.int32)
        data = np.ones(len(rows), dtype=np.float32)
        ui = csr_matrix((data, (rows, cols)), shape=(n_users, n_items))
        # Normalise columns so col-col dot product == cosine
        col_norms = np.sqrt(np.asarray(ui.multiply(ui).sum(axis=0)).flatten())
        col_norms[col_norms == 0] = 1.0
        self._ui = ui
        self._col_norms = col_norms.astype(np.float32)
        self.n_items = n_items

    def user_scores(self, user_seen: np.ndarray) -> np.ndarray:
        # score(item j) = sum_{i in seen} sim(i, j)
        # sim(i, j) = (col_i . col_j) / (||col_i|| * ||col_j||)
        if len(user_seen) == 0:
            return np.zeros(self.n_items, dtype=np.float32)
        submat = self._ui[:, user_seen]  # (n_users, |seen|)
        seen_norms = self._col_norms[user_seen]
        seen_norms[seen_norms == 0] = 1.0
        # cosine numerator between seen items and all items:
        # dot = col_j^T @ (submat / seen_norms).sum(axis=1)
        weight = submat.multiply(1.0 / seen_norms)  # scale columns
        agg = np.asarray(weight.sum(axis=1)).flatten()  # (n_users,)
        # now, for each candidate item j, score = (col_j . agg) / col_norms[j]
        num = self._ui.T @ agg
        return (num / self._col_norms).astype(np.float32)

    def recommend(self, user_seen: np.ndarray, seen: set, k: int) -> np.ndarray:
        scores = self.user_scores(user_seen)
        scores[list(seen)] = -np.inf
        top = np.argpartition(-scores, kth=min(k, self.n_items - 1))[:k]
        top = top[np.argsort(-scores[top])]
        return top.astype(np.int32)


class ALSOnlyBaseline:
    """ALS retrieval, no LightGBM re-rank, no MMR."""

    def __init__(self, pipeline: RecommenderV2):
        self.pipeline = pipeline

    def recommend(self, user_id: int, seen: set, k: int) -> np.ndarray:
        u_vec = self.pipeline.als.user_vector(user_id)
        if u_vec is None:
            return self.pipeline._popularity_order[:k].astype(np.int32)
        scores, cand = self.pipeline.index_als.search(u_vec, k * 5 + len(seen))
        out = []
        for it in cand[0]:
            if int(it) in seen:
                continue
            out.append(int(it))
            if len(out) >= k:
                break
        return np.asarray(out, dtype=np.int32)


# ============================================================ eval loop
def _score_recs(
    recs: np.ndarray,
    relevant: set,
    k: int,
) -> tuple[float, float, float, float]:
    return (
        precision_at_k(recs.tolist(), relevant, k),
        recall_at_k(recs.tolist(), relevant, k),
        ndcg_at_k(recs.tolist(), relevant, k),
        map_at_k(recs.tolist(), relevant, k),
    )


def evaluate_all(k: int = K_DEFAULT, n_boot: int = 500) -> dict:
    t0 = time.time()
    logger.info("Loading dataset + pipeline artefacts...")
    ds = load_dataset()
    train = ds["train"]
    test = ds["test"]
    stats = ds["stats"]
    n_users = stats["n_users"]
    n_items = stats["n_items"]

    pipeline = RecommenderV2().load()

    # Build ground truth: user_id -> set(item_ids) in test
    truth: dict[int, set] = {
        int(uid): set(g["item_id"].to_numpy().tolist())
        for uid, g in test.groupby("user_id")
    }
    # user_id -> np.array(item_ids) seen in train
    train_seen = {
        int(uid): g["item_id"].to_numpy(dtype=np.int32)
        for uid, g in train.groupby("user_id")
    }

    # Optional cap on the number of evaluated users (for fast iteration). A few
    # thousand users already give tight bootstrap CIs on these metrics.
    _max_users = os.getenv("EVAL_MAX_USERS")
    if _max_users:
        try:
            cap = int(_max_users)
            all_uids = sorted(truth.keys())
            if len(all_uids) > cap:
                rng = np.random.default_rng(42)
                sampled = set(rng.choice(np.asarray(all_uids), size=cap, replace=False).tolist())
                truth = {u: v for u, v in truth.items() if u in sampled}
        except ValueError:
            pass

    logger.info("Eval: %d test users, K=%d, n_boot=%d", len(truth), k, n_boot)

    model_names = [
        "random", "popularity", "item_item_cf",
        "als_only", "hybrid_als", "hybrid_ranker",
    ]
    random_baseline = RandomBaseline(n_items=n_items)
    popularity_baseline = PopularityBaseline(train, n_items=n_items)
    item_item_cf = ItemItemCFBaseline(train, n_users=n_users, n_items=n_items)
    als_only = ALSOnlyBaseline(pipeline)

    per_user: dict[str, dict[str, list[float]]] = {
        name: {"precision": [], "recall": [], "ndcg": [], "map": []}
        for name in model_names
    }
    exposure: dict[str, Counter] = {name: Counter() for name in model_names}

    # Retrieval-recall@N tracks how many test items reach the ranker at all
    retrieval_recall_at_n: list[float] = []
    n_candidates = 500

    test_user_ids = list(truth.keys())
    for uid in tqdm(test_user_ids, desc="eval users"):
        seen_arr = train_seen.get(uid, np.empty(0, dtype=np.int32))
        seen_set = set(seen_arr.tolist())
        relevant = truth[uid]

        recs_per_model = {}
        recs_per_model["random"] = random_baseline.recommend(seen_set, k)
        recs_per_model["popularity"] = popularity_baseline.recommend(seen_set, k)
        recs_per_model["item_item_cf"] = item_item_cf.recommend(seen_arr, seen_set, k)
        recs_per_model["als_only"] = als_only.recommend(uid, seen_set, k)
        # Served model: retrieval (ALS ∪ content ∪ popularity) ranked by ALS score.
        recs_per_model["hybrid_als"] = np.asarray(
            pipeline.recommend_item_ids(uid, k=k, diversify=False, use_ranker=False),
            dtype=np.int32,
        )
        # Ablation: LightGBM LambdaRank re-ranker over the same candidates.
        recs_per_model["hybrid_ranker"] = np.asarray(
            pipeline.recommend_item_ids(uid, k=k, diversify=False, use_ranker=True),
            dtype=np.int32,
        )

        # candidate-set recall (how many relevant items reach the ranker)
        u_vec = pipeline.als.user_vector(uid)
        if u_vec is not None:
            _, cand_a = pipeline.index_als.search(u_vec, n_candidates)
            cand = set(cand_a[0].tolist())
            prof = pipeline.store.user_content_profile.get(uid)
            if prof is not None and np.any(prof):
                _, cand_c = pipeline.index_content.search(prof, 50)
                cand.update(cand_c[0].tolist())
            hits_in_cand = len(cand & relevant)
            retrieval_recall_at_n.append(hits_in_cand / max(len(relevant), 1))

        for name, recs in recs_per_model.items():
            p, r, n, m = _score_recs(recs, relevant, k)
            per_user[name]["precision"].append(p)
            per_user[name]["recall"].append(r)
            per_user[name]["ndcg"].append(n)
            per_user[name]["map"].append(m)
            exposure[name].update(recs.tolist())

    # -------- aggregate + bootstrap
    report = {
        "k": k,
        "n_test_users": len(test_user_ids),
        "n_train_interactions": int(len(train)),
        "n_test_interactions": int(len(test)),
        "n_items": int(n_items),
        "n_users": int(n_users),
        "split_date": stats.get("split_date"),
        "elapsed_sec": None,
        "pipeline_meta": pipeline.meta,
        "models": {},
    }

    report["retrieval_recall_at_n"] = {
        "n_candidates": n_candidates,
        "mean": round(float(np.mean(retrieval_recall_at_n)) if retrieval_recall_at_n else 0.0, 4),
    }

    for name in model_names:
        block = {}
        for metric in ("precision", "recall", "ndcg", "map"):
            mean, lo, hi = bootstrap_ci(per_user[name][metric], n_boot=n_boot)
            block[f"{metric}@{k}"] = {
                "mean": round(mean, 5),
                "ci95_low": round(lo, 5),
                "ci95_high": round(hi, 5),
            }
        exposed_items = list(exposure[name].keys())
        block[f"coverage@{k}"] = round(catalog_coverage(exposed_items, n_items), 4)
        block[f"gini_exposure@{k}"] = round(
            gini_exposure(exposure[name].values()), 4
        )
        report["models"][name] = block

    # relative lift on NDCG vs popularity (headline number) — served model
    ref = report["models"]["popularity"][f"ndcg@{k}"]["mean"] or 1e-9
    hy = report["models"]["hybrid_als"][f"ndcg@{k}"]["mean"]
    report["headline_lift_vs_popularity_ndcg"] = round(100 * (hy - ref) / ref, 2)

    als = report["models"]["als_only"][f"ndcg@{k}"]["mean"]
    report["als_lift_vs_popularity_ndcg"] = round(100 * (als - ref) / ref, 2)

    ref2 = report["models"]["item_item_cf"][f"ndcg@{k}"]["mean"] or 1e-9
    report["headline_lift_vs_itemitem_ndcg"] = round(100 * (hy - ref2) / ref2, 2)

    report["elapsed_sec"] = round(time.time() - t0, 2)

    with open(EVAL_JSON, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2, default=str)
    logger.info("Eval: report written to %s", EVAL_JSON)
    return report


# ============================================================ CLI
if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    report = evaluate_all()
    print(json.dumps(report["models"], indent=2))
    print("\nHeadline NDCG lift vs popularity: {}%".format(
        report["headline_lift_vs_popularity_ndcg"]))
    print("Headline NDCG lift vs item-item CF: {}%".format(
        report["headline_lift_vs_itemitem_ndcg"]))
