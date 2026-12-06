"""The checks. `evaluate()` takes an order plus a snapshot of the account and market and returns
a decision. It places nothing and (apart from the optional drawdown state write done by the caller)
has no side effects, so every rule is unit-testable with mock data.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Optional
from zoneinfo import ZoneInfo

from . import drawdown, fees

ORDER_TYPES = ("normal", "locked", "learning")


@dataclass
class Order:
    ticker: str
    side: str                       # "yes" | "no"
    count: int
    price: int                      # limit price in cents for the side being bought
    type: str = "normal"
    expire: Optional[int] = None    # unix seconds; makes the order post-only + auto-expiring
    win_chance: Optional[float] = None
    score: Optional[float] = None
    evidence: str = ""
    approval_id: str = ""
    paper: bool = False


@dataclass
class Snapshot:
    market: dict
    event: dict
    series: dict
    balance: dict
    positions: list
    resting: list
    ledger: dict = field(default_factory=lambda: {"orders": []})
    drawdown_state: dict = field(default_factory=dict)
    net_deposits: Optional[float] = None
    approvals: dict = field(default_factory=dict)


def fnum(x, d=0.0):
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def parse_ts(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00")) if s else None


# ---------------------------------------------------------------- quake rule

def is_quake_series(rules, ticker, series_ticker=""):
    cfg = rules["global"].get("same_day_quake") or {}
    ticker, series_ticker = (ticker or "").upper(), (series_ticker or "").upper()
    for pre in cfg.get("series_prefixes") or []:
        pre = (pre or "").upper()
        if pre and (ticker.startswith(pre) or series_ticker.startswith(pre)):
            return True
    rx = cfg.get("series_regex") or ""
    return bool(rx and (re.search(rx, ticker, re.I) or re.search(rx, series_ticker, re.I)))


def same_day_quake_reason(rules, ticker, series_ticker, close_dt, would_cross, expire, now, enabled=None):
    """Reject resting / post-only buys on a quake market that closes today (local day). Pure function.

    A limit that crosses the book and has no expiry (fill now or cancel) is allowed. Missing close
    time is treated as same-day (fail closed)."""
    cfg = rules["global"].get("same_day_quake") or {}
    if enabled is None:
        enabled = cfg.get("enabled", True)
    if not enabled or not is_quake_series(rules, ticker, series_ticker):
        return None
    tz = ZoneInfo(rules["global"].get("timezone", "UTC"))
    if close_dt is None:
        close_note = "close time missing; treated as same-day (fail closed)"
    elif close_dt.astimezone(tz).date() == now.astimezone(tz).date():
        close_note = f"closes {close_dt.astimezone(tz):%b %d %I:%M %p} (same local day)"
    else:
        return None
    if would_cross and expire is None:
        return None
    kind = "post-only" if would_cross else "resting"
    return (f"same-day quake market ({ticker}): no {kind} orders; {close_note}. Buy only right after a fresh "
            "official-feed check, as a limit that fills now or is cancelled (hard rule, not overridable)")


# ---------------------------------------------------------------- helpers

def group_key(rules, ticker, event_ticker):
    for p in rules["correlated_groups"]["patterns"]:
        m = re.match(p["regex"], ticker)
        if m:
            return f'{p["label"]}:{m.group("key")}'
    return f"event:{event_ticker}"


def week_start(now, tz):
    t = now.astimezone(tz)
    d = t - timedelta(days=t.weekday())
    return d.replace(hour=0, minute=0, second=0, microsecond=0)


def learning_used(rules, ledger, account_value, now):
    lr = rules["types"]["learning"]
    tz = ZoneInfo(rules["global"].get("timezone", "UTC"))
    ws = week_start(now, tz)
    used = sum(o.get("max_cost", 0) for o in ledger.get("orders", [])
               if o.get("type") == "learning" and o.get("placed") and datetime.fromisoformat(o["ts"]) >= ws)
    return used, lr["weekly_budget_usd"]


def _approval_matches(snap, order, now):
    a = snap.approvals.get(order.approval_id) or {}
    return (a.get("ticker") == order.ticker and a.get("side") == order.side and a.get("count") == order.count
            and a.get("price") == order.price and bool(a.get("source"))
            and (parse_ts(a.get("expires_at")) or now) > now)


# ---------------------------------------------------------------- main entry

def evaluate(order: Order, snap: Snapshot, rules: dict, now: Optional[datetime] = None) -> dict:
    now = now or datetime.now(timezone.utc)
    G = rules["global"]
    tz = ZoneInfo(G.get("timezone", "UTC"))
    a = order
    reasons, notes, overridden = [], [], []

    if a.win_chance is not None and a.win_chance > 1:
        a.win_chance /= 100.0

    approved = _approval_matches(snap, a, now)
    if a.approval_id and not approved:
        reasons.append("approval id not found / expired / does not match this exact order")

    def soft(msg):
        (overridden if approved else reasons).append(msg)

    if a.type not in rules["types"]:
        return _result("REJECT", a, [f"unknown order type {a.type!r}"], notes, overridden, 0.0, 0.0, 0.0, None)
    t = rules["types"][a.type]

    # ---- basic shape (HARD)
    if a.side not in ("yes", "no"):
        reasons.append("side must be yes or no")
    if a.win_chance is not None and (not math.isfinite(a.win_chance) or not 0 <= a.win_chance <= 1):
        reasons.append("win chance must be finite and in [0,1]")
    if a.score is not None and (not math.isfinite(a.score) or not 0 <= a.score <= 10):
        reasons.append("score must be finite and in [0,10]")
    if G.get("limit_orders_only", True) and not (isinstance(a.price, int) and 1 <= a.price <= 99):
        reasons.append(f"price {a.price}c must be an integer 1-99 (limit orders only)")
    if a.count < 1:
        reasons.append("count must be >= 1")
    if a.win_chance is None or a.score is None:
        reasons.append("--win-chance and --score are required")
    if not a.evidence.strip():
        reasons.append("--evidence is required (official data or a cited source; never model opinion alone)")
    if reasons and not (isinstance(a.price, int) and 1 <= a.price <= 99 and a.count >= 1):
        return _result("REJECT", a, reasons, notes, overridden, 0.0, 0.0, 0.0, None)

    mk, ev, se = snap.market, snap.event, snap.series
    cash = snap.balance["balance"] / 100
    acct = cash + snap.balance.get("portfolio_value", 0) / 100
    basis = lambda b: cash if b == "cash" else acct

    # ---- paper-only series (HARD)
    po = G.get("paper_only") or {}
    series_t = (se.get("ticker") or ev.get("series_ticker") or "").upper()
    if po.get("enabled") and any(a.ticker.upper().startswith(p.upper()) or series_t.startswith(p.upper())
                                 for p in po.get("series_prefixes", [])):
        if a.paper:
            notes.append("paper-only market: checks run as a hypothetical, nothing will be placed")
        else:
            reasons.append("paper-only market: live orders are not allowed here (use --paper to simulate)")

    # ---- drawdown pause (HARD); evaluated on every call so the peak keeps tracking
    dd = rules.get("drawdown") or {}
    dd_res = drawdown.evaluate(acct, snap.net_deposits, snap.drawdown_state, dd.get("limit_frac", 0.15),
                               dd.get("enabled", True), now)
    notes.append(f"drawdown {dd_res['drawdown_pct']*100:.2f}% below peak ({'PAUSED' if dd_res['paused'] else 'ok'}, "
                 f"limit {dd_res['limit_frac']*100:.0f}%)")

    # ---- blocked categories / keywords (HARD)
    cats = {ev.get("category", ""), se.get("category", "")} | set(se.get("categories", []) or [])
    blocked = [c for c in cats if c in G.get("blocked_categories", [])]
    title = " ".join([mk.get("title", ""), ev.get("title", ""), ev.get("sub_title", ""), se.get("title", "")]).lower()
    kw = [k for k in G.get("blocked_title_keywords", []) if re.search(r"\b" + re.escape(k) + r"\b", title)]
    if blocked:
        reasons.append(f"blocked category {blocked} (not overridable)")
    elif kw:
        reasons.append(f"blocked title keyword {kw} (not overridable)")
    if (G.get("blocked_categories") or G.get("blocked_title_keywords")) and not (ev.get("category") and se.get("category")):
        reasons.append("missing event/series category; cannot confirm the market is allowed (fail closed)")

    # ---- status / timing
    if mk.get("status") not in ("active", "open"):
        reasons.append(f"market status is {mk.get('status')}, not open")
    settle = (parse_ts(mk.get(G.get("settle_time_field", "close_time"))) or parse_ts(mk.get("latest_expiration_time"))
              or parse_ts(mk.get("expiration_time")))
    if not settle:
        reasons.append("no authoritative settlement/expiration time in market data")
    close = parse_ts(mk.get("close_time"))
    hrs = (settle - now).total_seconds() / 3600 if settle else 1e9
    notes.append(f"settles {settle.astimezone(tz):%a %b %d %I:%M %p} ({hrs:.1f} h away)" if settle else "no settle time")

    # ---- resting / expiry
    ya, yb = fnum(mk.get("yes_ask_dollars")), fnum(mk.get("yes_bid_dollars"))
    side_ask = ya if a.side == "yes" else (1 - yb if yb > 0 else 1.0)
    side_ask_c = round(side_ask * 100)
    would_cross = a.price >= side_ask_c and side_ask_c > 0
    post_only = a.expire is not None
    if post_only and would_cross:
        notes.append(f"post-only at {a.price}c would cross the ask {side_ask_c}c; the venue will likely reject it")
    if not would_cross and G.get("require_expiry_if_resting", True) and a.expire is None:
        reasons.append(f"bid {a.price}c is below the {a.side} ask {side_ask_c}c so it would rest; resting bids need an expiry")
    if a.expire is not None:
        exp_dt = datetime.fromtimestamp(a.expire, timezone.utc)
        eh = (exp_dt - now).total_seconds() / 3600
        if eh <= 0:
            reasons.append("expiry is in the past")
        if eh > G["max_resting_expiry_hours"]:
            soft(f"expiry {eh:.1f} h out > {G['max_resting_expiry_hours']} h max")
        if close and exp_dt >= close:
            reasons.append(f"expiry is after market close ({close.astimezone(tz):%b %d %I:%M %p})")

    # ---- same-day quake (HARD)
    q = same_day_quake_reason(rules, a.ticker, series_t, close, would_cross, a.expire, now)
    if q:
        reasons.append(q)

    # ---- fee math
    taker = (not post_only) if G["fee"]["assume_taker_unless_post_only"] else would_cross
    model = fees.model_from_series(se, series_t)
    fee = model.order_fee(a.price, a.count, taker=taker)
    max_cost = a.count * a.price / 100 + fee
    per_c = max_cost / a.count
    roi_win = (1 - per_c) / per_c
    notes.append(f"max cost ${max_cost:.4f} incl. est. {'taker' if taker else 'maker'} fee ${fee:.4f} "
                 f"({model.summary()}); ROI if it wins {roi_win*100:.1f}%")

    # ---- positions / resting exposure
    held = {p["ticker"]: p for p in snap.positions if abs(fnum(p.get("position_fp"))) > 0}
    open_cost = sum(fnum(p.get("market_exposure_dollars")) for p in held.values())
    resting = snap.resting or []

    def order_cost(o):
        px = fnum(o.get("yes_price_dollars")) if o.get("outcome_side", o.get("side")) == "yes" else fnum(o.get("no_price_dollars"))
        return px * fnum(o.get("remaining_count_fp", o.get("remaining_count")))

    rest_cost = sum(order_cost(o) for o in resting)
    held_side = None
    if a.ticker in held:
        hp = fnum(held[a.ticker]["position_fp"])
        held_side = "yes" if hp > 0 else "no"
        if held_side != a.side and G.get("selling_needs_human_approval", True):
            soft(f"you hold {abs(hp):g} {held_side.upper()} here; buying {a.side.upper()} closes/sells it, which needs human approval")
        elif G.get("no_repeat_market_for_auto", True):
            soft(f"already holding this market ({abs(hp):g} {held_side.upper()}); automated trades skip held markets")
    if not would_cross and len(resting) >= G["max_resting_orders"]:
        soft(f"{len(resting)} orders already resting (max {G['max_resting_orders']})")

    # ---- drawdown refusal applies to NEW buys only
    if drawdown.is_new_buy(a.type, held_side, a.side):
        r = drawdown.reject_reason(dd_res)
        if r:
            reasons.append(r)

    gk = group_key(rules, a.ticker, mk.get("event_ticker", ""))
    g_cost = sum(fnum(p.get("market_exposure_dollars")) for tk, p in held.items()
                 if group_key(rules, tk, tk.rsplit("-", 1)[0]) == gk)
    g_cost += sum(order_cost(o) for o in resting if group_key(rules, o["ticker"], o["ticker"].rsplit("-", 1)[0]) == gk)

    wc = a.win_chance or 0
    ev_roi = wc * roi_win - (1 - wc) if a.win_chance is not None else None
    if ev_roi is not None:
        notes.append(f"expected ROI at {wc*100:.0f}% win chance: {ev_roi*100:.1f}%")

    # ---- per-type limits (soft)
    if a.type in ("normal", "locked"):
        tt = t
        if a.type == "locked" and acct >= t["account_value_ceiling"]:
            notes.append(f"account value ${acct:.0f} >= ${t['account_value_ceiling']}: locked trades use normal sizing")
            tt = dict(rules["types"]["normal"], min_win_chance=t["min_win_chance"], min_expected_return=t["min_expected_return"])
        if wc < tt["min_win_chance"]:
            soft(f"win chance {wc*100:.0f}% < {tt['min_win_chance']*100:.0f}% required for {a.type}")
        if (a.score or 0) < tt["min_score"]:
            soft(f"score {a.score} < {tt['min_score']}")
        need = tt["min_expected_return"]
        if a.type == "normal" and wc >= t["high_prob_threshold"]:
            need = t["high_prob_min_expected_return"]
        if ev_roi is not None and ev_roi < need:
            soft(f"expected ROI {ev_roi*100:.1f}% < {need*100:.0f}% required")
        cap = tt["max_stake_frac"] * basis(tt["balance_basis"])
        if max_cost > cap + 1e-9:
            soft(f"cost ${max_cost:.2f} > {tt['max_stake_frac']*100:.0f}% of {tt['balance_basis']} (${cap:.2f})")
        if hrs > tt["max_hours_to_settle"]:
            soft(f"settles in {hrs:.1f} h > {tt['max_hours_to_settle']} h")
        gcap = tt["group_cap_frac"] * basis(tt["balance_basis"])
        if g_cost + max_cost > gcap + 1e-9:
            soft(f"correlated group {gk}: ${g_cost:.2f} open/resting + ${max_cost:.2f} > cap ${gcap:.2f}")
        if a.type == "locked":
            ccap = t["combined_open_cap_frac"] * basis(t["balance_basis"])
            if open_cost + rest_cost + max_cost > ccap + 1e-9:
                soft(f"combined open ${open_cost:.2f} + resting ${rest_cost:.2f} + ${max_cost:.2f} > {t['combined_open_cap_frac']*100:.0f}% cap ${ccap:.2f}")
    elif a.type == "learning":
        if wc < t["min_win_chance"]:
            soft(f"win chance {wc*100:.0f}% < {t['min_win_chance']*100:.0f}% learning floor")
        if (a.score or 0) < t["min_score"]:
            soft(f"score {a.score} < {t['min_score']} learning floor")
        if ev_roi is not None and ev_roi <= t["min_expected_return"]:
            soft(f"expected ROI {ev_roi*100:.1f}% is not positive")
        if max_cost > t["max_per_trade_usd"] + 1e-9:
            soft(f"cost ${max_cost:.2f} > ${t['max_per_trade_usd']:.2f} per learning trade")
        if hrs > t["max_days_to_settle"] * 24:
            soft(f"settles in {hrs/24:.1f} days > {t['max_days_to_settle']} days")
        floor_usd = t.get("pause_if_account_below_usd")
        if floor_usd is not None and acct < floor_usd:
            reasons.append(f"learning paused: account value ${acct:.2f} < ${floor_usd:.2f} floor")
        used, budget = learning_used(rules, snap.ledger, acct, now)
        notes.append(f"learning budget: ${used:.2f} used of ${budget:.2f} this week")
        if used + max_cost > budget + 1e-9:
            soft(f"learning budget: ${used:.2f} used + ${max_cost:.2f} > ${budget:.2f} this week")
        gcap = rules["types"]["normal"]["group_cap_frac"] * cash
        if g_cost + max_cost > gcap + 1e-9:
            soft(f"correlated group {gk}: ${g_cost:.2f} + ${max_cost:.2f} > cap ${gcap:.2f}")

    decision = "REJECT" if reasons else "APPROVE"
    res = _result(decision, a, reasons, notes, overridden, max_cost, cash, acct, dd_res)
    res["would_cross"] = would_cross
    return res


def _result(decision, a, reasons, notes, overridden, max_cost, cash, acct, dd_res):
    return {
        "decision": decision, "ticker": a.ticker, "side": a.side, "count": a.count, "price": a.price,
        "expire": a.expire, "type": a.type, "win_chance": a.win_chance, "score": a.score,
        "max_cost": round(max_cost, 4), "cash": cash, "account_value": round(acct, 2),
        "reasons": reasons, "overridden_by_approval": overridden, "approval_id": a.approval_id,
        "notes": notes, "paper": a.paper,
        "drawdown": None if dd_res is None else {k: dd_res.get(k) for k in
                                                 ("peak_value", "current_value", "drawdown_pct", "paused", "newly_tripped")},
        "_drawdown_new_state": None if dd_res is None else dd_res["new_state"],
    }
