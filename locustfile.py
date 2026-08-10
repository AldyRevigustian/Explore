"""Locust stress test for the propensity API. See README.md.
"""

import os
import random

from locust import HttpUser, between, task

MAX_CUST_ID  = int(os.getenv("MAX_CUST_ID", "200000"))
PAYLOAD      = int(os.getenv("PAYLOAD", "10"))
# Valid pygroup_id values for this pyissue - check via GET /pygroups
PYGROUP_IDS  = [int(x) for x in os.getenv("PYGROUP_IDS", "1,2,3").split(",")]
# Requests slower than this are reported as failures. Set to 0 to disable and
# judge on HTTP status alone.
SLOW_MS      = int(os.getenv("SLOW_MS", "2000"))


def random_custs(n: int):
    return [f"{random.randint(1, MAX_CUST_ID):011d}" for _ in range(n)]


class PropensityUser(HttpUser):
    wait_time = between(0.1, 0.5)

    @task(10)
    def query(self):
        payload = {
            "cust_no": random_custs(PAYLOAD),
            "pygroup_id": random.choice(PYGROUP_IDS),
        }
        with self.client.post("/propensity", json=payload,
                              name=f"/propensity [{PAYLOAD}]",
                              catch_response=True) as r:
            # 503 SERVER_BUSY is deliberate load shedding, not a fault. It is
            # reported under its own name so the summary separates "over
            # capacity" from "broken".
            if r.status_code == 503:
                r.failure("shed: server at capacity")
            elif r.status_code != 200:
                r.failure(f"HTTP {r.status_code}")
            elif SLOW_MS and r.elapsed.total_seconds() * 1000 > SLOW_MS:
                r.failure(f"slower than {SLOW_MS}ms")

    @task(1)
    def meta(self):
        """Cheap endpoint - confirms the event loop is not starved."""
        self.client.get("/status", name="/status")
