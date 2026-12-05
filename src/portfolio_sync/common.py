# Copyright Ohyyp 2026
# SPDX-License-Identifier: GPL-3.0-or-later

import json
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path

from configuration import ZERO, normalize_ticker

BROKERAGE_TYPE_MAP = {
    "individual": "individual",
    "ira_roth": "roth_ira",
    "ira_traditional": "traditional_ira",
}
FIXED_ASSETS_SECTION_RE = re.compile(r"^\[accounts\.([a-z0-9_]+)\.([a-z0-9_]+)\.fixed_assets\]$")
SECTION_HEADER_RE = re.compile(r"^\[.*\]$")
ASSIGNMENT_RE = re.compile(r"^([A-Za-z0-9_.-]+)\s*=")
TOML_BARE_KEY_RE = re.compile(r"^[A-Za-z0-9_-]+$")
TOML_TICKER_RE = re.compile(r"^[A-Z0-9_-]+$")
FUTURE_CONTRACT_RE = re.compile(r"^/?([A-Z0-9]+?)[FGHJKMNQUVXZ]\d{1,2}(?::.*)?$")
UUID_RE = re.compile(r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})", re.IGNORECASE)
AUTH_HEADERS = frozenset({"authorization", "cookie"})
MASKED_SUFFIX_RE = re.compile(r"\s*(?:\.\.\.|…|\*+)\s*[A-Za-z0-9-]*$")
SCHWAB_BANNER_RE = re.compile(r"^positions\s+for\s+account\s+(.+?)\s+as\s+of\b", re.IGNORECASE)
PLACEHOLDERS = frozenset({"--", "-", "N/A"})
FIDELITY_CASH_SYMBOLS = frozenset({"FCASH", "CASH", "PENDING ACTIVITY", "PENDING"})
SCHWAB_QTY_HEADERS = frozenset({"qty (quantity)", "quantity", "qty"})
SCHWAB_VAL_HEADERS = frozenset({"mkt val (market value)", "market value", "mkt val"})
SCHWAB_CASH_SYMBOLS = frozenset({"cash & cash investments", "cash & money market", "cash"})
SCHWAB_TOTAL_SYMBOLS = frozenset({"positions total", "account total", "total"})


ACCOUNT_NAME_ALIASES = {
    "brokeragelink": "401k",
    "401(k)": "401k",
    "401k": "401k",
    "brokeragelink roth": "roth_401k",
    "roth brokeragelink": "roth_401k",
    "roth 401(k)": "roth_401k",
    "roth 401k": "roth_401k",
    "health savings account": "hsa",
    "hsa": "hsa",
    "roth ira": "roth_ira",
    "traditional ira": "traditional_ira",
    "rollover ira": "rollover_ira",
}


class SyncError(Exception):
    pass


@dataclass(slots=True)
class AccountSnapshot:
    broker: str
    account_key: str
    source_label: str
    cash: Decimal = ZERO
    positions: dict[str, Decimal] | None = None
    derivatives_equity: Decimal | None = None
    futures: dict[str, int] | None = None
    crypto: dict[str, Decimal] | None = None
    crypto_market_value: Decimal = ZERO

    @property
    def has_data(self) -> bool:
        return (
            self.positions is not None
            or self.cash != ZERO
            or bool(self.futures)
            or bool(self.crypto)
            or (self.derivatives_equity is not None and self.derivatives_equity != ZERO)
        )


def format_decimal(value: Decimal) -> str:
    normalized = value.normalize()
    if normalized == ZERO:
        return "0"
    text = format(normalized, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def format_toml_key(key: str) -> str:
    return key if TOML_BARE_KEY_RE.fullmatch(key) else json.dumps(key)


def parse_decimal(value: object, label: str) -> Decimal:
    try:
        parsed = Decimal(str(value))
    except (InvalidOperation, ValueError) as error:
        raise SyncError(f"Invalid decimal value for {label}: {value!r}") from error
    if not parsed.is_finite():
        raise SyncError(f"Non-finite decimal value for {label}: {value!r}")
    return parsed


def parse_non_negative_decimal(value: object, label: str, error_msg: str) -> Decimal:
    parsed = parse_decimal(value, label)
    if parsed < ZERO:
        raise SyncError(f"{error_msg}: {parsed}")
    return parsed


def parse_money_cell(value: str, label: str) -> Decimal:
    text = value.strip()
    if not text or text.upper() in PLACEHOLDERS:
        raise SyncError(f"Missing money value for {label}: {value!r}")
    negative = False
    if text.startswith("(") and text.endswith(")"):
        text = text[1:-1].strip()
        if text.startswith(("-", "+")):
            raise SyncError(f"Invalid money value for {label}: {value!r}")
        negative = True
    elif text.startswith(("-", "+")):
        negative = text.startswith("-")
        text = text[1:].strip()
    cleaned = text.replace("$", "").replace(",", "").strip()
    if not cleaned or cleaned.startswith(("-", "+")):
        raise SyncError(f"Invalid money value for {label}: {value!r}")
    parsed = parse_decimal(cleaned, label)
    return -parsed if negative else parsed


def parse_optional_money_cell(value: str, label: str) -> Decimal:
    text = value.strip()
    return ZERO if not text or text.upper() in PLACEHOLDERS else parse_money_cell(text, label)


def parse_share_cell(value: str, label: str) -> Decimal:
    text = value.strip()
    if not text or text.upper() in PLACEHOLDERS or "$" in text:
        raise SyncError(f"Invalid share count for {label}: {value!r}")
    return parse_decimal(text.replace(",", "").strip(), label)


def parse_security_ticker(raw_symbol: str, label: str) -> str:
    try:
        ticker = normalize_ticker(raw_symbol)
    except ValueError as error:
        raise SyncError(f"Invalid ticker {raw_symbol!r} for {label}: {error}") from error
    if not TOML_TICKER_RE.fullmatch(ticker):
        raise SyncError(f"Unsupported non-bare-key ticker {raw_symbol!r} ({ticker}) for {label}")
    return ticker


def map_account_name(raw_name: str) -> str:
    cleaned = " ".join(MASKED_SUFFIX_RE.sub("", raw_name.strip()).strip().lower().split())
    if cleaned in ACCOUNT_NAME_ALIASES:
        return ACCOUNT_NAME_ALIASES[cleaned]
    if re.fullmatch(r"individual(?:\s*-\s*tod)?", cleaned):
        return "individual"
    if re.fullmatch(r"joint(?:\s*-\s*wros)?", cleaned):
        return "joint"
    slug = re.sub(r"[^a-z0-9]+", "_", cleaned.replace("401(k)", "401k")).strip("_")
    if not slug:
        raise SyncError(f"Invalid account name: {raw_name!r}")
    return slug


def _read_text(path: Path, label: str = "export") -> str:
    try:
        return path.read_text(encoding="utf-8-sig", errors="replace")
    except OSError as error:
        raise SyncError(f"Unable to read {label} file {path}: {error}") from error
