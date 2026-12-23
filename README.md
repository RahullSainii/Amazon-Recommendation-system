# AmazonRecs · Personalized product discovery

[Live storefront](https://amazon-recommendation-system-j3tl.vercel.app/) · [Walkthrough](docs/walkthrough.mp4) · [Model health](https://amazon-recommendation-system-2.onrender.com/api/ml/v2/health) · [Benchmark](docs/BENCHMARK.md) · [Operations](docs/OPERATIONS.md)

AmazonRecs helps shoppers explore **25,612 products** and find alternatives based on what they view, save to their cart or purchase. The storefront runs on React and Flask. The recommender uses 64-dimensional ALS factors, FAISS and content embeddings.

![AmazonRecs home with six shopping sections](docs/storefront.png)

## Explore the dashboard

Choose a section on Home or Dashboard. Each link opens a dedicated page with search, price and rating filters, pagination and side-by-side comparison for up to three products. Anyone can browse. Sign in and view an item to start receiving personalized picks.

| Section | Examples |
|---|---|
| [Computers](https://amazon-recommendation-system-j3tl.vercel.app/dashboard/computers) | Keyboards, mice and laptop accessories |
| [Audio](https://amazon-recommendation-system-j3tl.vercel.app/dashboard/audio) | Headphones, earbuds and microphones |
| [Mobile](https://amazon-recommendation-system-j3tl.vercel.app/dashboard/mobile) | USB-C cables, screen protectors and watch accessories |
| [Storage](https://amazon-recommendation-system-j3tl.vercel.app/dashboard/storage) | Hard drives, flash drives and memory cards |
| [Charging](https://amazon-recommendation-system-j3tl.vercel.app/dashboard/charging) | Cables, power adapters and charging docks |
| [Games](https://amazon-recommendation-system-j3tl.vercel.app/dashboard/games) | Games, consoles and platform accessories |

| Audio catalog | Personalized computer picks |
|---|---|
| ![Audio section and filters](docs/audio.png) | ![Computers section with ranked items](docs/computers.png) |

New shoppers see frequently reviewed items from different sections. Once a shopper interacts with products, the API scores items inside the selected section. Open **Why this pick?** on the main dashboard to dismiss a recommendation. [Mobile preview](docs/mobile.png)

Sections use product titles and catalog labels from the existing gaming-heavy dataset. Some accessories fit several sections and are assigned to the first matching rule. **All products** retains every original item, including those outside the curated sections.

## What the model learned

The offline experiment used 814,586 interactions from 94,762 users in Amazon Reviews 2023, Video Games 5-core. Each user's last interaction was held out. Results below use 6,000 evaluated users and bootstrap 95% confidence intervals.

| Model | NDCG@10 | Recall@10 |
|---|---|---|
| **ALS retrieval** | **0.0401** [0.0362, 0.0446] | **0.0758** |
| item-item CF | 0.0386 [0.0348, 0.0428] | 0.0688 |
| LightGBM ranker *(ablation)* | 0.0233 [0.0202, 0.0263] | 0.0442 |
| popularity | 0.0113 [0.0093, 0.0133] | 0.0230 |
| random | ~0 | ~0 |

ALS achieved 0.0401 NDCG@10 versus 0.0113 for popularity, a 256% relative improvement using unrounded scores. Item-item collaborative filtering was close. LightGBM ranked worse, so the deployed scorer uses ALS. The live session weighting and optional diversity treatment require separate online evaluation. [Full evaluation](docs/EVALUATION.md)

## Serving architecture

```mermaid
flowchart LR
    React[React on Vercel] --> API[Flask on Render]
    API --> PG[(PostgreSQL JSONB)]
    API --> Cache[(Redis)]
    API --> Catalog[Bundled catalog fallback]
    API --> Activity[Recency and action weights]
    Activity --> ALS[ALS seed vector]
    ALS --> Search[FAISS inner product]
    Search --> Rank[ALS score and optional MMR]
    Rank --> API
    API --> Content[Content neighbors via FAISS]
    ALS --> Section[Score selected section]
    Section --> Rank
    API --> Cold[Frequently reviewed products by section]
    Prom[Prometheus] --> API
    Grafana --> Prom
```

The 64-dimensional factors are trained offline. The live API converts up to 20 recent products into a weighted vector at request time. Purchases influence ranking more than views. Product neighbors use TF-IDF and truncated SVD embeddings. Exact FAISS search also has a NumPy fallback. [Storage, sequence diagram and scaling plan](docs/OPERATIONS.md)

![Dashboard and offline benchmark](docs/dashboard.png)

## Run locally

Use Python 3.11 or 3.12 and Node 20 or later. From a fresh checkout, create and activate a virtual environment, then run these commands in separate terminals.

```sh
cd backend
python -m pip install -r requirements.txt
python app.py
```

```sh
cd frontend
npm ci
npm start
```

Open http://localhost:3000. Set `LOAD_ML_ON_STARTUP=false` in backend/.env to skip the legacy v1 loader. V2 loads from the tracked inference bundle on first use. No seed command or production credentials are needed for the demo. Use a separate local database for development.

## Verify

- In backend run `python -m pytest -q`. The PostgreSQL round-trip test requires a disposable `TEST_DATABASE_URL`. CI supplies an isolated service.
- In frontend run `npm test -- --watchAll=false --runInBand` and `npm run build`.
- [Local Locust benchmark](docs/BENCHMARK.md) covers the catalog, repeated search, numeric ALS demo and similar products. Combined P95 went from 36 ms to 16 ms in two short local runs.
- [Model versions and monitoring](docs/OPERATIONS.md) covers the opt-in training workflow, drift checks, release gates, rollback, three-arm experiments, Prometheus and Grafana.

## API highlights

| Route | Purpose |
|---|---|
| GET /api/products?paginate=1&price=50&rating=4 | Filtered results and count |
| GET /api/products?section=audio&paginate=1 | Section catalog and count |
| GET /api/recommendations?section=computers | Signed-in recommendations within Computers |
| GET /api/products/{id}/similar | Content neighbors |
| GET /api/recommendations | Signed-in shopper recommendations |
| GET /api/recent | Signed-in shopper history |
| POST /api/interactions | Signed-in view, click or dismissal |
| GET /api/ml/v2/metrics | Offline evaluation report |
| GET /api/ml/v2/recommend/42 | Anonymous training-factor demo |
| GET /metrics | Prometheus with a configured bearer token |

The numeric endpoint demonstrates trained factors without private shopper histories. To test personalization, use an account and inspect the dashboard after browsing.
