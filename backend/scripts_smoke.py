import time
from ml.pipeline import RecommenderV2

p = RecommenderV2().load()
print("als_backend:", p.als.backend, " n_users:", p.als.n_users, " n_items:", p.als.n_items)
# warm the FAISS index
_ = p.recommend(0, k=5)
for uid in [0, 100, 5000, 9999, 99999]:
    t = time.perf_counter()
    r = p.recommend(uid, k=5)
    dt = (time.perf_counter() - t) * 1000
    strat = r[0]["rec_strategy"] if r else "empty"
    top1 = (r[0]["title"] or "")[:60] if r else ""
    print(f"user {uid:>6d}  strategy={strat:24s}  {dt:6.2f} ms  top1={top1!r}")

# latency benchmark across 500 users
import numpy as np
rng = np.random.default_rng(0)
uids = rng.integers(0, p.als.n_users, size=500)
lat = []
for uid in uids:
    t = time.perf_counter()
    p.recommend(int(uid), k=10)
    lat.append((time.perf_counter() - t) * 1000)
lat = np.array(lat)
print(f"\nlatency over {len(lat)} recommend() calls (k=10, n_cand=500, MMR on):")
print(f"  p50 = {np.percentile(lat, 50):.2f} ms")
print(f"  p95 = {np.percentile(lat, 95):.2f} ms")
print(f"  p99 = {np.percentile(lat, 99):.2f} ms")
print(f"  mean= {lat.mean():.2f} ms")
