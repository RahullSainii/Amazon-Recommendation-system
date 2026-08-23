"""
Dataset construction for the v2 recommender (Amazon Reviews 2023, per-category).

Inputs (both in backend/data/):
    reviews_5core.csv   5-core interactions from the Amazon Reviews 2023 benchmark:
                        columns = user_id, parent_asin, rating, timestamp(ms)
    meta.jsonl          product metadata (one JSON object per line) with
                        parent_asin, title, price, store, categories,
                        main_category, description, features, images[...]

Output artefact (pickle):
    backend/ml_artifacts/dataset.pkl
        {
            "items":   DataFrame(item_id, item_key, title, brand, category,
                                 description, summary, price, image),
            "users":   DataFrame(user_id, user_key),
            "train":   DataFrame(user_id, item_id, weight, ts),
            "test":    DataFrame(user_id, item_id, ts),
            "split_ts": int (unix seconds of the train/test boundary),
            "stats":   {...},
        }

Design notes
------------
- We work in integer user_id / item_id space (0..N-1) so ALS + FAISS can index
  contiguous factor matrices. The original stable keys (Amazon user_id string,
  parent_asin) are kept as user_key / item_key.
- The benchmark file is already 5-core; we re-apply a light 5-core after any
  optional subsampling so every user/item keeps >= 5 interactions.
- Temporal split: sort all interactions globally by timestamp and take the last
  TEST_FRACTION as test (leak-free global time split). Test is restricted to
  users AND items seen in train ("warm" evaluation).
- Signal: explicit ratings (1..5) are used directly as the ALS confidence
  weight. Logged frontend events (view/cart/purchase) are merged if their
  (user, item) already exist in the ID space.
"""
from __future__ import annotations

import json
import logging
import os
import pickle
import time
from dataclasses import dataclass
from typing import Optional

import numpy as np
import pandas as pd

logger = logging.getLogger(__name__)

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(BACKEND_DIR, "data")
ARTIFACT_DIR = os.path.join(BACKEND_DIR, "ml_artifacts")
os.makedirs(ARTIFACT_DIR, exist_ok=True)

REVIEWS_CSV = os.path.join(DATA_DIR, "reviews_5core.csv")
META_JSONL = os.path.join(DATA_DIR, "meta.jsonl")
INTERACTIONS_JSON = os.path.join(DATA_DIR, "interactions.json")
DATASET_PKL = os.path.join(ARTIFACT_DIR, "dataset.pkl")

# 5-core thresholds (benchmark is already 5-core; this guards optional sampling)
MIN_USER_INTERACTIONS = 5
MIN_ITEM_INTERACTIONS = 5

# Frontend event-type -> implicit confidence weight
ACTION_WEIGHTS = {"view": 1.0, "click": 1.5, "add_to_cart": 3.0, "purchase": 5.0}

# Test window: last 20% of interactions by timestamp
TEST_FRACTION = 0.20


# ============================================================ helpers
def _parse_price(raw) -> float:
    if raw is None:
        return np.nan
    try:
        s = str(raw).strip()
        if not s or s.lower() in {"nan", "none", "null"}:
            return np.nan
        s = s.replace("$", "").replace(",", "").strip()
        if "-" in s:  # e.g. "$3.99 - $5.99"
            s = s.split("-")[0].strip()
        return float(s)
    except Exception:
        return np.nan


def _five_core_filter(
    interactions: pd.DataFrame,
    min_u: int = MIN_USER_INTERACTIONS,
    min_i: int = MIN_ITEM_INTERACTIONS,
    max_passes: int = 20,
) -> pd.DataFrame:
    """Iteratively prune users < min_u and items < min_i until stable."""
    df = interactions
    for pass_i in range(max_passes):
        n_before = len(df)
        item_counts = df.groupby("item_key").size()
        good_items = item_counts[item_counts >= min_i].index
        df = df[df["item_key"].isin(good_items)]
        user_counts = df.groupby("user_key").size()
        good_users = user_counts[user_counts >= min_u].index
        df = df[df["user_key"].isin(good_users)]
        logger.info("5-core pass %d: %d -> %d rows", pass_i + 1, n_before, len(df))
        if len(df) == n_before:
            break
    return df.reset_index(drop=True)


