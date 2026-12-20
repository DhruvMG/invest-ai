"""Company types from SIC codes, and the methods each type may use.

SPEC.md "Valuation routing rules", stage 1. Edit the SIC lists here only.
"""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum

from invest_ai.valuation.types import MethodName as M


class CompanyType(StrEnum):
    BANK = "bank"
    INSURER = "insurer"
    REIT = "reit"
    SHELL = "shell"
    UTILITY = "utility"
    GENERAL = "general"


SIC_CODES: Mapping[CompanyType, frozenset[int]] = {
    CompanyType.BANK: frozenset({6020, 6021, 6022, 6029, 6035, 6036}),
    CompanyType.INSURER: frozenset({6311, 6321, 6331, 6351, 6361, 6399}),
    CompanyType.REIT: frozenset({6798}),
    CompanyType.SHELL: frozenset({6770}),
    CompanyType.UTILITY: frozenset({4911, 4922, 4923, 4924, 4931, 4932, 4939, 4941, 4991}),
}

_BOOK_VALUE_METHODS = (M.PEER_PE, M.PEER_PB, M.DDM, M.JUSTIFIED_PB)
_CASH_FLOW_METHODS = (M.DCF, M.REVERSE_DCF, M.PEER_PE, M.PEER_EV_EBITDA, M.PEER_EV_SALES, M.DDM)

# Methods a type may use. Data-quality checks can still skip them. For general and
# utility companies, EV/Sales runs only when FCF or EBITDA is negative.
ALLOWED_METHODS: Mapping[CompanyType, tuple[M, ...]] = {
    CompanyType.BANK: _BOOK_VALUE_METHODS,
    CompanyType.INSURER: _BOOK_VALUE_METHODS,
    CompanyType.REIT: (),
    CompanyType.SHELL: (),
    CompanyType.UTILITY: _CASH_FLOW_METHODS,
    CompanyType.GENERAL: _CASH_FLOW_METHODS,
}

# Types with no methods at all, and the reason every method gets.
NO_METHODS_REASONS: Mapping[CompanyType, str] = {
    CompanyType.REIT: "REITs are valued on FFO, which isn't in XBRL; out of scope for v1.",
    CompanyType.SHELL: "Blank-check company; no operating business to value.",
}

PLURAL_LABELS: Mapping[CompanyType, str] = {
    CompanyType.BANK: "banks",
    CompanyType.INSURER: "insurers",
    CompanyType.REIT: "REITs",
    CompanyType.SHELL: "blank-check companies",
    CompanyType.UTILITY: "utilities",
    CompanyType.GENERAL: "general companies",
}


def company_type(sic: int | None) -> CompanyType:
    """Company type for a SIC code; unknown or missing codes are `general`."""
    if sic is not None:
        for kind, codes in SIC_CODES.items():
            if sic in codes:
                return kind
    return CompanyType.GENERAL
