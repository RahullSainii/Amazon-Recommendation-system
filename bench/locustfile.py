"""Use only against the disposable sandbox_server.py fixture."""
from locust import HttpUser, task, between


class Shopper(HttpUser):
    host = "http://127.0.0.1:5086"
    wait_time = between(1.7, 2.3)

    def on_start(self):
        if self.host != Shopper.host or self.host != "http://127.0.0.1:5086":
            raise ValueError("This benchmark requires the local fixture")

    @task(3)
    def browse(self):
        self.client.get("/api/products?limit=40", name="catalog")

    @task(2)
    def search(self):
        self.client.get("/api/products?q=playstation&limit=40", name="search")

    @task(2)
    def recommend(self):
        self.client.get("/api/ml/v2/recommend/42?k=8", name="ALS")

    @task
    def similar(self):
        self.client.get("/api/products/B00Z9TLVK0/similar", name="similar")
