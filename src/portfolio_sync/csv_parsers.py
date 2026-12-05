# Copyright Ohyyp 2026
# SPDX-License-Identifier: GPL-3.0-or-later

import csv
import io
from decimal import Decimal
from pathlib import Path

from configuration import ZERO, Config

from .common import (
    FIDELITY_CASH_SYMBOLS,
    SCHWAB_BANNER_RE,
    SCHWAB_CASH_SYMBOLS,
    SCHWAB_QTY_HEADERS,
    SCHWAB_TOTAL_SYMBOLS,
    SCHWAB_VAL_HEADERS,
    AccountSnapshot,
    SyncError,
    _read_text,
    map_account_name,
    parse_optional_money_cell,
    parse_security_ticker,
    parse_share_cell,
)
from .robinhood import parse_robinhood_har


def _record_csv_position(
    positions: dict[str, Decimal],
    raw_symbol: str,
    qty_raw: str,
    source_tag: str,
    account_label: str,
) -> None:
    ticker = parse_security_ticker(raw_symbol, f"{source_tag}[{account_label}]")
    qty = parse_share_cell(qty_raw, f"{source_tag}[{account_label}][{ticker}]")
    if qty < ZERO:
        broker_label = "Fidelity" if source_tag == "fidelity" else "Schwab"
        raise SyncError(f"Negative share count for {ticker} in {broker_label} account {account_label}: {qty}")
    if qty > ZERO:
        positions[ticker] = positions.get(ticker, ZERO) + qty


def parse_fidelity_csv(path: Path, *, text: str | None = None) -> dict[str, AccountSnapshot]:
    rows = list(csv.reader(io.StringIO(_read_text(path) if text is None else text)))
    required = {"account number", "account name", "symbol", "quantity", "current value"}
    col_map: dict[str, int] = {}
    header_idx: int | None = None
    for idx, row in enumerate(rows):
        lowered = [cell.strip().lower() for cell in row]
        if required.issubset(lowered):
            header_idx = idx
            col_map = {name: pos for pos, name in enumerate(lowered) if name}
            break
    if header_idx is None:
        raise SyncError(f"Missing Fidelity positions header columns in {path}")

    def _cell(row: list[str], col: int | None) -> str:
        return row[col].strip() if col is not None and col < len(row) else ""

    accumulators: dict[str, AccountSnapshot] = {}
    seen_keys: set[str] = set()
    for row in rows[header_idx + 1 :]:
        if not any(cell.strip() for cell in row):
            continue
        acct_num = _cell(row, col_map["account number"])
        acct_name = _cell(row, col_map["account name"])
        raw_symbol = _cell(row, col_map["symbol"])
        description = _cell(row, col_map.get("description"))
        qty_raw = _cell(row, col_map["quantity"])
        cur_val_raw = _cell(row, col_map["current value"])
        if not acct_name and not raw_symbol and not description and not cur_val_raw:
            continue
        if not raw_symbol and description.upper() == "BROKERAGELINK":
            continue
        if not acct_num or not acct_name:
            raise SyncError(f"Missing Fidelity account metadata in row of {path}: {row!r}")
        acct_key = map_account_name(acct_name)
        acc = accumulators.get(acct_num)
        if acc is None:
            if acct_key in seen_keys:
                raise SyncError(f"Multiple Fidelity accounts map to '{acct_key}' in {path}")
            seen_keys.add(acct_key)
            acc = AccountSnapshot(broker="fidelity", account_key=acct_key, source_label=acct_name, positions={})
            accumulators[acct_num] = acc
        assert acc.positions is not None
        desc_upper = description.upper()
        if (
            raw_symbol.endswith("**")
            or raw_symbol.upper() in FIDELITY_CASH_SYMBOLS
            or (not qty_raw and "MONEY MARKET" in desc_upper)
            or (not raw_symbol and (desc_upper == "CASH" or description.lower().startswith("pending")))
        ):
            acc.cash += parse_optional_money_cell(cur_val_raw, f"fidelity[{acct_name}].cash")
            continue
        _record_csv_position(acc.positions, raw_symbol, qty_raw, "fidelity", acct_name)
    if not accumulators:
        raise SyncError(f"No Fidelity account positions found in {path}")
    return {acc.account_key: acc for acc in accumulators.values()}


