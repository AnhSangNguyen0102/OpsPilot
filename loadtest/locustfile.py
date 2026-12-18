"""ShopLite traffic for experiments (task 2.6).

Each user makes about one request per second, so the user count is the request rate:
6 users ≈ 6 RPS of background load (the plan asks for 5-10). The mix is mostly orders,
which touch every service, plus reads of orders and products.

Background (in cluster):  kubectl apply -k loadtest            -> 6 users, runs until deleted
Spike for false alarms:   uv run faults inject load_spike      -> +24 users for 2 minutes

Locally against docker compose:
  docker run --rm -v ${PWD}/loadtest:/mnt -p 8089:8089 locustio/locust:2.48.0 \
    -f /mnt/locustfile.py --host http://host.docker.internal:8001 \
    --headless -u 6 -r 2 --run-time 15m
"""

import os
import random

from locust import HttpUser, constant_throughput, task

SKUS = ["SKU-001", "SKU-002", "SKU-003", "SKU-004", "SKU-005"]
# orders is the host; inventory is called directly for product reads.
INVENTORY_URL = os.environ.get("INVENTORY_URL", "http://inventory:8000")


class Shopper(HttpUser):
    wait_time = constant_throughput(1)

    def on_start(self) -> None:
        self.order_ids: list[str] = []

    @task(6)
    def place_order(self) -> None:
        body = {"sku": random.choice(SKUS), "quantity": random.randint(1, 3)}
        with self.client.post("/orders", json=body, catch_response=True) as resp:
            if resp.status_code == 201:
                # Keep a few ids to read back; bounded so a long run does not grow memory.
                self.order_ids = [*self.order_ids[-19:], resp.json()["id"]]
                resp.success()
            else:
                resp.failure(f"status {resp.status_code}")

    @task(2)
    def read_order(self) -> None:
        if not self.order_ids:
            return
        self.client.get(f"/orders/{random.choice(self.order_ids)}", name="/orders/{order_id}")

    @task(2)
    def browse_product(self) -> None:
        self.client.get(
            f"{INVENTORY_URL}/products/{random.choice(SKUS)}", name="inventory /products/{sku}"
        )
