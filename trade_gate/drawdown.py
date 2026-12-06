"""Deposit-adjusted drawdown pause.

If account value (cash + open position value) falls `limit_frac` (default 15%)
or more below its high-water mark, the gate refuses NEW buys until a human
reviews and resets the pause. The pause is sticky: it stays on even if the
account recovers. Closing a position and cancelling orders are never blocked.

Deposits and withdrawals move the high-water mark 1:1 so adding money neither
triggers nor masks the limit. Give the gate your net deposits through the
`net_deposits` field of the state directory's `deposits.json` (or the snapshot
in mock mode); the gate never reads bank or exchange funding data itself.

    loss          = adjusted_peak - current_value
    adjusted_peak = recorded_peak + (net_deposits_now - net_deposits_at_peak)
    drawdown      = loss / min(recorded_peak, adjusted_peak)

State lives in `<state_dir>/drawdown_state.json`.
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from typing import Optional

STATE_FILE = "drawdown_state.json"


def _f(x, d=0.0):
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def load_state(state_dir: str) -> dict:
    try:
        with open(os.path.join(state_dir, STATE_FILE)) as fh:
            d = json.load(fh)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(state_dir: str, state: dict) -> None:
    os.makedirs(state_dir, exist_ok=True)
    path = os.path.join(state_dir, STATE_FILE)
    tmp = path + ".tmp"
    with open(tmp, "w") as fh:
        json.dump(state, fh, indent=1, sort_keys=True)
        fh.write("\n")
    os.replace(tmp, path)


def read_net_deposits(state_dir: str, default: Optional[float] = None) -> Optional[float]:
    try:
        with open(os.path.join(state_dir, "deposits.json")) as fh:
            return _f(json.load(fh).get("net_deposits"), default)
    except (OSError, ValueError, AttributeError):
        return default


def evaluate(account_value: float, net_deposits: Optional[float], state: dict, limit_frac: float = 0.15,
             enabled: bool = True, now: Optional[datetime] = None) -> dict:
    """Pure function: returns a result dict that includes `new_state`. Does not touch disk."""
    now = now or datetime.now(timezone.utc)
    ts = now.isoformat(timespec="seconds")
    value = _f(account_value)
    dep = _f(net_deposits, _f(state.get("net_deposits_at_peak")))
    peak = _f(state.get("recorded_peak"))
    dep_at_peak = _f(state.get("net_deposits_at_peak"), dep)

    if peak <= 0:  # first observation: high-water mark is the larger of value and net deposits
        peak, dep_at_peak = max(value, dep), dep
    adjusted = peak + (dep - dep_at_peak)
    if value > adjusted + 1e-12:  # new high
        peak, dep_at_peak, adjusted = value, dep, value
    loss = max(adjusted - value, 0.0)
    base = min(peak, adjusted)
    dd = loss / base if base > 0 else 0.0

    was_paused = bool(state.get("paused"))
    newly = bool(enabled and dd + 1e-12 >= limit_frac and not was_paused)
    paused = was_paused or newly

    new_state = dict(state)
    new_state.update({
        "recorded_peak": round(peak, 4), "net_deposits_at_peak": dep, "adjusted_peak": round(adjusted, 4),
        "current_value": round(value, 2), "drawdown_pct": round(dd, 6), "paused": paused, "updated": ts,
    })
    if newly:
        new_state["paused_at"] = ts
    return {
        "enabled": enabled, "limit_frac": limit_frac, "peak_value": round(adjusted, 2), "current_value": round(value, 2),
        "drawdown_pct": dd, "paused": paused, "newly_tripped": newly, "new_state": new_state,
    }


def reject_reason(result: dict) -> Optional[str]:
    if not result.get("enabled", True) or not result.get("paused"):
        return None
    return (f"drawdown pause: account value is {result['drawdown_pct']*100:.1f}% below its peak "
            f"(limit {result['limit_frac']*100:.0f}%); new buys are blocked until a human runs --reset-drawdown-pause")


def is_new_buy(order_type: str, held_side: Optional[str], buy_side: str) -> bool:
    """Buying the opposite side of a held position is a close, not a new buy."""
    if held_side is not None and held_side != buy_side:
        return False
    return order_type in ("normal", "locked", "learning")


def reset(state_dir: str, account_value: float, net_deposits: Optional[float], now: Optional[datetime] = None) -> dict:
    """Clear the pause after human review. If still deeply down, rebase the peak to the current value
    so the pause does not instantly re-trip."""
    state = load_state(state_dir)
    now = now or datetime.now(timezone.utc)
    dep = _f(net_deposits, _f(state.get("net_deposits_at_peak")))
    new_state = {"recorded_peak": round(_f(account_value), 4), "net_deposits_at_peak": dep, "paused": False,
                 "reset_at": now.isoformat(timespec="seconds"), "reset_value": round(_f(account_value), 2)}
    save_state(state_dir, new_state)
    return new_state
