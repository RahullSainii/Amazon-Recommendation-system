# Design Doc — Recommendation System

## 1. Problem

Given a catalog of products and a log of user interactions (reviews / views /
cart / purchase), recommend the *next* items a user is most likely to engage
with. Success = beating a popularity baseline on ranking quality by a
statistically significant margin, served with low latency and graceful
degradation.

## 2. Requirements & non-goals

**Functional**
- Personalized top-K for a known user; sensible cold-start for new users.
- Content-similar items for a product page.
- Log interactions and fold them into the next training run.

**Non-functional (targets)**
- Recommendation latency: interactive (< ~50 ms model time at this scale).
- Reproducible offline evaluation with confidence intervals.
- No hard dependency on any single infra component (Redis / FAISS / Postgres
  each have fallbacks).

**Non-goals (current)**
- Online/streaming model updates (training is batch).
- Session/sequence modeling (future work).

## 3. Data

- Source: Amazon Reviews 2023, *Video Games* category, 5-core (every user and
  item has ≥ 5 interactions). 94.8K users, 25.6K items, 815K interactions.
- Item metadata (title, brand/store, category, price, image URL) joins on
  `parent_asin`, filtered to the items that actually appear in interactions.
- **Split: leave-last-out per user** (standard next-item protocol). A
  global-temporal split is also supported for stress-testing (popularity is
  near-unbeatable there — documented in EVALUATION.md).

## 4. Architecture

```
interactions.csv + meta.jsonl
        │  ml/data.py  (5-core, split, integer id space)
        ▼
   dataset.pkl
        │  ml/train.py
        ├── ContentModel   TF-IDF → TruncatedSVD(64) → L2   → FAISS(content)
        ├── ALSRetriever   implicit ALS (64f)               → FAISS(als)
        ├── FeatureStore   per-user/item features
        └── Ranker         LightGBM LambdaRank (ablation)
        ▼
   RecommenderV2.recommend(user_id, k)
        1. retrieve: ALS top-500 ∪ content top-100 ∪ popularity top-200
        2. drop already-seen
        3. rank by ALS score           (served; use_ranker=True → LightGBM)
        4. optional MMR diversification
        5. return top-K
```

## 5. Serving path

- `/api/recommendations` (auth) → resolve the user → `RecommenderV2.recommend`.
- Warm users (in training ID space) get ALS-ranked recommendations.
- New app users get seed-based / popularity recommendations from their logged
  in-app interactions.
- Results are cached in Redis (TTL) keyed by user + variant; FAISS keeps model
  time low; artefacts lazy-load on first request.

## 6. Evaluation

- Baselines: random, popularity, item-item CF, ALS-only, hybrid.
- Metrics: Precision/Recall/NDCG/MAP @10, per-user, 500-sample bootstrap 95% CIs;
  catalog coverage and exposure Gini; retrieval recall@N.
- **Result:** served ALS beats popularity by +256% NDCG@10 with non-overlapping
  CIs. The LightGBM ranker did **not** beat ALS (train/serve mismatch +
  retrieval ceiling) → shipped ALS, kept ranker as ablation.

## 7. Key tradeoffs & decisions

| Decision | Rationale |
|---|---|
| Serve ALS score, not LightGBM | Eval showed ALS wins; complexity must earn its place |
| Leave-last-out as headline protocol | Standard next-item eval; isolates personalization |
| FAISS `IndexFlatIP` (exact) | At 25K items it's sub-ms; swap to IVFPQ past ~1M items |
| Candidate union incl. popularity | Lifts retrieval recall (0.21 → 0.43) |
| Batch retraining, not online | Simplicity; logged events feed the next run |

## 8. Limitations & roadmap

- **Retrieval recall@500 = 0.43** is the quality ceiling; multi-source / session
  retrieval is the highest-leverage next step.
- The learned ranker needs a next-item training objective (predict held-out
  recent interactions) to have a chance of beating ALS.
- Postgres adapter stores documents in JSONB (indexed); a normalized relational
  schema is the longer-term plan.
- No online learning; sequence-aware modeling (SASRec/GRU4Rec) is future work.
