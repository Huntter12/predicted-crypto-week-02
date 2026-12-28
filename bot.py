"""Arus Kripto Tenang — live bot for predicted-crypto-week-02.

Cross-sectional momentum across the listed crypto perpetuals, priced from
Kraken's public spot OHLC (no key). The race is scored by MPPM(gamma=10)
over UTC calendar-day splits, so the design goal is small, steady, banked
daily gains: gross exposure is capped near 30% of equity, each name near
6%, and a UTC day that has banked +0.20% (or peaked +0.10% and given back
40% of the peak) is flattened and halted. A -0.25% day is flattened too.

Runs as an idempotent stepper: one cycle per invocation (BOT_ONCE=1, the
default here). State (order counter, UTC-day anchor/peak/halt, hysteresis
memory) persists in BOT_STATE_PATH outside the repo. Every race order is
tagged mf1.<commit8>.<n> with a persisted monotonic counter. A lost order
response is verified by client_order_id lookup before any retry — an
order is never blindly resubmitted (the platform also treats
client_order_id as an idempotency key).

Environment: CT_API_KEY, RACE_COMMIT8, BOT_STATE_PATH, BOT_LOG_PATH.
Optional: PREDICTED_API_URL/CT_API_URL, DRY_RUN=1 (signals only).
Stdlib only. Never calls any venue API other than predicted.gg and the
Kraken public price API.
"""

from __future__ import annotations

import json
import math
import os
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")
BASE_URL = (os.environ.get("PREDICTED_API_URL") or
            os.environ.get("CT_API_URL") or "https://api.predicted.gg").rstrip("/")
DEADLINE = datetime(2027, 1, 4, 21, 54, tzinfo=timezone.utc)

# Listed perpetuals probed from GET /v1/instruments?asset_class=crypto on
# 2026-12-29: exactly these nine. qty_increment / min_qty from the same read.
UNIVERSE = {
    "BTC":  ("BTC-PERP.HYPERLIQUID", 0.00001),
    "ETH":  ("ETH-PERP.HYPERLIQUID", 0.0001),
    "SOL":  ("SOL-PERP.HYPERLIQUID", 0.01),
    "XRP":  ("XRP-PERP.HYPERLIQUID", 1.0),
    "DOGE": ("DOGE-PERP.HYPERLIQUID", 1.0),
    "AAVE": ("AAVE-PERP.HYPERLIQUID", 0.01),
    "HYPE": ("HYPE-PERP.HYPERLIQUID", 0.01),
    "NEAR": ("NEAR-PERP.HYPERLIQUID", 0.1),
    "ZEC":  ("ZEC-PERP.HYPERLIQUID", 0.01),
}

GROSS_CAP = 0.30          # of equity, all names together
NAME_CAP = 0.06           # of equity, single name
ORDER_CAP = 0.10          # single order, of equity (platform cap is 25%)
ENTER = 0.004             # |blended score| to open a new side
EXIT = 0.001              # |score| below this closes an open side (hysteresis)
REBALANCE = 0.008         # min |target-current| as equity fraction to trade
PROFIT_LOCK = 0.0020      # +0.20% UTC day -> flatten + halt
TRAIL_ARM = 0.0010        # day peak >= +0.10% arms the trailing bank
TRAIL_GIVEBACK = 0.40     # give back >=40% of peak -> flatten + halt
LOSS_HALT = -0.0025       # -0.25% UTC day -> flatten + halt


def http_json(method: str, url: str, api_key: str | None = None,
              payload: dict | None = None) -> tuple[int, dict]:
    """curl-to-file transport: urllib on this egress drops connections and
    truncates bodies; curl to a temp file is the reliable path."""
    with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as tf:
        out = tf.name
    cmd = ["curl", "-sS", "--max-time", "30", "-A", UA, "-X", method,
           url, "-o", out, "-w", "%{http_code}"]
    if api_key:
        cmd += ["-H", f"Authorization: Bearer {api_key}"]
    if payload is not None:
        cmd += ["-H", "Content-Type: application/json",
                "--data", json.dumps(payload)]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=40)
        code = int(proc.stdout.strip() or "0")
        body = Path(out).read_text(errors="replace")
        try:
            doc = json.loads(body) if body.strip() else {}
        except json.JSONDecodeError:
            doc = {"raw": body[:300]}
        return code, doc if isinstance(doc, dict) else {"items": doc}
    except Exception as exc:  # transport failure: caller decides
        return 0, {"error": str(exc)}
    finally:
        try:
            os.unlink(out)
        except OSError:
            pass


