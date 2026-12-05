# Copyright Ohyyp 2026
# SPDX-License-Identifier: GPL-3.0-or-later

import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from configuration import ZERO, normalize_crypto_ticker, normalize_ticker

from .common import (
    BROKERAGE_TYPE_MAP,
    FUTURE_CONTRACT_RE,
    AccountSnapshot,
    SyncError,
    parse_decimal,
    parse_non_negative_decimal,
    parse_security_ticker,
)
from .har import _decode_robinhood_json, _extract_uuid, _load_har_entries


def _nonempty_str(value: object) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _mapping_rows(value: object) -> list[Mapping[str, object]]:
    return [row for row in value if isinstance(row, Mapping)] if isinstance(value, list) else []


def _record_symbol(symbols: dict[str, str], inst_id: str | None, raw_sym: object) -> None:
    if inst_id and (cleaned := _nonempty_str(raw_sym)):
        symbols[inst_id] = normalize_ticker(cleaned)


@dataclass(slots=True)
class _RobinhoodRawAccount:
    account_number: str
    account_key: str
    has_futures_account: bool = False
    brokerage_cash: Decimal | None = None
    derivatives_equity: Decimal = ZERO
    crypto_market_value: Decimal = ZERO
    live_loaded: bool = False
    positions_loaded: bool = False
    raw_positions: list[dict[str, object]] = field(default_factory=list)
    positions_v2: dict[str, Decimal] = field(default_factory=dict)


def _finalize_robinhood_accounts(
    accounts: Mapping[str, _RobinhoodRawAccount],
    instrument_symbols: Mapping[str, str],
) -> tuple[dict[str, AccountSnapshot], dict[str, bool]]:
    result: dict[str, AccountSnapshot] = {}
    futures_flags: dict[str, bool] = {}
    for acct in accounts.values():
        if not acct.account_key:
            continue
        if acct.account_key in result:
            raise SyncError(f"Multiple Robinhood accounts share type {acct.account_key}")
        positions: dict[str, Decimal] | None = None
        if acct.positions_loaded:
            if acct.raw_positions:
                positions = {}
                for row in acct.raw_positions:
                    inst_id = _extract_uuid(row.get("instrument_id") or row.get("instrument"))
                    raw_sym = _nonempty_str(row.get("symbol")) or (instrument_symbols.get(inst_id) if inst_id else None)
                    qty = parse_non_negative_decimal(
                        row.get("quantity", "0"),
                        f"positions[{acct.account_number}]",
                        f"Negative share count in account {acct.account_number}",
                    )
                    if qty > ZERO:
                        if not raw_sym:
                            raise SyncError(
                                f"Unable to resolve ticker symbol for instrument {inst_id or row.get('instrument')}"
                            )
                        positions[parse_security_ticker(raw_sym, f"robinhood[{acct.account_number}]")] = qty
            else:
                positions = dict(acct.positions_v2)
        futures_flags[acct.account_key] = acct.has_futures_account
        result[acct.account_key] = AccountSnapshot(
            broker="robinhood",
            account_key=acct.account_key,
            source_label=acct.account_number,
            cash=acct.brokerage_cash if acct.brokerage_cash is not None else ZERO,
            positions=positions,
            derivatives_equity=acct.derivatives_equity,
            crypto_market_value=acct.crypto_market_value,
        )
    return result, futures_flags


def _attach_robinhood_futures(
    result: Mapping[str, AccountSnapshot],
    futures_flags: Mapping[str, bool],
    latest_futures: list[Mapping[str, object]],
    future_roots: Mapping[str, str],
) -> None:
    futures_map: dict[str, int] = {}
    for row in latest_futures:
        qty = parse_decimal(row.get("quantity", "0"), "ceres.quantity")
        if qty == ZERO:
            continue
        if qty < ZERO or qty != qty.to_integral_value():
            raise SyncError(f"Only positive integer long futures contracts are supported, got {qty}")
        cid = _extract_uuid(row.get("contractId"))
        if not cid or cid not in future_roots:
            raise SyncError(f"Unable to resolve futures contract symbol for contractId={row.get('contractId')}")
        root = parse_security_ticker(future_roots[cid], "ceres.contract")
        futures_map[root] = futures_map.get(root, 0) + int(qty)
    owners = [snap for key, snap in result.items() if futures_flags.get(key)]
    if len(owners) > 1:
        raise SyncError("Multiple Robinhood accounts report futures positions")
    owner = owners[0] if owners else result.get("individual")
    if owner is None:
        raise SyncError("Unable to match Robinhood futures positions to a configured account")
    owner.futures = futures_map


