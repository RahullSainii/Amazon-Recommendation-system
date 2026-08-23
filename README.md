# Amazon-Recommendation-System

A full-stack e-commerce recommender: React frontend, Flask API, and a two-stage
ML engine (implicit-ALS retrieval + FAISS ANN, with an optional LightGBM
re-ranker). Recommendation quality is measured against five baselines with
bootstrap confidence intervals.

## 📊 Headline result

On **Amazon Reviews 2023 — Video Games (5-core)**, evaluated **leave-last-out**
(each user's most recent purchase held out), K=10, 95% CIs over 6,000 users:

| Model | NDCG@10 | Recall@10 |
|---|---|---|
| **ALS retrieval (served)** | **0.0401** [0.0362, 0.0446] | **0.0758** |
| item-item CF | 0.0386 [0.0348, 0.0428] | 0.0688 |
| LightGBM ranker *(ablation)* | 0.0233 [0.0202, 0.0263] | 0.0442 |
| popularity | 0.0113 [0.0093, 0.0133] | 0.0230 |
| random | ~0 | ~0 |

**The served model beats the popularity baseline by +256% on NDCG@10 with
non-overlapping confidence intervals** — a statistically significant win. See
[`docs/EVALUATION.md`](docs/EVALUATION.md) for the full report, including the
honest finding that the learned re-ranker did *not* beat tuned ALS.

## 📐 Architecture

```mermaid
graph TD
    User([User Client - React]) -->|REST/HTTP| API(Flask API Gateway)
    
    subgraph Backend Infrastructure
        API <--> Cache[(Redis Cache)]
        API <--> DB[(PostgreSQL/JSON DB)]
        
        API --> MLEngine{ML Recommendation Engine}
        
        subgraph Machine Learning Pipeline
            MLEngine --> StratPop[Popularity Baseline]
            MLEngine --> StratSVD[Collaborative Filtering - SVD]
            MLEngine --> StratTFIDF[Content-Based - TF-IDF]
            
            StratPop --> Blending[Hybrid Blending]
            StratSVD --> Blending
            StratTFIDF --> Blending
        end
    end
```

## 🛠️ Tech Stack

- **Frontend:** React, TailwindCSS, Context API
- **Backend:** Flask (Python), Gunicorn
- **Machine Learning:** `implicit` (ALS), FAISS (ANN), LightGBM (LambdaRank), Scikit-Learn, SciPy, Pandas, NumPy
- **Database:** PostgreSQL (with JSONB for flexible schema) / JSON backend fallback
- **Caching & KV:** Redis
- **Containerization:** Docker (optional)

## 🚀 Features

- **Two-stage recommender (v2):** ALS collaborative retrieval (via `implicit`) → FAISS ANN candidate generation → LightGBM LambdaRank re-ranking → MMR diversification. A simpler hybrid (SVD + TF-IDF + popularity) is retained as v1.
- **Event logging with batch retraining:** User interactions (view / add-to-cart / purchase) are logged and merged into the offline training set (`ml/data.py`). Retraining is batch, not online — there is no live model update loop.
- **Caching with graceful fallback:** Redis caches personalized recommendations and similar-product lookups, with an in-memory/no-op fallback when Redis is unavailable.
- **Experimentation framework:** A/B assignment via stable SHA-256 hashing. The current experiment toggles between the hybrid and popularity strategies and records impression/click/conversion counters.

> Honesty note: metrics are reported from a reproducible offline harness (`ml/evaluate.py`) with bootstrap confidence intervals. See `docs/EVALUATION.md` for the current numbers, including where the hybrid does and does not beat simpler baselines.

## 🧑‍💻 Setup Instructions

### 1. Backend Setup

```bash
cd backend
python -m venv venv
# Windows: venv\Scripts\activate | Unix: source venv/bin/activate
pip install -r requirements.txt
python seed.py # Seeds the database (Look out for dev credentials!)
python app.py
```

### 2. Frontend Setup

```bash
cd frontend
npm install
npm run dev
```

## 🧠 ML Methodology

Two-stage retrieval-and-rank, evaluated end-to-end:

1. **Retrieval — implicit ALS + FAISS.** An implicit-feedback ALS model
   (Hu/Koren/Volinsky confidence weighting) learns 64-dim user/item factors;
   FAISS `IndexFlatIP` serves approximate top-N over item factors. Candidates
   are the union of ALS top-500, content-embedding top-100, and popularity top-200.
2. **Ranking — ALS score (served).** Candidates are ordered by ALS score, which
   the offline evaluation found to be the strongest ranker on this data.
3. **Re-ranker — LightGBM LambdaRank (optional ablation).** A gradient-boosted
   ranker trained on ALS-mined hard negatives is available via
   `use_ranker=True`, but the evaluation showed it does *not* beat plain ALS, so
   it is not used in serving. This negative result is documented, not hidden.
4. **Content model — TF-IDF → TruncatedSVD.** Dense item embeddings power
   content-based candidates and cold-start.
5. **Cold-start.** Unknown users fall back to popularity; users with seed
   interactions get content/ALS-based recommendations from those seeds.

The evaluation is deliberately rigorous: five baselines (random, popularity,
item-item CF, ALS-only, hybrid), per-user metrics with 500-sample bootstrap 95%
CIs, plus catalog coverage and exposure Gini. Full write-up in
[`docs/EVALUATION.md`](docs/EVALUATION.md).

## 📡 API Endpoints

| Method | Endpoint | Description |
| :--- | :--- | :--- |
| `POST` | `/api/auth/login` | Authenticate; returns access + refresh tokens |
| `POST` | `/api/auth/refresh` | Exchange a refresh token for a new access token |
| `GET` | `/api/products` | Paginated product catalog |
| `GET` | `/api/products/<id>/similar` | Content-similar items to a product |
| `GET` | `/api/recommendations` | Personalized recommendations (auth) |
| `POST` | `/api/interactions` | Record a user interaction (view/cart/purchase) |
| `GET` | `/api/ml/health`, `/api/ml/v2/health` | Model health / readiness |
| `GET` | `/api/ml/v2/metrics` | Latest offline evaluation report |

## 🌟 Engineering Notes

- **Cold start:** New/unknown users fall back to a popularity ordering; when seed interactions exist, content-based ANN over the seed items is used.
- **Learning-to-Rank:** The re-ranker is a LightGBM LambdaRank model trained on ALS-mined hard negatives (to address the two-stage train/serve mismatch) with graded relevance labels.
- **Evaluation rigor:** Leave-last-out protocol (global-temporal also supported), five baselines (random / popularity / item-item CF / ALS-only / hybrid), per-user metrics with 95% bootstrap CIs, plus catalog coverage and Gini exposure.
- **Honest ablation:** the LightGBM re-ranker underperformed tuned ALS on this data, so ALS is served and the ranker is kept as a documented experiment (see EVALUATION.md).
- **Failure modes:** Graceful degradation throughout — Redis → in-memory, FAISS → NumPy top-k, `implicit` → SciPy SVD, LightGBM → ALS blend, Postgres → JSON store.
- **Data pipeline:** Offline batch training produces all artefacts under `backend/ml_artifacts/`. Logged frontend events are ingested into the next training run; there is no online/streaming update.

### Known limitations / roadmap

- Candidate retrieval recall is the current quality ceiling; improving it is prioritized over ranker tuning.
- The Postgres adapter currently stores documents as JSONB rows; a normalized relational schema with indexes is planned.

## 📊 Evaluation Methodology

To validate recommendation quality, models are periodically evaluated using an offline train/test split of historical interaction data. The primary metrics we track include:

- **Precision@K:** Measures the proportion of recommended items in the top-K that were actually relevant (clicked/purchased).
- **Recall@K:** Measures the proportion of total relevant items that successfully made it into the top-K recommendations.
- **NDCG@K:** Normalized Discounted Cumulative Gain assesses the ranking quality—rewarding models that place highly relevant items at the very top of the list.
- **Coverage:** Ensures the system explores the catalog rather than exploiting a small subset of popular items.
