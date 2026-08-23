"""
Recommender v2 package.

Modules:
  utils         - ranking metrics + bootstrap CIs
  data          - dataset build, temporal split, 5-core filter
  content_model - TF-IDF -> dense item embeddings
  als_model     - ALS retriever (implicit) with scipy-SVD fallback
  index         - FAISS ANN wrapper with numpy fallback
  ranker        - LightGBM LambdaRank re-ranker
  pipeline      - RecommenderV2 orchestrator (retrieval -> rank -> diversify)
  evaluate      - temporal offline eval, baselines, bootstrap CIs
"""

ARTIFACTS_VERSION = "v2.0"