def parse_robinhood_har(path: Path) -> dict[str, AccountSnapshot]:
    accounts: dict[str, _RobinhoodRawAccount] = {}
    instrument_symbols: dict[str, str] = {}
    future_roots: dict[str, str] = {}
    latest_futures: list[Mapping[str, object]] | None = None
    nummus_to_rhs: dict[str, str] = {}
    nummus_holdings: dict[str, dict[str, Decimal]] = {}

    def ensure_acct(num: str, brokerage_type: object = None) -> _RobinhoodRawAccount:
        mapped = BROKERAGE_TYPE_MAP.get(str(brokerage_type or "").lower(), str(brokerage_type or "").lower())
        acct = accounts.get(num)
        if acct is None:
            acct = _RobinhoodRawAccount(account_number=num, account_key=mapped)
            accounts[num] = acct
        elif brokerage_type and not acct.account_key:
            acct.account_key = mapped
        return acct

    for entry in _load_har_entries(path):
        payload = _decode_robinhood_json(entry)
        if payload is None:
            continue
        parsed = urlparse(str(entry["request"]["url"]))
        host, api_path, query = parsed.netloc.lower(), parsed.path, parse_qs(parsed.query)

        if host == "api.robinhood.com" and api_path == "/accounts/":
            rows = _mapping_rows(payload["results"]) if isinstance(payload.get("results"), list) else [payload]
            for row in rows:
                if row.get("account_number"):
                    acct = ensure_acct(str(row["account_number"]), row.get("brokerage_account_type"))
                    cash_raw = row.get("portfolio_cash", row.get("cash"))
                    if not acct.live_loaded and cash_raw is not None:
                        acct.brokerage_cash = parse_decimal(cash_raw, f"accounts[{acct.account_number}].cash")
        elif host == "bonfire.robinhood.com" and api_path == "/accounts/unified/":
            for row in _mapping_rows(payload.get("results")):
                if not row.get("account_number"):
                    continue
                acct = ensure_acct(str(row["account_number"]), row.get("brokerage_account_type"))
                acct.has_futures_account = bool(row.get("has_futures_account", acct.has_futures_account))
                uninv, lev = row.get("uninvested_cash"), row.get("levered_amount")
                if not (acct.live_loaded or acct.brokerage_cash is not None) and all(
                    isinstance(m, Mapping) and m.get("amount") is not None for m in (uninv, lev)
                ):
                    assert isinstance(uninv, Mapping) and isinstance(lev, Mapping)
                    u_amt = parse_decimal(uninv["amount"], "unified.uninvested_cash")
                    acct.brokerage_cash = u_amt - parse_decimal(lev["amount"], "unified.levered_amount")
        elif host == "api.robinhood.com" and api_path.startswith("/instruments/"):
            _record_symbol(instrument_symbols, _extract_uuid(payload.get("id") or api_path), payload.get("symbol"))
        elif host == "api.robinhood.com" and api_path.startswith("/marketdata/futures/"):
            for outer in _mapping_rows(payload.get("data")):
                if isinstance(inner := outer.get("data"), Mapping):
                    inst_id, sym = _extract_uuid(inner.get("instrument_id")), _nonempty_str(inner.get("symbol"))
                    if inst_id and sym:
                        cleaned = sym.upper().lstrip("/")
                        match = FUTURE_CONTRACT_RE.fullmatch(cleaned)
                        future_roots[inst_id] = match.group(1) if match else cleaned.split(":", maxsplit=1)[0]
        elif host == "api.robinhood.com" and api_path == "/positions/" and isinstance(payload.get("results"), list):
            results = _mapping_rows(payload["results"])
            acct_num = (query.get("account_number") or [None])[0] or (
                str(results[0].get("account_number") or "") or None if results else None
            )
            if acct_num:
                acct = ensure_acct(acct_num)
                acct.positions_loaded = True
                if not query.get("cursor"):
                    acct.raw_positions = []
                for row in results:
                    acct.raw_positions.append(dict(row))
                    inst = row.get("instrument_id") or row.get("instrument")
                    _record_symbol(instrument_symbols, _extract_uuid(inst), row.get("symbol"))
        elif (
            host == "bonfire.robinhood.com"
            and api_path.endswith("/positions_v2")
            and api_path.startswith("/portfolio/")
            and query.get("instrument_type") == ["EQUITY"]
        ):
            acct_num = str(payload.get("account_number") or api_path.split("/")[2])
            acct = ensure_acct(acct_num)
            acct.positions_loaded, acct.positions_v2 = True, {}
            for row in _mapping_rows(payload.get("results")):
                meta = row.get("metadata")
                if not isinstance(meta, Mapping) or meta.get("quantity") is None:
                    continue
                if raw_sym := _nonempty_str(meta.get("symbol")):
                    ticker = parse_security_ticker(raw_sym, f"positions_v2[{acct_num}]")
                    qty = parse_non_negative_decimal(
                        meta["quantity"],
                        f"positions_v2[{ticker}]",
                        f"Negative share count for {ticker} in account {acct_num}",
                    )
                    if qty > ZERO:
                        acct.positions_v2[ticker] = qty
                    if inst_id := _extract_uuid(row.get("instrument_id") or meta.get("id")):
                        instrument_symbols[inst_id] = ticker
        elif (
            host == "bonfire.robinhood.com"
            and api_path.startswith("/portfolio/account/")
            and api_path.endswith("/live")
        ):
            acct_num = str(payload.get("account_number") or api_path.split("/")[3])
            acct = ensure_acct(acct_num)
            acct.live_loaded = True
            cash_raw = payload.get("brokerage_cash", payload.get("cash"))
            if cash_raw is None:
                raise SyncError(f"Missing brokerage_cash in live balance for account {acct_num}")
            acct.brokerage_cash = parse_decimal(cash_raw, f"live[{acct_num}].brokerage_cash")
            acct.derivatives_equity = parse_decimal(
                payload.get("futures_market_value", "0"), "live.futures_market_value"
            ) + parse_decimal(payload.get("option_market_value", "0"), "live.option_market_value")
            acct.crypto_market_value = parse_decimal(payload.get("forex_market_value", "0"), "live.forex_market_value")
            damv_raw, eq_raw = payload.get("deposit_adjusted_market_value"), payload.get("equity_market_value")
            if damv_raw is not None and eq_raw is not None:
                damv = parse_decimal(damv_raw, "live.deposit_adjusted_market_value")
                reconciled = (
                    parse_decimal(eq_raw, "live.equity_market_value")
                    + acct.brokerage_cash
                    + acct.derivatives_equity
                    + acct.crypto_market_value
                )
                if abs(reconciled - damv) > Decimal("1"):
                    print(
                        f"Warning: Account {acct_num} live equity delta exceeds $1.00 "
                        f"(reconciled={reconciled}, reported={damv}).",
                        file=sys.stderr,
                    )
        elif (
            host == "api.robinhood.com"
            and api_path.startswith("/ceres/v1/accounts/")
            and api_path.endswith("/aggregated_positions")
            and query.get("contractType") != ["EVENT_CONTRACT"]
            and isinstance(payload.get("results"), list)
        ):
            latest_futures = _mapping_rows(payload["results"])
        elif host == "nummus.robinhood.com" and api_path == "/accounts/":
            for row in _mapping_rows(payload.get("results")):
                nummus_id = _extract_uuid(row.get("id"))
                rhs = row.get("rhs_account_number") or row.get("apex_account_number")
                if nummus_id and rhs:
                    nummus_to_rhs[nummus_id] = str(rhs)
        elif host == "nummus.robinhood.com" and api_path == "/holdings/" and isinstance(payload.get("results"), list):
            results = _mapping_rows(payload["results"])
            nid = _extract_uuid((query.get("account_id") or [None])[0]) or (
                _extract_uuid(results[0].get("account_id")) if results else None
            )
            if nid:
                if not query.get("cursor"):
                    nummus_holdings[nid] = {}
                holdings = nummus_holdings.setdefault(nid, {})
                for row in results:
                    currency = row.get("currency")
                    code = _nonempty_str(currency.get("code")) if isinstance(currency, Mapping) else None
                    if code:
                        qty = parse_non_negative_decimal(
                            row.get("quantity", "0"), f"nummus.holdings[{code}]", f"Negative crypto quantity for {code}"
                        )
                        if qty > ZERO:
                            holdings[normalize_crypto_ticker(code)] = qty

    result, futures_flags = _finalize_robinhood_accounts(accounts, instrument_symbols)
    if latest_futures is not None:
        _attach_robinhood_futures(result, futures_flags, latest_futures, future_roots)

    by_acct_num = {snap.source_label: snap for snap in result.values()}
    for nid, hmap in nummus_holdings.items():
        rhs_num = nummus_to_rhs.get(nid)
        owner = (
            by_acct_num.get(rhs_num) if rhs_num else (result.get("individual") if len(nummus_holdings) == 1 else None)
        )
        if owner is None:
            raise SyncError(f"Unable to match Robinhood Crypto account {nid} to a configured account")
        owner.crypto = hmap
    return result
