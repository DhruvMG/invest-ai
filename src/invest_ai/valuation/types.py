"""Shared valuation types. Pure data, no I/O. All rates are decimals (0.05 = 5%)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Literal


class InvalidAssumptions(ValueError):
    """Inputs that would make a valuation meaningless, e.g. WACC too close to growth."""


class Source(StrEnum):
    """Where an assumption came from."""

    FRED = "FRED"
    COMPUTED = "computed"
    DEFAULT = "default"
    USER_OVERRIDE = "user override"


@dataclass(frozen=True)
class AssumedValue:
    value: float
    source: Source
    note: str = ""


class MethodName(StrEnum):
    """Every valuation method, in display order. Shared by routing and the methods."""

    DCF = "dcf"
    REVERSE_DCF = "reverse_dcf"
    PEER_PE = "peer_pe"
    PEER_EV_EBITDA = "peer_ev_ebitda"
    PEER_EV_SALES = "peer_ev_sales"
    PEER_PB = "peer_pb"
    DDM = "ddm"
    JUSTIFIED_PB = "justified_pb"


Status = Literal["ok", "not_applicable"]


@dataclass(frozen=True)
class MethodResult:
    """One valuation method's low/base/high value per share, or why it didn't run."""

    method: str
    status: Status
    low: float | None = None
    base: float | None = None
    high: float | None = None
    reason: str | None = None
    warnings: tuple[str, ...] = ()
    details: Mapping[str, object] = field(default_factory=dict)

    @classmethod
    def not_applicable(cls, method: str, reason: str) -> MethodResult:
        return cls(method=method, status="not_applicable", reason=reason)


@dataclass(frozen=True)
class CompanyInputs:
    """Company figures the methods consume. Derived rates live in `Assumptions`."""

    price: float
    diluted_shares: float
    net_debt: float
    revenue_latest_fy: float | None = None
    revenue_ttm: float | None = None
    ebitda_ttm: float | None = None
    eps_ttm: float | None = None
    book_value_per_share: float | None = None
    dps_latest_fy: float | None = None
    revenue_cagr_5y: float | None = None