def _first_image(images) -> str:
    """Pick a usable image URL (large > hi_res > thumb) from the meta images list."""
    if not isinstance(images, list):
        return ""
    for key in ("large", "hi_res", "thumb"):
        for img in images:
            if isinstance(img, dict) and img.get(key):
                return img[key]
    return ""


def _load_item_metadata(item_keys: set) -> dict:
    """Stream meta.jsonl and return {parent_asin: metadata dict} for needed items."""
    meta = {}
    if not os.path.exists(META_JSONL):
        logger.warning("Metadata file not found: %s (items will have empty metadata)", META_JSONL)
        return meta
    with open(META_JSONL, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except Exception:
                continue
            asin = rec.get("parent_asin")
            if asin and asin in item_keys:
                meta[asin] = rec
    logger.info("Loaded metadata for %d / %d items", len(meta), len(item_keys))
    return meta


# ============================================================ config
@dataclass
class BuildConfig:
    min_user_interactions: int = MIN_USER_INTERACTIONS
    min_item_interactions: int = MIN_ITEM_INTERACTIONS
    test_fraction: float = TEST_FRACTION
    # Split protocol:
    #   "leave_last_out"  -> each user's most recent interaction is the test item
    #                        (standard next-item recsys protocol; personalization
    #                        can outperform popularity here).
    #   "temporal_global" -> single global timestamp cut (hardest, popularity-favoring).
    split_mode: str = "leave_last_out"
    # Optional subsampling for faster iteration (None = use everything).
    max_users: Optional[int] = None
    seed: int = 42


# ============================================================ main entry
def build_dataset(config: Optional[BuildConfig] = None) -> dict:
    """Build the full dataset artefact and persist it to disk."""
    cfg = config or BuildConfig()
    # Allow overriding the user cap via env without code changes.
    env_cap = os.getenv("AMAZON_MAX_USERS")
    if env_cap and cfg.max_users is None:
        try:
            cfg.max_users = int(env_cap)
        except ValueError:
            pass

    t0 = time.time()
    if not os.path.exists(REVIEWS_CSV):
        raise FileNotFoundError(f"Interactions CSV not found: {REVIEWS_CSV}")

    logger.info("Loading %s ...", REVIEWS_CSV)
    raw = pd.read_csv(
        REVIEWS_CSV,
        dtype={"user_id": str, "parent_asin": str, "rating": float, "timestamp": np.int64},
    )
    logger.info("Loaded %d interactions", len(raw))

    interactions = pd.DataFrame({
        "user_key": raw["user_id"].astype(str),
        "item_key": raw["parent_asin"].astype(str),
        "weight": raw["rating"].astype(float),
        # Amazon Reviews 2023 timestamps are unix milliseconds.
        "ts": (raw["timestamp"].astype(np.int64) // 1000).astype(np.int64),
    })
    interactions = interactions.dropna(subset=["user_key", "item_key"])
    interactions = interactions[(interactions["user_key"] != "") & (interactions["item_key"] != "")]

    # A user reviewing the same item twice: keep the latest.
    interactions = interactions.sort_values("ts").drop_duplicates(
        subset=["user_key", "item_key"], keep="last"
    )

    # -------- optional subsampling (keeps things snappy on large categories)
    if cfg.max_users:
        rng = np.random.default_rng(cfg.seed)
        unique_users = interactions["user_key"].unique()
        if len(unique_users) > cfg.max_users:
            keep = set(rng.choice(unique_users, size=cfg.max_users, replace=False).tolist())
            interactions = interactions[interactions["user_key"].isin(keep)]
            logger.info("Subsampled to %d users -> %d interactions", cfg.max_users, len(interactions))

    # -------- 5-core (guard; benchmark is already 5-core)
    interactions = _five_core_filter(
        interactions, min_u=cfg.min_user_interactions, min_i=cfg.min_item_interactions
    )
    if len(interactions) == 0:
        raise RuntimeError("No interactions left after 5-core filter.")

    # -------- merge logged frontend events (optional)
    live_events = _load_live_interactions()
    if live_events is not None and not live_events.empty:
        known_users = set(interactions["user_key"])
        known_items = set(interactions["item_key"])
        merged = live_events[
            live_events["user_key"].isin(known_users) & live_events["item_key"].isin(known_items)
        ]
        if len(merged) > 0:
            interactions = pd.concat([interactions, merged], ignore_index=True)
        logger.info(
            "Merged %d live events (%d matched ID space, %d dropped)",
            len(live_events), len(merged), len(live_events) - len(merged),
        )

    # -------- integer ID space
    unique_users = interactions["user_key"].unique().tolist()
    unique_items = interactions["item_key"].unique().tolist()
    user_id_of = {k: i for i, k in enumerate(unique_users)}
    item_id_of = {k: i for i, k in enumerate(unique_items)}
    interactions["user_id"] = interactions["user_key"].map(user_id_of).astype(np.int32)
    interactions["item_id"] = interactions["item_key"].map(item_id_of).astype(np.int32)

    # -------- split
    n = len(interactions)
    if cfg.split_mode == "leave_last_out":
        # Each user's most recent interaction is held out for test; everything
        # earlier is train. This is the standard next-item recsys protocol.
        interactions = interactions.sort_values(["user_id", "ts"]).reset_index(drop=True)
        grp = interactions.groupby("user_id")
        pos = grp.cumcount()
        cnt = grp["user_id"].transform("size")
        is_test = (pos == cnt - 1) & (cnt >= 2)  # keep >=1 interaction in train
        test_df = interactions[is_test].reset_index(drop=True)
        train_df = interactions[~is_test].reset_index(drop=True)
        split_ts = int(train_df["ts"].max())
    else:
        interactions = interactions.sort_values("ts").reset_index(drop=True)
        split_idx = int(n * (1.0 - cfg.test_fraction))
        split_ts = int(interactions.iloc[split_idx]["ts"])
        train_df = interactions.iloc[:split_idx].reset_index(drop=True)
        test_df = interactions.iloc[split_idx:].reset_index(drop=True)

    train_users = set(train_df["user_id"].unique())
    train_items = set(train_df["item_id"].unique())
    test_df_warm = test_df[
        test_df["user_id"].isin(train_users) & test_df["item_id"].isin(train_items)
    ].reset_index(drop=True)

    # -------- item metadata table
    meta = _load_item_metadata(set(unique_items))
    items_df = pd.DataFrame({"item_key": unique_items})
    items_df["item_id"] = items_df["item_key"].map(item_id_of).astype(np.int32)

    def _meta_field(asin, builder, default=""):
        rec = meta.get(asin)
        return builder(rec) if rec else default

    items_df["title"] = items_df["item_key"].map(
        lambda a: _meta_field(a, lambda r: str(r.get("title") or ""))
    )
    items_df["brand"] = items_df["item_key"].map(
        lambda a: _meta_field(a, lambda r: str(r.get("store") or ""))
    )
    items_df["category"] = items_df["item_key"].map(
        lambda a: _meta_field(
            a,
            lambda r: str(r.get("main_category") or (r.get("categories") or [""])[-1] or ""),
        )
    )
    items_df["summary"] = items_df["item_key"].map(
        lambda a: _meta_field(a, lambda r: " ".join((r.get("features") or [])[:3]))
    )

    def _desc(r):
        parts = []
        desc = r.get("description")
        if isinstance(desc, list):
            parts.append(" ".join(desc))
        elif desc:
            parts.append(str(desc))
        cats = r.get("categories")
        if isinstance(cats, list) and cats:
            parts.append(" ".join(cats))
        return " ".join(parts)

    items_df["description"] = items_df["item_key"].map(lambda a: _meta_field(a, _desc))
    items_df["price"] = items_df["item_key"].map(
        lambda a: _parse_price(_meta_field(a, lambda r: r.get("price"), default=None))
    )
    items_df["image"] = items_df["item_key"].map(
        lambda a: _meta_field(a, lambda r: _first_image(r.get("images")))
    )
    items_df = items_df.sort_values("item_id").reset_index(drop=True)

    users_df = pd.DataFrame({
        "user_key": unique_users,
        "user_id": [user_id_of[k] for k in unique_users],
    }).sort_values("user_id").reset_index(drop=True)

    # -------- stats
    stats = {
        "n_users": len(unique_users),
        "n_items": len(unique_items),
        "n_interactions": int(n),
        "n_train": int(len(train_df)),
        "n_test_raw": int(len(test_df)),
        "n_test_warm": int(len(test_df_warm)),
        "items_with_metadata": int(len(meta)),
        "sparsity": round(1.0 - n / max(len(unique_users) * len(unique_items), 1), 6),
        "split_ts": split_ts,
        "split_date": str(pd.to_datetime(split_ts, unit="s")),
        "median_interactions_per_user": int(interactions.groupby("user_id").size().median()),
        "median_interactions_per_item": int(interactions.groupby("item_id").size().median()),
        "min_user_interactions": cfg.min_user_interactions,
        "min_item_interactions": cfg.min_item_interactions,
        "test_fraction": cfg.test_fraction,
        "split_mode": cfg.split_mode,
        "elapsed_sec": round(time.time() - t0, 2),
        "source": "Amazon Reviews 2023 (Video_Games, 5-core)",
    }
    logger.info("Dataset stats: %s", stats)

    payload = {
        "items": items_df,
        "users": users_df,
        "train": train_df[["user_id", "item_id", "weight", "ts"]].copy(),
        "test": test_df_warm[["user_id", "item_id", "ts"]].copy(),
        "split_ts": split_ts,
        "stats": stats,
    }

    with open(DATASET_PKL, "wb") as f:
        pickle.dump(payload, f, protocol=pickle.HIGHEST_PROTOCOL)
    logger.info("Wrote %s (%.1f MB)", DATASET_PKL, os.path.getsize(DATASET_PKL) / 1e6)
    return payload


def load_dataset() -> dict:
    if not os.path.exists(DATASET_PKL):
        raise FileNotFoundError(f"{DATASET_PKL} not found. Run: python -m ml.data")
    with open(DATASET_PKL, "rb") as f:
        return pickle.load(f)


def _load_live_interactions() -> Optional[pd.DataFrame]:
    """
    Convert backend/data/interactions.json (real logged frontend events) into
    (user_key, item_key, weight, ts) rows. Keys are the raw app user_id and the
    catalog product_id (parent_asin), matching the unified item space.
    """
    if not os.path.exists(INTERACTIONS_JSON):
        return None
    try:
        with open(INTERACTIONS_JSON, "r", encoding="utf-8") as f:
            events = json.load(f)
    except Exception as exc:
        logger.warning("Could not load %s: %s", INTERACTIONS_JSON, exc)
        return None
    if not events:
        return None

    rows = []
    for ev in events:
        uid = str(ev.get("user_id", "")).strip()
        pid = str(ev.get("product_id", "")).strip()
        if not uid or not pid:
            continue
        weight = ACTION_WEIGHTS.get(str(ev.get("action_type", "view")), 1.0)
        try:
            ts = int(pd.to_datetime(ev.get("timestamp")).timestamp())
        except Exception:
            continue
        rows.append({"user_key": uid, "item_key": pid, "weight": weight, "ts": ts})
    if not rows:
        return None
    return pd.DataFrame(rows)


# ============================================================ CLI entry
if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    build_dataset()
