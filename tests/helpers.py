"""Shared test helpers: load the synthetic snapshot and run the gate against it."""
import copy
import json
import os
import sys
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from trade_gate import checks  # noqa: E402



def _load(*parts):
    with open(os.path.join(ROOT, *parts)) as fh:
        return json.load(fh)


RULES = _load("rules.json")
SNAPSHOT = _load("examples", "snapshot.json")
NOW = datetime(2026, 12, 9, 15, 0, tzinfo=timezone.utc)  # Wed 10:00 AM New York time
EXPIRE_BEFORE_CLOSE = int(datetime(2026, 12, 9, 18, 0, tzinfo=timezone.utc).timestamp())


def rules(**overrides):
    r = copy.deepcopy(RULES)
    for k, v in overrides.items():
        r[k] = v
    return r


def snap(ticker, **kw):
    s = copy.deepcopy(SNAPSHOT)
    mk = s["markets"][ticker]
    ev = s["events"][mk["event_ticker"]]
    se = s["series"].get(ev["series_ticker"], {})
    return checks.Snapshot(
        market=mk, event=ev, series=se, balance=kw.pop("balance", s["balance"]),
        positions=kw.pop("positions", s["positions"]), resting=kw.pop("resting", s["resting_orders"]), **kw)


def run(ticker, side="yes", count=10, price=82, otype="normal", win=0.95, score=9.0, expire=None,
        rules_=None, now=NOW, **kw):
    order_kw = {k: kw.pop(k) for k in ("approval_id", "paper") if k in kw}
    order = checks.Order(ticker, side, count, price, otype, expire, win, score, "official data (test)", **order_kw)
    return checks.evaluate(order, snap(ticker, **kw), rules_ or RULES, now)


def has(result, text):
    return any(text in r for r in result["reasons"])
