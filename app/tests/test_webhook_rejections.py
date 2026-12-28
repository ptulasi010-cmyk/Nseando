from __future__ import annotations

import hashlib
import hmac
import json
import os
import tempfile
import uuid
import time
import unittest

os.environ.setdefault("PAPER_ONLY", "true")
os.environ.setdefault("PAPER_WEBHOOK_SECRET", "test_webhook_secret_key_min_12_chars")
# Run against a throwaway database. The duplicate check is DB-backed, so a shared file made
# this test depend on whatever earlier runs had written (and let it fail on a second run).
_TMP_DB_DIR = tempfile.mkdtemp(prefix="node709_webhook_test_")
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(_TMP_DB_DIR, 'webhook_test.db')}"
# The lifecycle JSON store is separate from the database; without this the test writes
# app/data/lifecycle_state.json and leaves synthetic OPEN positions in the working tree.
os.environ["LIFECYCLE_STATE_PATH"] = os.path.join(_TMP_DB_DIR, "lifecycle_state.json")
os.environ["ULTIMATE_DB_PATH"] = os.path.join(_TMP_DB_DIR, "node709_ultimate.db")

try:
    from fastapi.testclient import TestClient
    import main as app_main

    FASTAPI_AVAILABLE = True
except ImportError:
    FASTAPI_AVAILABLE = False


def _reload_main():
    """Rebuild main from source.

    Other test modules import main under stubbed fastapi/pydantic; whichever of them runs
    last can leave a fake app object in sys.modules. Reloading here guarantees this module
    gets the real FastAPI app regardless of test order.
    """
    import importlib
    import main as _m

    return importlib.reload(_m)


@unittest.skipUnless(FASTAPI_AVAILABLE, "FastAPI TestClient not installed in this Python environment")
class WebhookRejectionGuardsTests(unittest.TestCase):
    def setUp(self) -> None:
        global app_main
        app_main = _reload_main()
        self.secret = os.environ["PAPER_WEBHOOK_SECRET"]
        # Each request gets its own timestamp: an identical body in the same second would
        # produce an identical signature and be rejected as a replay before the duplicate
        # check could answer 409.
        self._ts_offset = 0
        # trade_id is TRD-<first 10 chars of signal_id>, so ids must differ inside 10 chars,
        # and must be unique per run because the desk may share a database between runs.
        self._run = uuid.uuid4().hex[:4]
        self._dup_id = f"d{self._run}"
        app_main.desk = app_main.SmartPaperDesk()
        self.client = TestClient(app_main.app)

    def _payload(self, symbol: str, signal_id: str, entry: str = "1320.00", stop: str = "1302.00") -> dict:
        return {
            "signal_id": signal_id,
            "bucket": "INTRADAY",
            "strategy_id": "KULLAMAGI_ORB",
            "symbol": symbol,
            "side": "BUY",
            "entry_price": entry,
            "stop_price": stop,
            "atr_pct": "1.36",
            "india_vix": "14.00",
            "nifty_drawdown_pct": "0.20",
            "data_source": "TRADINGVIEW_PINESCRIPT_V6",
        }

    def _signed(self, payload: dict, secret: str | None = None) -> tuple[dict, bytes]:
        """Headers and body for a signed webhook call.

        The endpoint verifies an HMAC over b"<timestamp>." + raw_body, so the body is
        serialised here rather than by the client: httpx would re-encode it and the
        signature would not match.
        """
        raw = json.dumps(payload).encode("utf-8")
        use_secret = self.secret if secret is None else secret
        ts = str(int(time.time()) - self._ts_offset)
        self._ts_offset += 1
        sig = hmac.new(use_secret.encode("utf-8"), f"{ts}.".encode("utf-8") + raw, hashlib.sha256).hexdigest()
        return {
            "X-Webhook-Secret": use_secret,
            "X-Webhook-Signature": sig,
            "X-Webhook-Timestamp": ts,
        }, raw

    def _post_signed(self, payload: dict):
        headers, raw = self._signed(payload)
        return self.client.post(
            "/api/v5/webhooks/tradingview",
            headers={**headers, "Content-Type": "application/json"},
            content=raw,
        )

    def test_401_409_and_429_guards_via_fastapi_testclient(self) -> None:
        # 1) 401 Unauthorized when X-Webhook-Secret is missing or invalid
        r_missing = self.client.post(
            "/api/v5/webhooks/tradingview",
            json=self._payload("RELIANCE", "sig-unauth-1"),
        )
        self.assertEqual(r_missing.status_code, 401)
        self.assertEqual(r_missing.json()["detail"], "INVALID_WEBHOOK_SECRET")

        r_bad = self.client.post(
            "/api/v5/webhooks/tradingview",
            headers={"X-Webhook-Secret": "wrong-secret"},
            json=self._payload("RELIANCE", "sig-unauth-2"),
        )
        self.assertEqual(r_bad.status_code, 401)
        self.assertEqual(r_bad.json()["detail"], "INVALID_WEBHOOK_SECRET")

        # 1b) 401 when the secret is right but the request is not signed
        r_unsigned = self.client.post(
            "/api/v5/webhooks/tradingview",
            headers={"X-Webhook-Secret": self.secret},
            json=self._payload("RELIANCE", "sig-unauth-3"),
        )
        self.assertEqual(r_unsigned.status_code, 401)
        self.assertEqual(r_unsigned.json()["detail"], "MISSING_SIGNATURE")

        # 2) 200 OK on first valid signed webhook, then 409 Conflict on duplicate signal_id
        r_ok = self._post_signed(self._payload("RELIANCE", self._dup_id))
        self.assertEqual(r_ok.status_code, 200, r_ok.text)
        self.assertEqual(r_ok.json()["symbol"], "RELIANCE")

        r_dup = self._post_signed(self._payload("RELIANCE", self._dup_id))
        self.assertEqual(r_dup.status_code, 409, r_dup.text)
        self.assertEqual(r_dup.json()["detail"], "DUPLICATE_SIGNAL_BLOCKED")

        # 3) Fill remaining 4 intraday slots (total 5), then verify 6th signal returns 429
        extra_symbols = [
            ("INFY", "1500.00", "1485.00"),
            ("SUNPHARMA", "1600.00", "1580.00"),
            ("M&M", "2800.00", "2760.00"),
            ("ITCHOTELS", "185.00", "181.00"),
        ]
        for idx, (sym, px, sl) in enumerate(extra_symbols, start=2):
            resp = self._post_signed(self._payload(sym, f"q{idx}{self._run}", entry=px, stop=sl))
            self.assertEqual(resp.status_code, 200, resp.text)

        r_quota = self._post_signed(self._payload("HDFCBANK", f"q6{self._run}", entry="1700.00", stop="1680.00"))
        self.assertEqual(r_quota.status_code, 429, r_quota.text)
        self.assertEqual(r_quota.json()["detail"], "QUOTA_SECTOR_OR_RISK_GUARD_BLOCKED")


if __name__ == "__main__":
    unittest.main()
