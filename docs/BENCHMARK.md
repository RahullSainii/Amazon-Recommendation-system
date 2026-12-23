# Local performance experiment

Locust drove two 25-second runs on Windows with Python 3.12, Flask's threaded development server on loopback, one model process, FAISS and a warm bundled catalog. Each run ramped to 20 simulated shoppers at five per second with 1.7–2.3 seconds of think time. The endpoint weights were 3 catalog, 2 search, 2 numeric ALS and 1 similarity. The baseline was commit `b2b7bbf`. The second build added a bounded page cache to the bundled catalog path.

| Endpoint | Before requests | Before P95 ms | After requests | After P95 ms |
|---|---:|---:|---:|---:|
| Browse | 86 | 26 | 87 | 12 |
| Search | 62 | 52 | 63 | 9 |
| Numeric ALS demo | 60 | 33 | 56 | 21 |
| Similar products | 27 | 23 | 30 | 16 |
| Combined | 235 | 36 | 236 | 16 |

Both runs completed with zero errors and about 9.7 requests/s. Combined P50 moved from 9 to 6 ms and P99 from 79 to 31 ms. [Baseline CSV](before.csv) and [cached CSV](after.csv) include all percentile buckets.

These are short, unsaturated runs with repeated queries. A preliminary higher-frequency loopback run triggered 429 responses at the single-client rate limit. Both reported runs use the same slower pacing. Identical searches favor the cache. Differences on unrelated routes can reflect scheduling and random task mix. This experiment does not measure PostgreSQL, Render cold starts, authenticated dashboard latency, maximum throughput or model quality.

## Reproduce

Install backend requirements in the active environment. From the project root install Locust with `python -m pip install locust`. Run `python bench/run.py before` and `python bench/run.py after` sequentially. The runner uses a disposable local app on port 5086 and writes logs and CSVs under `backend/.tmp`. The baseline needs the Git history for the specified commit.

For the browser walkthrough install Playwright, Chrome and imageio-ffmpeg. Build the frontend with `REACT_APP_API_URL=http://127.0.0.1:5086` and run `python bench/run.py demo`. It uses a disposable local shopper, exercises recommendation feedback and product comparison, checks a 390-pixel mobile viewport, and regenerates the screenshots and a short slide walkthrough. Rebuild with the deployment API URL for production.