def kraken_closes(base: str) -> list[float]:
    """Hourly closes (oldest..newest) for BASE/USD from Kraken public OHLC."""
    url = f"https://api.kraken.com/0/public/OHLC?pair={base}/USD&interval=60"
    code, doc = http_json("GET", url)
    if code != 200 or not doc.get("result"):
        raise RuntimeError(f"kraken {base}: http {code} {doc.get('error')}")
    series = next(iter(doc["result"].values()))
    return [float(row[4]) for row in series]


def signal(closes: list[float]) -> dict:
    """Blended momentum score + trend + realized vol from hourly closes."""
    if len(closes) < 80:
        raise RuntimeError("not enough closes")
    last = closes[-1]
    r6 = last / closes[-7] - 1.0
    r24 = last / closes[-25] - 1.0
    r72 = last / closes[-73] - 1.0
    score = 0.40 * r6 + 0.35 * r24 + 0.25 * r72
    sma48 = sum(closes[-48:]) / 48.0
    trend = 1 if (r72 > 0 and last > sma48) else (-1 if (r72 < 0 and last < sma48) else 0)
    rets = [math.log(closes[i] / closes[i - 1]) for i in range(len(closes) - 72, len(closes))]
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / max(1, len(rets) - 1)
    daily_vol = math.sqrt(var) * math.sqrt(24.0)
    return {"price": last, "r6": r6, "r24": r24, "r72": r72,
            "score": score, "trend": trend, "daily_vol": daily_vol}


def load_state(path: Path) -> dict:
    if path.exists():
        try:
            return json.loads(path.read_text())
        except Exception:
            pass
    return {"counter": 0, "day": None, "day_start_equity": None,
            "day_peak_ret": 0.0, "halted_day": None, "active": {}}


def save_state(path: Path, state: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=1))
    tmp.replace(path)


