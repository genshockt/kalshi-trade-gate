"""Command line: validate one order, optionally place it through YOUR order command if (and only if) it passes.

Exit codes: 0 approved (placed unless --check-only/--paper/execution disabled), 2 rejected, 3 data error.
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import secrets
import shlex
import subprocess
import sys
import time
from datetime import datetime, timezone

from . import checks, drawdown
from .broker import BrokerError, make_broker
from .config import Config, load_config, load_rules


def _load_json(path, default):
    try:
        with open(path) as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def _log(cfg: Config, rec: dict):
    os.makedirs(cfg.state_dir, exist_ok=True)
    rec = dict(rec, ts=datetime.now(timezone.utc).isoformat(timespec="seconds"))
    rec.pop("_drawdown_new_state", None)
    with open(os.path.join(cfg.state_dir, "gate.log"), "a") as fh:
        fh.write(json.dumps(rec) + "\n")


def build_parser():
    ap = argparse.ArgumentParser(description="Pre-trade safety gate for automated prediction-market orders")
    ap.add_argument("--ticker")
    ap.add_argument("--side", choices=["yes", "no"])
    ap.add_argument("--count", type=int)
    ap.add_argument("--price", type=int, help="limit price in cents for the side you buy")
    ap.add_argument("--expire", type=int, help="unix seconds; makes the order post-only + auto-expiring")
    ap.add_argument("--type", choices=list(checks.ORDER_TYPES), default="normal")
    ap.add_argument("--win-chance", type=float, help="0-1 (or 0-100)")
    ap.add_argument("--score", type=float, help="0-10")
    ap.add_argument("--evidence", default="", help="what backs the win chance (official data, cited source)")
    ap.add_argument("--approval-id", default="", help="id of a human-recorded approval in <state>/approvals.json")
    ap.add_argument("--check-only", action="store_true", help="validate, never place")
    ap.add_argument("--paper", action="store_true", help="hypothetical run for paper-only markets; never places")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--config")
    ap.add_argument("--drawdown-status", action="store_true")
    ap.add_argument("--reset-drawdown-pause", action="store_true")
    ap.add_argument("--human-reviewed", action="store_true", help="required with --reset-drawdown-pause")
    return ap


def _drawdown_cli(a, cfg, rules, broker) -> int:
    bal = broker.balance()
    acct = bal["balance"] / 100 + bal.get("portfolio_value", 0) / 100
    dep = drawdown.read_net_deposits(cfg.state_dir)
    if a.reset_drawdown_pause:
        if not a.human_reviewed:
            print("refusing: --reset-drawdown-pause needs --human-reviewed (a person must look at the account first)", file=sys.stderr)
            return 2
        st = drawdown.reset(cfg.state_dir, acct, dep, broker.now())
        print(json.dumps(st, indent=1) if a.json else f"drawdown pause cleared; peak rebased to ${acct:.2f}")
        return 0
    dd = rules.get("drawdown") or {}
    res = drawdown.evaluate(acct, dep, drawdown.load_state(cfg.state_dir), dd.get("limit_frac", 0.15), dd.get("enabled", True), broker.now())
    res.pop("new_state")
    print(json.dumps(res, indent=1) if a.json else
          f"drawdown {res['drawdown_pct']*100:.2f}% below peak ${res['peak_value']} -> {'PAUSED' if res['paused'] else 'ok'}")
    return 0


def main(argv=None) -> int:
    a = build_parser().parse_args(sys.argv[1:] if argv is None else argv)
    cfg = load_config(a.config)
    rules = load_rules(cfg.rules_path)
    os.makedirs(cfg.state_dir, exist_ok=True)
    with open(os.path.join(cfg.state_dir, "order.lock"), "a") as lockfile:
        fcntl.flock(lockfile, fcntl.LOCK_EX)  # serialize snapshot -> validation -> placement
        return _run(a, cfg, rules)


def _run(a, cfg, rules) -> int:
    try:
        broker = make_broker(cfg)
    except BrokerError as e:
        print(f"GATE ERROR: {e}", file=sys.stderr)
        return 3
    if a.drawdown_status or a.reset_drawdown_pause:
        try:
            return _drawdown_cli(a, cfg, rules, broker)
        except Exception as e:  # noqa: BLE001
            print(f"GATE ERROR: {e}", file=sys.stderr)
            return 3
    missing = [k for k in ("ticker", "side", "count", "price") if getattr(a, k) is None]
    if missing:
        print("missing required: " + ", ".join("--" + m for m in missing), file=sys.stderr)
        return 3

    order = checks.Order(a.ticker, a.side, a.count, a.price, a.type, a.expire, a.win_chance, a.score,
                         a.evidence, a.approval_id, a.paper)
    try:
        mk = broker.market(a.ticker)
        if not mk:
            raise BrokerError("market not found")
        ev = broker.event(mk["event_ticker"])
        se = broker.series(ev.get("series_ticker", "")) if ev.get("series_ticker") else {}
        bal = broker.balance()
        pos = broker.positions()
        rest = broker.resting_orders()
        if pos.get("cursor") or rest.get("cursor"):
            raise BrokerError("portfolio pagination required; refusing an incomplete exposure snapshot")
    except Exception as e:  # noqa: BLE001
        print(f"GATE ERROR: could not load live data: {e}", file=sys.stderr)
        _log(cfg, {"decision": "ERROR", "ticker": a.ticker, "error": str(e)})
        return 3

    ledger_path = os.path.join(cfg.state_dir, "ledger.json")
    snap = checks.Snapshot(
        market=mk, event=ev, series=se, balance=bal, positions=pos.get("market_positions", []),
        resting=rest.get("orders", []), ledger=_load_json(ledger_path, {"orders": []}),
        drawdown_state=drawdown.load_state(cfg.state_dir), net_deposits=drawdown.read_net_deposits(cfg.state_dir),
        approvals=_load_json(os.path.join(cfg.state_dir, "approvals.json"), {}),
    )
    now = broker.now() or datetime.now(timezone.utc)
    rec = checks.evaluate(order, snap, rules, now)
    new_dd = rec.get("_drawdown_new_state")
    if new_dd is not None and cfg.source != "mock":
        drawdown.save_state(cfg.state_dir, new_dd)  # keep the high-water mark current on live runs

    reasons = rec["reasons"]
    place = not reasons and not a.check_only and not a.paper
    if place and not rules.get("execution_enabled", False):
        reasons.append("execution disabled in rules.json (execution_enabled=false); --check-only validates normally")
        rec["decision"] = "REJECT"
        place = False
    if place and not cfg.order_command:
        reasons.append("no order_command configured (TRADE_GATE_ORDER_CMD)")
        rec["decision"] = "REJECT"
        place = False
    if not reasons and not place:
        rec["decision"] = "APPROVE_CHECK_ONLY"

    if place:
        nonce = secrets.token_hex(16)
        args = [a.ticker, a.side, str(a.count), str(a.price)] + ([str(a.expire)] if a.expire else [])
        digest = hashlib.sha256(("|".join(args) + "|" + nonce).encode()).hexdigest()
        pass_file = os.path.join(cfg.state_dir, ".gate_pass")  # one-time pass your order command can verify
        with open(pass_file, "w") as fh:
            fh.write(f"{digest} {int(time.time()) + 60}\n")
        os.chmod(pass_file, 0o600)
        r = subprocess.run(shlex.split(cfg.order_command) + args, capture_output=True, text=True,
                           env=dict(os.environ, TRADE_GATE_PASS=nonce), timeout=60)
        rec["placed"] = r.returncode == 0
        rec["order_output"] = r.stdout.strip()[-300:]
        if not rec["placed"]:
            rec["decision"] = "APPROVED_BUT_ORDER_FAILED"
        ledger = snap.ledger
        ledger.setdefault("orders", []).append({
            "ts": now.isoformat(timespec="seconds"), "ticker": a.ticker, "side": a.side, "count": a.count,
            "price": a.price, "type": a.type, "max_cost": rec["max_cost"], "placed": rec["placed"]})
        with open(ledger_path, "w") as fh:
            json.dump(ledger, fh, indent=1)
    _log(cfg, rec)

    if a.json:
        out = {k: v for k, v in rec.items() if k != "_drawdown_new_state"}
        print(json.dumps(out, indent=1, default=str))
    else:
        print(f"GATE {rec['decision']}: {a.type} buy {a.side.upper()} {a.count} x {a.ticker} @ {a.price}c "
              f"(max ${rec['max_cost']:.2f}; cash ${rec['cash']:.2f}, account ${rec['account_value']:.2f})")
        for r_ in reasons:
            print("  REJECT:", r_)
        for o_ in rec["overridden_by_approval"]:
            print("  overridden by approval:", o_)
        for n_ in rec["notes"]:
            print("  note:", n_)
    return 2 if reasons else (4 if rec["decision"] == "APPROVED_BUT_ORDER_FAILED" else 0)
