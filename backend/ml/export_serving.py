"""Run python -m ml.export_serving after training and evaluating trusted local models."""
import gzip
import json
import pickle
from pathlib import Path

import numpy as np

from .als_model import ALSRetriever
from .content_model import ContentModel
from .data import ARTIFACT_DIR, load_dataset


def export():
    source = Path(ARTIFACT_DIR)
    target = source.parent / "serving"
    target.mkdir(exist_ok=True)
    als = ALSRetriever.load()
    content = ContentModel.load()
    items = load_dataset()["items"].sort_values("item_id")
    with (source / "feature_store.pkl").open("rb") as stream:
        popularity = pickle.load(stream).popularity
    report = json.loads((source / "eval_report.json").read_text())
    meta = json.loads((source / "pipeline_meta.json").read_text())
    with gzip.open(source.parent / "storefront.jsonl.gz", "rt", encoding="utf-8") as stream:
        keys = {json.loads(line)["product_id"] for line in stream}
    if (set(items.item_key) != keys or len(items) != len(keys)
            or not np.array_equal(items.item_id, np.arange(len(items)))
            or len(items) != als.n_items or content.n_items != len(items)
            or len(popularity) != len(items) or report["pipeline_meta"] != meta):
        raise ValueError("Model, evaluation and catalog must match")
    # No account IDs, training interactions, reviews or executable pickle files.
    np.savez_compressed(target / "items.npz", keys=items.item_key.to_numpy(dtype=str),
                        factors=als.item_factors, embeddings=content.item_embeddings,
                        popularity=popularity)
    # Anonymous training factors for the numeric demo only. Memory-map on demand.
    np.save(target / "factors.npy", als.user_factors, allow_pickle=False)
    (target / "evaluation.json").write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    export()
