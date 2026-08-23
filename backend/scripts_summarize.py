import json, sys
r = json.load(open(sys.argv[1] if len(sys.argv) > 1 else "ml_artifacts/eval_report.json", encoding="utf-8"))
print(f"n_test_users={r['n_test_users']}  n_items={r['n_items']}  n_users={r['n_users']}")
print(f"pipeline_meta: als_factors={r['pipeline_meta'].get('als_factors')} "
      f"content_dim={r['pipeline_meta'].get('content_dim')} "
      f"als_iters={r['pipeline_meta'].get('als_iterations')} "
      f"ranker_est={r['pipeline_meta'].get('ranker_estimators')}")
print()
print(f"{'model':16s} {'P@10':>9s} {'R@10':>9s} {'NDCG@10':>9s} {'MAP@10':>9s} {'cov':>7s} {'gini':>7s}")
for m, v in r["models"].items():
    print(f"{m:16s} {v['precision@10']['mean']:9.5f} {v['recall@10']['mean']:9.5f} "
          f"{v['ndcg@10']['mean']:9.5f} {v['map@10']['mean']:9.5f} "
          f"{v['coverage@10']:7.4f} {v['gini_exposure@10']:7.4f}")
print()
print(f"headline NDCG lift  vs popularity : {r['headline_lift_vs_popularity_ndcg']}%")
print(f"headline NDCG lift  vs item-item CF: {r['headline_lift_vs_itemitem_ndcg']}%")
rr = r.get("retrieval_recall_at_n", {})
if rr:
    print(f"retrieval recall @ N={rr.get('n_candidates')}: {rr.get('mean')} "
          f"(fraction of held-out items that reach the ranker)")
