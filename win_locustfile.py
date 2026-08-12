"""Locust untuk tes Windows tanpa Docker, menyebar ke semua port API.

Beda dengan locustfile.py:

- Tiap user memilih satu port API dan menempel di situ seumur hidupnya, meniru
  klien keep-alive sungguhan. Karena tiap port adalah proses tersendiri,
  pembagiannya rata secara konstruksi - tidak ada balapan accept().

- Memakai FastHttpUser, bukan HttpUser. HttpUser memakai requests dan
  menghabiskan ~1 ms CPU Python per request, yang di banyak mesin membuat
  generator jenuh lebih dulu daripada service-nya. FastHttpUser memakai
  geventhttpclient dan jauh lebih murah, jadi angkanya menggambarkan API.
  Setel USE_FASTHTTP=0 kalau ingin membandingkan langsung dengan hasil
  locustfile.py yang lama.

Tidak dijalankan langsung - win_run_test.py yang memanggilnya.
"""

import os
import random

from locust import between, task

MAX_CUST_ID = int(os.getenv("MAX_CUST_ID", "10000000"))
PAYLOAD = int(os.getenv("PAYLOAD", "10"))
PYGROUP_IDS = [int(x) for x in os.getenv("PYGROUP_IDS", "1,2,3").split(",")]
API_PORTS = [int(x) for x in os.getenv("API_PORTS", "8001").split(",")]
USE_FASTHTTP = os.getenv("USE_FASTHTTP", "1") == "1"

if USE_FASTHTTP:
    from locust import FastHttpUser as _Base
else:
    from locust import HttpUser as _Base


class PropensityUser(_Base):
    wait_time = between(float(os.getenv("THINK_MIN", "0.1")),
                        float(os.getenv("THINK_MAX", "0.5")))
    host = f"http://127.0.0.1:{API_PORTS[0]}"

    def __init__(self, environment):
        # Harus sebelum super(): klien dibangun di __init__ berdasarkan host,
        # jadi mengubahnya belakangan tidak akan memindahkan koneksi.
        self.host = f"http://127.0.0.1:{random.choice(API_PORTS)}"
        super().__init__(environment)

    @task
    def query(self):
        payload = {
            "cust_no": [f"{random.randint(1, MAX_CUST_ID):011d}"
                        for _ in range(PAYLOAD)],
            "pygroup_id": random.choice(PYGROUP_IDS),
        }
        with self.client.post("/propensity", json=payload,
                              name=f"/propensity [{PAYLOAD}]",
                              catch_response=True) as r:
            # 503 adalah pembuangan beban yang disengaja, bukan kerusakan.
            # Dilaporkan terpisah supaya "kelebihan beban" tidak tercampur
            # dengan "rusak".
            if r.status_code == 503:
                r.failure("shed: server at capacity")
            elif r.status_code != 200:
                r.failure(f"HTTP {r.status_code}")
