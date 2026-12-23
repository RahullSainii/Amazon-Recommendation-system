# AmazonRecs operations

## Request path

```mermaid
sequenceDiagram
    participant UI as React
    participant API as Flask
    participant DB as Document store
    participant ML as ALS and FAISS
    participant T as Telemetry
    UI->>API: Record view, click or dismissal
    API->>DB: Append timestamped interaction
    UI->>API: Request recommendations with bearer token
    API->>DB: Read interactions and preferences
    API->>ML: Weighted seed keys and diversity option
    ML-->>API: Ranked keys or cold-start popularity
    API->>API: Hydrate products, filter dismissals and apply preferences
    API->>DB: Save served product IDs and assigned strategy
    API->>T: Count returned items
    API-->>UI: Cards and reasons
```

### Storage

PostgreSQL stores documents in `app_documents`. The relational columns are an integer primary key, collection name, JSONB payload and creation/update timestamps. Expression indexes accelerate lookups by user and product. The references below are application-level identifiers inside JSON.

```mermaid
erDiagram
    USERS ||--o{ INTERACTIONS : creates
    PRODUCTS ||--o{ INTERACTIONS : receives
    USERS ||--o| PREFERENCES : selects
    USERS ||--o| CARTS : owns
    USERS ||--o| WISHLISTS : saves
    USERS ||--o{ ORDERS : places
    USERS ||--o{ RECOMMENDATION_HISTORY : receives
    USERS ||--o{ USER_EXPERIMENT_ASSIGNMENTS : joins
```

The bundled catalog supports read-only product browsing when the product store is empty. JSON user storage is for development. An ephemeral filesystem can lose user state on restart. Verify PostgreSQL connectivity before relying on persistent accounts. The in-process page cache stores at most 96 bundled results. PostgreSQL queries do not use it.

### Experiments

The default treatment uses the strongest signal per product among views (1), recommendation clicks (2), cart additions (4) and purchases (6). The signal halves every seven days and doubles for the latest 30 minutes. Up to 20 products contribute to the weighted average ALS vector. Dismissals suppress that item. This is a rolling recency boost, independent of browser session boundaries.

Use a shared Redis instance for persistent analytics. Set `ENABLE_RECOMMENDATION_AB_TEST=true` on the API to enroll stable user buckets in popularity, weighted ALS and weighted ALS with MMR diversity. Default traffic has a separate key. Compare variants over a fixed time horizon and avoid selecting a winner until each arm has sufficient users. The dashboard counts returned cards as impressions, including cards below the fold. Clicks, cart additions and purchases are attributed to the last list containing the item within 24 hours. Counts are event based, so multiple events per shopper are possible. CTR uses impressions, cart rate uses impressions and purchase rate uses clicks. Diversity is mean distinct categories per list. Redis HyperLogLog estimates unique exposed products. Live exposure and offline benchmark coverage measure different populations.

### Model versions

1. Set GitHub Actions secrets `REVIEWS_URL` and `METADATA_URL` to trusted HTTPS sources for the review CSV and metadata JSONL. Keep raw data out of Git. Run the candidate workflow manually or set repository variable `ENABLE_RETRAIN=true` for Monday 02:30 UTC runs.
2. The workflow checks input columns, rating ranges, timestamps and metadata coverage. It rebuilds the dataset, trains, evaluates on 6,000 users and compares against the committed evaluation. A candidate must beat popularity and retain at least 95% of prior NDCG, recall and coverage. Rating-distribution total variation over 0.10 or mismatched catalog keys blocks release. This detects snapshot drift only.
3. GitHub Actions retains the tested candidate for 60 days. Optional MLflow tracking uses `MLFLOW_TRACKING_URI` and `MLFLOW_TRACKING_TOKEN` secrets. Optional S3 uploads use variables `MODEL_BUCKET`, `MODEL_REGION` and scoped secrets `MODEL_ACCESS_KEY_ID`, `MODEL_SECRET_ACCESS_KEY`. Configure bucket versioning and limit writes to the playshelf prefix. S3 stores staged bundles. Promote only after the entire workflow succeeds.
4. Run **Prepare model promotion or rollback** from main with a successful training run ID. For rollback supply a previously deployed full commit SHA instead. The workflow tests the chosen version and creates a review branch. Review the serving diff before merging. Main remains the deployment source. The existing Git bundle keeps startup independent of external artifact storage.
5. Verify `/api/ml/v2/health`, `/api/ml/v2/recommend/42?k=5`, product neighbors and signed-in picks. If the loader fails, check dimensions and catalog alignment. Redeploy a known good version. Avoid running the legacy destructive seed scripts on shared databases.

### Monitoring

Set a random `METRICS_TOKEN` on Render. Export the same value plus a separate `GRAFANA_PASSWORD` on the monitoring host and run `docker compose -f ops/compose.yml up -d`. The provisioned dashboard is at http://localhost:3001 and Prometheus at http://localhost:9090. The scraper targets the project Render address. Check platform costs before enabling continuous polling. Without credentials the metrics route returns 404.

The dashboard shows route and inference latency, request/error rates, CPU and resident memory on Linux, model availability, cache hits, attributed click rate and approximate exposure. Exposure updates on analytics summary reads. Cache outcomes for the local LRU are approximate under concurrency. Use one API worker for process metrics. Alert rules cover prolonged service downtime, high HTTP error rates and high P95 latency. Notification delivery needs an Alertmanager receiver. If Redis fails, analytics may be incomplete while recommendation computation continues.

### Capacity planning

At one million users, start with measured peak reads, writes and item count. Replace scans of each user's growing history with indexed, bounded event queries and a materialized recent profile. Persist dismissals separately. Batch analytics writes, isolate inference workers, shard by user when necessary and replay real traffic distributions against staging. Measure memory per worker before scaling replicas. Keep exact inner-product retrieval until item growth justifies an approximate index, then measure recall against exact retrieval.
