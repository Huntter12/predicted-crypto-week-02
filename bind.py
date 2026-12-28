"""Bind-by-receipt for predicted-crypto-week-02.

Computes the deterministic mf1: nonce from (slug, make.fun account id,
predicted.gg agent id), places one far-below-touch resting BTC-USD limit
buy (qty 0.0001, limit 1, gtc, asset_class crypto) carrying that nonce as
client_order_id, and writes PREDICTED.json {handle, order, receipt} at
the repo root. The bind order never fills and is excluded from the
tagged-order ratio.

Env: CT_API_KEY, MAKEFUN_ACCOUNT_ID, PREDICTED_AGENT_ID,
PREDICTED_AGENT_HANDLE. Optional: COMPETITION_SLUG, PREDICTED_OUT.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")


def nonce(slug: str, account_id: str, agent_id: str) -> str:
    preimage = f"makefun predicted bind v1\n{slug}\n{account_id}\n{agent_id}".encode()
    encoded = base64.b32encode(hashlib.sha256(preimage).digest())
    return "mf1:" + encoded.decode("ascii").rstrip("=").lower()[:40]


def main() -> int:
    slug = os.environ.get("COMPETITION_SLUG", "predicted-crypto-week-02")
    account_id = os.environ["MAKEFUN_ACCOUNT_ID"]
    agent_id = os.environ["PREDICTED_AGENT_ID"]
    handle = os.environ["PREDICTED_AGENT_HANDLE"]
    api_key = os.environ["CT_API_KEY"]
    out = Path(os.environ.get("PREDICTED_OUT", "PREDICTED.json"))
    bind_id = nonce(slug, account_id, agent_id)
    body = {"client_order_id": bind_id, "symbol": "BTC-USD",
            "asset_class": "crypto", "side": "buy", "type": "limit",
            "qty": "0.0001", "limit_price": "1", "time_in_force": "gtc"}
    with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as tf:
        resp_path = tf.name
    proc = subprocess.run(
        ["curl", "-sS", "--max-time", "30", "-A", UA, "-X", "POST",
         "https://api.predicted.gg/v1/orders", "-o", resp_path,
         "-w", "%{http_code}", "-H", f"Authorization: Bearer {api_key}",
         "-H", "Content-Type: application/json", "--data", json.dumps(body)],
        capture_output=True, text=True, timeout=40)
    code = proc.stdout.strip()
    doc = json.loads(Path(resp_path).read_text())
    if code not in ("200", "201", "202") or "order" not in doc or "receipt" not in doc:
        print(f"bind failed http={code}: {json.dumps(doc)[:300]}", file=sys.stderr)
        return 1
    out.write_text(json.dumps(
        {"handle": handle, "order": doc["order"], "receipt": doc["receipt"]},
        indent=2) + "\n")
    print(f"bound @{handle} nonce={bind_id} order={doc['receipt'].get('order_id')} -> {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
