"""Data sources. The gate only ever needs read access: a market, its event and series,
the account balance, open positions and resting orders. Payloads use Kalshi's v2 shapes.

MockBroker    reads a JSON snapshot file. Used by the tests and the dry-run examples.
CommandBroker shells out to a command YOU provide that performs an authenticated GET
              and prints the JSON body: `<get_command> /trade-api/v2/markets/TICKER`.
              The gate never sees or stores credentials.
"""
from __future__ import annotations

import json
import shlex
import subprocess
import time
from datetime import datetime
from typing import Optional


class BrokerError(RuntimeError):
    pass


class Broker:
    def now(self) -> Optional[datetime]:
        return None  # None = use the wall clock

    def get(self, path: str, need: Optional[str] = None) -> dict:
        raise NotImplementedError

    # Convenience wrappers (override in mocks)
    def market(self, ticker):
        return self.get(f"/trade-api/v2/markets/{ticker}", "market").get("market")

    def event(self, event_ticker):
        return self.get(f"/trade-api/v2/events/{event_ticker}", "event").get("event", {})

    def series(self, series_ticker):
        return self.get(f"/trade-api/v2/series/{series_ticker}", "series").get("series", {})

    def balance(self):
        return self.get("/trade-api/v2/portfolio/balance", "balance")

    def positions(self):
        return self.get("/trade-api/v2/portfolio/positions?limit=1000&count_filter=position", "market_positions")

    def resting_orders(self):
        return self.get("/trade-api/v2/portfolio/orders?status=resting&limit=1000", "orders")


class CommandBroker(Broker):
    def __init__(self, get_command: str, tries: int = 4):
        if not get_command:
            raise BrokerError("source=command needs get_command (TRADE_GATE_GET_CMD)")
        self.cmd = shlex.split(get_command)
        self.tries = tries

    def get(self, path, need=None):
        last = ""
        for i in range(self.tries):
            out = subprocess.run(self.cmd + [path], capture_output=True, text=True, timeout=30)
            last = out.stdout
            try:
                d = json.loads(out.stdout)
                if isinstance(d, dict) and (need is None or need in d):
                    return d
            except ValueError:
                pass
            time.sleep(1.5 * (i + 1))
        raise BrokerError(f"bad reply from {path.split('?')[0]} after {self.tries} tries: {last[:160]!r}")


class MockBroker(Broker):
    """Snapshot shape:
    {"as_of": ISO time (optional), "balance": {"balance": cents, "portfolio_value": cents},
     "markets": {ticker: market}, "events": {event_ticker: event}, "series": {series_ticker: series},
     "positions": [market_position...], "resting_orders": [order...]}"""

    def __init__(self, snapshot: dict):
        self.s = snapshot

    @classmethod
    def from_file(cls, path):
        with open(path) as fh:
            return cls(json.load(fh))

    def now(self):
        a = self.s.get("as_of")
        return datetime.fromisoformat(a.replace("Z", "+00:00")) if a else None

    def market(self, ticker):
        m = self.s.get("markets", {}).get(ticker)
        if not m:
            raise BrokerError(f"market {ticker} not in snapshot")
        return m

    def event(self, event_ticker):
        return self.s.get("events", {}).get(event_ticker, {})

    def series(self, series_ticker):
        return self.s.get("series", {}).get(series_ticker, {})

    def balance(self):
        return self.s["balance"]

    def positions(self):
        return {"market_positions": self.s.get("positions", [])}

    def resting_orders(self):
        return {"orders": self.s.get("resting_orders", [])}


def make_broker(cfg) -> Broker:
    if cfg.source == "mock":
        return MockBroker.from_file(cfg.snapshot_path)
    if cfg.source == "command":
        return CommandBroker(cfg.get_command)
    raise BrokerError(f"unknown source {cfg.source!r} (use 'mock' or 'command')")
