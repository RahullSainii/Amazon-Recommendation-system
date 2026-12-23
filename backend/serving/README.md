# Deploying the trained recommender

From backend, run `python -m ml.export_serving` after training and evaluating
the model locally. Commit the generated serving files and reference snapshot together. The exporter
requires trusted local artifacts and checks the catalog IDs and evaluation metadata.

The website folds signed-in shoppers' recent product interactions into the trained
ALS item space. New users get the training popularity order. Product pages use the
content index. Set ENABLE_RECOMMENDATION_AB_TEST=true to start a separate three-arm experiment
with stable assignments for popularity, weighted ALS and diversified ALS. The legacy LOAD_ML_ON_STARTUP
flag only controls v1. V2 loads lazily. Check /api/ml/v2/health after deployment.

The numeric demo endpoint uses anonymous training factors. The export omits
training histories and user identifiers, so this demo cannot exclude previously
seen training items or retrieve by training content profiles. Live ALS excludes
the shopper's seed items. The evaluation report describes the offline benchmark.