class Bot:
    def __init__(self) -> None:
        self.api_key = os.environ["CT_API_KEY"]
        self.commit8 = os.environ["RACE_COMMIT8"].lower()
        assert len(self.commit8) == 8 and all(c in "0123456789abcdef" for c in self.commit8)
        self.state_path = Path(os.environ.get("BOT_STATE_PATH", "bot-state.json"))
        self.log_path = Path(os.environ.get("BOT_LOG_PATH", "bot.log"))
        self.dry = os.environ.get("DRY_RUN") == "1"
        self.state = load_state(self.state_path)

    def log(self, msg: str) -> None:
        line = f"[{datetime.now(timezone.utc).isoformat()}] {msg}"
        print(line, flush=True)
        try:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            with self.log_path.open("a") as fh:
                fh.write(line + "\n")
        except OSError:
            pass

    def api(self, method: str, path: str, payload: dict | None = None) -> tuple[int, dict]:
        return http_json(method, BASE_URL + path, self.api_key, payload)

    def place(self, symbol: str, side: str, qty: float, increment: float) -> dict:
        """One tagged market order; verify-by-id on any ambiguous outcome."""
        steps = math.floor(qty / increment + 1e-9)
        if steps < 1:
            return {"skipped": "below_increment"}
        qty_text = f"{steps * increment:.8f}".rstrip("0").rstrip(".")
        self.state["counter"] += 1
        n = self.state["counter"]
        save_state(self.state_path, self.state)  # counter durable before send
        client_id = f"mf1.{self.commit8}.{n}"
        body = {"client_order_id": client_id, "symbol": symbol,
                "asset_class": "crypto", "side": side, "type": "market",
                "qty": qty_text, "time_in_force": "gtc"}
        if self.dry:
            self.log(f"DRY {side} {qty_text} {symbol} id={client_id}")
            return {"dry": True, "client_order_id": client_id}
        code, doc = self.api("POST", "/v1/orders", body)
        if code in (200, 201, 202) and isinstance(doc.get("order"), dict):
            order = doc["order"]
            self.log(f"{side} {qty_text} {symbol} id={client_id} "
                     f"status={order.get('status')} filled={order.get('filled_qty')} "
                     f"avg={order.get('avg_fill_price')} fees={order.get('fees')}")
            return {"ok": True, "client_order_id": client_id, "order": order}
        # Ambiguous or refused: look the order up by its idempotency id
        # before doing anything else. Never blind-resubmit.
        time.sleep(2)
        vcode, vdoc = self.api("GET", f"/v1/orders?client_order_id={client_id}")
        items = vdoc.get("items") or []
        if items:
            self.log(f"{side} {qty_text} {symbol} id={client_id} recovered "
                     f"status={items[0].get('status')} filled={items[0].get('filled_qty')}")
            return {"ok": True, "recovered": True, "client_order_id": client_id,
                    "order": items[0]}
        self.log(f"REFUSED {side} {qty_text} {symbol} id={client_id} "
                 f"http={code} verify_http={vcode} "
                 f"reason={json.dumps(doc)[:220]}")
        return {"ok": False, "client_order_id": client_id, "http": code, "doc": doc}

    def flatten(self, positions: dict, why: str) -> None:
        for symbol, pos in sorted(positions.items()):
            qty = float(pos.get("qty") or 0.0)
            if qty == 0.0:
                continue
            base = symbol.split("-")[0]
            increment = UNIVERSE.get(base, (symbol, 0.00000001))[1]
            side = "sell" if qty > 0 else "buy"
            self.log(f"flatten {symbol} qty={qty} ({why})")
            self.place(symbol, side, abs(qty), increment)
        self.state["active"] = {}

    def cycle(self) -> dict:
        now = datetime.now(timezone.utc)
        code, account = self.api("GET", "/v1/account")
        if code != 200:
            raise RuntimeError(f"account http {code}: {str(account)[:200]}")
        equity = float(account["equity"])
        code, pos_doc = self.api("GET", "/v1/positions")
        if code != 200:
            raise RuntimeError(f"positions http {code}")
        positions = {p["symbol"]: p for p in pos_doc.get("items", [])}

        day = now.strftime("%Y-%m-%d")
        if self.state.get("day") != day:
            self.state.update(day=day, day_start_equity=equity,
                              day_peak_ret=0.0, halted_day=None)
            self.log(f"new UTC day {day} anchor equity={equity:.2f}")
        start = float(self.state["day_start_equity"] or equity)
        day_ret = equity / start - 1.0 if start > 0 else 0.0
        self.state["day_peak_ret"] = max(float(self.state.get("day_peak_ret") or 0.0), day_ret)
        peak = float(self.state["day_peak_ret"])
        self.log(f"cycle equity={equity:.2f} day_ret={day_ret:+.4%} peak={peak:+.4%} "
                 f"positions={len(positions)} counter={self.state['counter']}")

        # Deadline safety: flatten inside the final 30 minutes, then stop.
        if now >= DEADLINE.replace(minute=24):  # final 30m and beyond
            if positions:
                self.flatten(positions, "deadline")
            save_state(self.state_path, self.state)
            return {"equity": equity, "action": "deadline_flat"}

        # UTC-day risk governor.
        halt_reason = None
        if day_ret >= PROFIT_LOCK:
            halt_reason = f"profit_lock {day_ret:+.4%}"
        elif peak >= TRAIL_ARM and day_ret <= peak * (1.0 - TRAIL_GIVEBACK):
            halt_reason = f"trailing_bank peak={peak:+.4%} now={day_ret:+.4%}"
        elif day_ret <= LOSS_HALT:
            halt_reason = f"loss_halt {day_ret:+.4%}"
        if halt_reason and self.state.get("halted_day") != day:
            self.flatten(positions, halt_reason)
            self.state["halted_day"] = day
            self.log(f"HALT {day}: {halt_reason}")
        if self.state.get("halted_day") == day:
            save_state(self.state_path, self.state)
            return {"equity": equity, "action": "halted", "day_ret": day_ret}

        # Signals.
        sigs: dict[str, dict] = {}
        for base in UNIVERSE:
            try:
                sigs[base] = signal(kraken_closes(base))
            except Exception as exc:
                self.log(f"signal {base} failed: {exc}")
        if len(sigs) < 6:
            save_state(self.state_path, self.state)
            return {"equity": equity, "action": "no_signals", "n": len(sigs)}
        ranked = sorted(sigs, key=lambda b: sigs[b]["score"], reverse=True)
        tercile = max(1, len(ranked) // 3)
        top, bottom = set(ranked[:tercile]), set(ranked[-tercile:])
        active: dict[str, int] = dict(self.state.get("active") or {})

        targets: dict[str, float] = {}  # base -> signed notional
        for base, s in sigs.items():
            side = 0
            if base in top and s["score"] > ENTER and s["trend"] > 0:
                side = 1
            elif base in bottom and s["score"] < -ENTER and s["trend"] < 0:
                side = -1
            elif active.get(base) == 1 and s["score"] > EXIT and s["trend"] >= 0 \
                    and base not in bottom:
                side = 1  # hysteresis: hold a working long through noise
            elif active.get(base) == -1 and s["score"] < -EXIT and s["trend"] <= 0 \
                    and base not in top:
                side = -1
            if side == 0:
                targets[base] = 0.0
                continue
            vol_factor = min(1.3, max(0.5, 0.03 / max(s["daily_vol"], 1e-6)))
            strength = 0.5 + 0.5 * min(1.0, abs(s["score"]) / 0.012)
            frac = min(NAME_CAP, 0.05 * vol_factor * strength)
            targets[base] = side * frac * equity
            active[base] = side
        for base in list(active):
            if targets.get(base, 0.0) == 0.0:
                del active[base]
        gross = sum(abs(v) for v in targets.values())
        if gross > GROSS_CAP * equity:
            scale = GROSS_CAP * equity / gross
            targets = {b: v * scale for b, v in targets.items()}
        self.log("signals " + " ".join(
            f"{b}:{sigs[b]['score']:+.3%}/t{sigs[b]['trend']:+d}/v{sigs[b]['daily_vol']:.1%}"
            f"->${targets.get(b, 0.0):,.0f}" for b in ranked))

        # Rebalance toward targets.
        placed = 0
        for base in ranked:
            symbol, increment = UNIVERSE[base]
            pos = positions.get(symbol, {})
            cur_qty = float(pos.get("qty") or 0.0)
            mark = float(pos.get("mark_price") or sigs[base]["price"])
            current = cur_qty * mark
            target = targets.get(base, 0.0)
            delta = target - current
            flip = (current > 0) != (target > 0) and current != 0 and target != 0
            if abs(delta) < REBALANCE * equity and not flip:
                continue
            if abs(delta) > ORDER_CAP * equity:
                delta = math.copysign(ORDER_CAP * equity, delta)
            price = sigs[base]["price"]
            qty = abs(delta) / price
            # Closing fully: send the exact held quantity.
            if target == 0.0 and cur_qty != 0.0:
                qty = abs(cur_qty)
            side = "buy" if delta > 0 else "sell"
            res = self.place(symbol, side, qty, increment)
            if res.get("ok") or res.get("dry"):
                placed += 1
        self.state["active"] = active
        save_state(self.state_path, self.state)
        return {"equity": equity, "action": "traded", "placed": placed,
                "day_ret": day_ret, "gross_target": gross}


def main() -> int:
    bot = Bot()
    try:
        result = bot.cycle()
        bot.log(f"result {json.dumps(result)}")
        return 0
    except Exception as exc:
        bot.log(f"cycle error: {exc}")
        save_state(bot.state_path, bot.state)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
