"""Container entry point for the ping-pong loader.

Builds the sample wide frame and loads it. Row count comes from ROWS so a
smoke run and a full-size run share one image:

    docker compose --profile loader run --rm -e ROWS=1000000 loader
"""

import logging
import os
from datetime import datetime

import numpy as np
import pandas as pd

from pingpong_loader import load_pyissue_pingpong, slot_status

logging.basicConfig(level=logging.INFO, format="%(asctime)s  %(message)s")

n = int(os.getenv("ROWS", "1000000"))
rng = np.random.default_rng(42)

# Plain str, not string[pyarrow]: pyarrow has no musl wheel. The loader logs a
# copy-on-write warning about the resulting object dtype and carries on.
df_wide = pd.DataFrame({
    "cust_no": [f"{i:011d}" for i in range(1, n + 1)],
    "AutomotiveLoan":    rng.random(n).astype("float32"),
    "AutomotiveLoanKKB": rng.random(n).astype("float32"),
    "AutomotiveLoanKSM": rng.random(n).astype("float32"),
})

result = load_pyissue_pingpong(
    df_wide,
    pyissue_name     = "nurture",
    posting_date_key = 2461245,
    last_update_dt   = datetime(2026, 3, 27, 15, 8, 12),
)

print("active slot :", result["active_slot"])
print("active table:", result["active_table"])
print("rows wide   :", f"{result['rows_wide']:,}")
print("rows long   :", f"{result['rows_long']:,}")
print("slot status :", slot_status(pyissue_name="nurture"))