def parse_schwab_csv(
    path: Path, *, broker: str = "charles_schwab", text: str | None = None
) -> dict[str, AccountSnapshot]:
    rows = list(csv.reader(io.StringIO(_read_text(path) if text is None else text)))
    current_label: str | None = None
    active: AccountSnapshot | None = None
    qty_idx = val_idx = -1
    snapshots: dict[str, AccountSnapshot] = {}

    for row in rows:
        cells = [cell.strip() for cell in row]
        if not any(cells):
            continue
        first, lowered = cells[0], [cell.lower() for cell in cells]
        if first.lower() == "symbol" and any(c in SCHWAB_QTY_HEADERS for c in lowered):
            qty_idx = next((i for i, c in enumerate(lowered) if c in SCHWAB_QTY_HEADERS), -1)
            val_idx = next((i for i, c in enumerate(lowered) if c in SCHWAB_VAL_HEADERS), -1)
            if qty_idx < 0 or val_idx < 0:
                raise SyncError(f"Missing Schwab Quantity or Market Value columns in {path}")
            if not current_label:
                raise SyncError(f"Unable to determine Schwab account name before Symbol header in {path}")
            acct_key = map_account_name(current_label)
            if acct_key in snapshots:
                raise SyncError(f"Duplicate Schwab account section for '{acct_key}' in {path}")
            active = AccountSnapshot(broker=broker, account_key=acct_key, source_label=current_label, positions={})
            snapshots[acct_key] = active
            continue
        if active is None:
            if banner_match := SCHWAB_BANNER_RE.match(first):
                current_label = banner_match.group(1).strip()
            elif not first.lower().startswith("positions for ") and (
                not any(cells[1:])
                and not first.lower().startswith(("date downloaded", "the data and information", "brokerage services"))
            ):
                current_label = first
            continue
        sym_lower = first.lower()
        if sym_lower in SCHWAB_TOTAL_SYMBOLS:
            active = None
            continue
        qty_cell = cells[qty_idx] if qty_idx < len(cells) else ""
        val_cell = cells[val_idx] if val_idx < len(cells) else ""
        if sym_lower in SCHWAB_CASH_SYMBOLS:
            active.cash += parse_optional_money_cell(val_cell, f"schwab[{active.source_label}].cash")
            continue
        if active.positions is not None:
            _record_csv_position(active.positions, first, qty_cell, "schwab", active.source_label)

    if not snapshots:
        raise SyncError(f"No Charles Schwab account positions found in {path}")
    return snapshots


def detect_and_parse_source(path: Path, config: Config) -> tuple[str, dict[str, AccountSnapshot]]:
    if path.suffix.lower() == ".har":
        return "robinhood", parse_robinhood_har(path)
    text = _read_text(path)
    if text.lstrip().startswith("{") and '"entries"' in text:
        return "robinhood", parse_robinhood_har(path)
    sample_rows = [row for row in csv.reader(io.StringIO(text)) if any(cell.strip() for cell in row)][:10]
    for row in sample_rows:
        if {"account number", "account name", "symbol", "current value"}.issubset(c.strip().lower() for c in row):
            return "fidelity", parse_fidelity_csv(path, text=text)
    schwab_broker = (
        "charles_schwab" if "charles_schwab" in config.accounts or "schwab" not in config.accounts else "schwab"
    )
    if sample_rows and sample_rows[0][0].strip().lower().startswith("positions for "):
        return schwab_broker, parse_schwab_csv(path, broker=schwab_broker, text=text)
    for row in sample_rows:
        lowered = [c.strip().lower() for c in row]
        if lowered and lowered[0] == "symbol" and any(c in SCHWAB_QTY_HEADERS | SCHWAB_VAL_HEADERS for c in lowered):
            return schwab_broker, parse_schwab_csv(path, broker=schwab_broker, text=text)
    raise SyncError(f"Unrecognized broker export format: {path}")
