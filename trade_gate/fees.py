"""Fee math for the gate.

Quadratic fee schedule, per order:

    taker = round_up(M * 0.07   * C * P * (1 - P))
    maker = 0                                       if fee_type == "quadratic"
          = round_up(M * 0.0175 * C * P * (1 - P))  if fee_type == "quadratic_with_maker_fees"
          = round_up(M * 0.035  * C * P * (1 - P))  if fee_type == "quadratic_with_combo_maker_fees"

P is the price in dollars, C the contract count, M the series fee multiplier.
Rounding is always UP to the next $0.0001 so the gate never under-estimates cost.

If a series has no usable fee data the gate assumes the standard taker fee
(M = 1) for BOTH maker and taker orders. It never assumes $0.

Check the numbers against your venue's current fee schedule before relying on
them; the coefficients are plain constants at the top of this file.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Optional

TAKER_COEFF = 0.07
MAKER_COEFF = 0.0175        # 1/4 of taker
COMBO_MAKER_COEFF = 0.035   # 1/2 of taker
FALLBACK_TYPE = "quadratic"
FALLBACK_MULT = 1.0


def round_up_centicent(dollars: float) -> float:
    """Round a dollar amount up to the next $0.0001."""
    if dollars <= 0:
        return 0.0
    return math.ceil(dollars * 10000 - 1e-9) / 10000


def _maker_coeff(fee_type: str) -> float:
    ft = (fee_type or "").strip().lower()
    if ft == "quadratic_with_maker_fees":
        return MAKER_COEFF
    if ft == "quadratic_with_combo_maker_fees":
        return COMBO_MAKER_COEFF
    return 0.0


@dataclass
class FeeModel:
    fee_type: str = FALLBACK_TYPE
    fee_multiplier: float = FALLBACK_MULT
    series_ticker: str = ""
    source: str = "series"  # "series" or "fallback"
    notes: list = field(default_factory=list)

    def coeff(self, taker: bool) -> float:
        # No fee data (or an unknown flat type): charge the standard taker rate even on resting orders.
        if self.source == "fallback" or (self.fee_type or "").lower() == "flat":
            return TAKER_COEFF * max(float(self.fee_multiplier or 0), FALLBACK_MULT)
        base = TAKER_COEFF if taker else _maker_coeff(self.fee_type)
        return base * self.fee_multiplier

    def order_fee(self, price_c: float, count: float, taker: bool = True) -> float:
        p = price_c / 100.0
        if count <= 0 or not 0.0 < p < 1.0:
            return 0.0
        coeff = self.coeff(taker)
        if coeff <= 0:
            return 0.0
        return round_up_centicent(coeff * count * p * (1.0 - p))

    def summary(self) -> str:
        bits = [f"{self.fee_type or 'unknown'} M={self.fee_multiplier:g}", f"source {self.source}"]
        if self.series_ticker:
            bits.insert(0, self.series_ticker)
        bits.extend(self.notes)
        return ", ".join(bits)


def fallback_model(series_ticker: str = "", why: str = "no fee data") -> FeeModel:
    return FeeModel(FALLBACK_TYPE, FALLBACK_MULT, series_ticker or "", "fallback",
                    [f"{why}; assuming standard taker fee for maker and taker"])


def model_from_series(series: Optional[dict], series_ticker: str = "") -> FeeModel:
    """Build a FeeModel from a series payload (fee_type + fee_multiplier). Falls back conservatively."""
    series = series or {}
    st = series.get("ticker") or series_ticker or ""
    ft, m = series.get("fee_type"), series.get("fee_multiplier")
    try:
        m = float(m)
    except (TypeError, ValueError):
        return fallback_model(st, "series has no usable fee_type/fee_multiplier")
    if ft is None:
        return fallback_model(st, "series has no fee_type")
    notes = []
    if str(ft).lower() == "flat":
        notes.append("flat fee type; using conservative taker formula")
    return FeeModel(str(ft), m, st, "series", notes)


def order_fee(series: Optional[dict], price_c: float, count: float, taker: bool = True) -> float:
    return model_from_series(series).order_fee(price_c, count, taker=taker)
