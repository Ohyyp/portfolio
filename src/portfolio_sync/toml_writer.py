# Copyright Ohyyp 2026
# SPDX-License-Identifier: GPL-3.0-or-later

import json
from collections.abc import Callable, Mapping, Sequence
from decimal import Decimal

from configuration import CASH, DEFAULT_EQUITY_LOT_SIZE, ZERO, AccountConfig, Config, normalize_ticker

from .common import (
    ASSIGNMENT_RE,
    FIXED_ASSETS_SECTION_RE,
    SECTION_HEADER_RE,
    AccountSnapshot,
    SyncError,
    format_decimal,
    format_toml_key,
)


def read_existing_etf_groups(raw_toml: str) -> dict[tuple[str, str], set[str]]:
    groups: dict[tuple[str, str], set[str]] = {}
    current: tuple[str, str] | None = None
    first_group: set[str] = set()
    blank_seen = second_seen = False

    def flush() -> None:
        if current is not None and first_group and second_seen:
            groups[current] = set(first_group)

    for line in raw_toml.splitlines():
        stripped = line.strip()
        if match := FIXED_ASSETS_SECTION_RE.fullmatch(stripped):
            flush()
            current, first_group, blank_seen, second_seen = (match.group(1), match.group(2)), set(), False, False
        elif SECTION_HEADER_RE.fullmatch(stripped):
            flush()
            current = None
        elif current is not None and not stripped:
            blank_seen = blank_seen or bool(first_group)
        elif current is not None and (assign := ASSIGNMENT_RE.match(stripped)):
            ticker = normalize_ticker(assign.group(1), allow_cash=True)
            if ticker != CASH:
                if blank_seen:
                    second_seen = True
                else:
                    first_group.add(ticker)
    flush()
    return groups


def _diff_mapping[V](
    old_map: Mapping[str, V],
    new_map: Mapping[str, V] | None,
    *,
    zero: V,
    fmt: Callable[[V], str],
    prefix: str = "",
) -> list[str]:
    if new_map is None:
        return []
    out: list[str] = []
    for key in sorted(old_map.keys() | new_map.keys()):
        before, after = old_map.get(key, zero), new_map.get(key, zero)
        if before == after:
            continue
        if not prefix.startswith("future "):
            if before == zero:
                out.append(f"+{prefix}{key}={fmt(after)}")
                continue
            if after == zero:
                out.append(f"-{prefix}{key} (was {fmt(before)})")
                continue
        out.append(f"{prefix}{key}: {fmt(before)} -> {fmt(after)}")
    return out


def apply_snapshot_to_account(
    broker: str,
    account_name: str,
    existing: AccountConfig,
    snapshot: AccountSnapshot,
    configured_futures: Sequence[str],
    *,
    prefix: str,
) -> tuple[AccountConfig, tuple[str, ...], list[str]]:
    if snapshot.positions is None:
        raise SyncError(f"{broker}.{account_name} positions were not loaded")
    if existing.money is not None:
        raise SyncError(f"{broker}.{account_name} uses explicit money; remove money to sync CASH and positions")

    notes: list[str] = []
    if broker == "robinhood" and snapshot.crypto is None:
        if existing.crypto:
            notes.append(
                f"{prefix}Note: Keeping existing {broker}.{account_name}.crypto "
                "(crypto holdings were not loaded in this HAR)."
            )
        elif snapshot.crypto_market_value != ZERO:
            notes.append(
                f"{prefix}Note: Robinhood Crypto balance (${snapshot.crypto_market_value:.2f}) detected, "
                "but nummus holdings were not loaded in this HAR."
            )

    new_futures: dict[str, int] | None = None
    if snapshot.futures is not None:
        if missing := sorted(snapshot.futures.keys() - set(configured_futures)):
            raise SyncError(f"Missing [instruments.futures.<SYMBOL>] definition(s) for: {', '.join(missing)}")
        new_futures = {sym: snapshot.futures[sym] for sym in configured_futures if sym in snapshot.futures}
    elif broker == "robinhood" and existing.futures:
        notes.append(
            f"{prefix}Note: Keeping existing {broker}.{account_name}.futures "
            "(futures positions were not loaded in this HAR)."
        )

    new_fixed: dict[str, Decimal] = {}
    if snapshot.cash != ZERO:
        new_fixed[CASH] = snapshot.cash
    new_fixed.update((t, snapshot.positions[t]) for t in sorted(snapshot.positions))

    new_deriv = (
        (snapshot.derivatives_equity if snapshot.derivatives_equity != ZERO else None)
        if snapshot.derivatives_equity is not None
        else existing.derivatives_equity
    )
    updated_crypto = (
        {sym: qty for sym, qty in sorted(snapshot.crypto.items()) if qty > ZERO}
        if snapshot.crypto is not None
        else dict(existing.crypto)
    )
    updated = existing.model_copy(
        update={
            "fixed_assets": new_fixed,
            "derivatives_equity": new_deriv,
            "futures": new_futures if new_futures is not None else dict(existing.futures),
            "crypto": updated_crypto,
        }
    )

    old_cash = existing.fixed_assets.get(CASH, ZERO)
    old_holdings = {t: s for t, s in existing.fixed_assets.items() if t != CASH and s > ZERO}
    old_crypto = {s: q for s, q in existing.crypto.items() if q > ZERO}
    changes: list[str] = []
    if old_cash != snapshot.cash:
        changes.append(f"CASH: {format_decimal(old_cash)} -> {format_decimal(snapshot.cash)}")
    if (existing.derivatives_equity or ZERO) != (new_deriv or ZERO):
        changes.append(
            f"derivatives_equity: {format_decimal(existing.derivatives_equity or ZERO)} -> "
            f"{format_decimal(new_deriv or ZERO)}"
        )
    changes.extend(_diff_mapping(old_holdings, snapshot.positions, zero=ZERO, fmt=format_decimal))
    changes.extend(_diff_mapping(existing.futures, new_futures, zero=0, fmt=str, prefix="future "))
    changes.extend(_diff_mapping(old_crypto, snapshot.crypto, zero=ZERO, fmt=format_decimal, prefix="crypto "))
    return updated, tuple(changes), notes


def _render_account_toml(
    broker: str,
    account_name: str,
    account: AccountConfig,
    configured_etfs: frozenset[str],
    etf_groups: Mapping[tuple[str, str], set[str]],
    *,
    include_policy: bool = True,
) -> list[str]:
    blocks: list[list[str]] = []
    prefix = f"accounts.{broker}.{account_name}"
    parent_lines: list[str] = []
    if account.money is not None:
        parent_lines.append(f"money = {format_decimal(account.money)}")
    if include_policy:
        if account.leverage_rate is not None:
            parent_lines.append(f"leverage_rate = {account.leverage_rate}")
        if account.leverage_amount is not None:
            parent_lines.append(f"leverage_amount = {format_decimal(account.leverage_amount)}")
        if account.leverage_mode != "max":
            parent_lines.append(f"leverage_mode = {json.dumps(account.leverage_mode)}")
        if not account.allow_purchases:
            parent_lines.append("allow_purchases = false")
    if account.derivatives_equity is not None:
        parent_lines.append(f"derivatives_equity = {format_decimal(account.derivatives_equity)}")
    if include_policy and account.blocked_assets:
        parent_lines.append(f"blocked_assets = {json.dumps(account.blocked_assets)}")

    if parent_lines or not (account.futures or account.crypto or account.fixed_assets):
        blocks.append([f"[{prefix}]", *parent_lines])
    if account.futures:
        blocks.append([f"[{prefix}.futures]", *(f"{format_toml_key(s)} = {c}" for s, c in account.futures.items())])
    if crypto_items := [(s, q) for s, q in sorted(account.crypto.items()) if q > ZERO]:
        blocks.append([f"[{prefix}.crypto]", *(f"{format_toml_key(s)} = {format_decimal(q)}" for s, q in crypto_items)])
    if account.fixed_assets:
        fixed_lines = [f"[{prefix}.fixed_assets]"]
        if CASH in account.fixed_assets:
            fixed_lines.append(f"CASH = {format_decimal(account.fixed_assets[CASH])}")
        holdings = {t: s for t, s in account.fixed_assets.items() if t != CASH}
        etf_set = configured_etfs | {t for group in etf_groups.values() for t in group}
        etfs = sorted(t for t in holdings if t in etf_set)
        equities = sorted(t for t in holdings if t not in etf_set)
        fixed_lines.extend(f"{format_toml_key(t)} = {format_decimal(holdings[t])}" for t in etfs)
        if etfs and equities:
            fixed_lines.append("")
        fixed_lines.extend(f"{format_toml_key(t)} = {format_decimal(holdings[t])}" for t in equities)
        blocks.append(fixed_lines)

    lines: list[str] = _join_blocks(blocks)
    return lines


def _join_blocks(blocks: Sequence[Sequence[str]]) -> list[str]:
    lines: list[str] = []
    for idx, block in enumerate(blocks):
        if idx > 0:
            lines.append("")
        lines.extend(block)
    return lines


def _join_sections(sections: Sequence[Sequence[str]]) -> str:
    return "\n".join(_join_blocks(sections)) + "\n"


def render_holdings_toml(config: Config, etf_groups: Mapping[tuple[str, str], set[str]]) -> str:
    etfs = frozenset(config.configured_etfs())
    return _join_sections(
        [
            _render_account_toml(broker, name, acct, etfs, etf_groups, include_policy=False)
            for broker, name, acct in config.iter_accounts()
        ]
    )


def render_config_toml(config: Config, etf_groups: Mapping[tuple[str, str], set[str]]) -> str:
    sections: list[list[str]] = []
    if config.strategy.equity_lot_size != DEFAULT_EQUITY_LOT_SIZE:
        sections.append(["[strategy]", f"equity_lot_size = {config.strategy.equity_lot_size}"])
    sections.append(["[strategy.core]", *(f"{format_toml_key(t)} = {w}" for t, w in config.strategy.core.items())])
    sat_lines = ["[strategy.satellite]"]
    seen_pos = added_gap = False
    for ticker, weight in config.strategy.satellite.items():
        if weight > 0:
            seen_pos = True
        elif seen_pos and not added_gap:
            sat_lines.append("")
            added_gap = True
        sat_lines.append(f"{format_toml_key(ticker)} = {weight}")
    sections.append(sat_lines)

    etfs = frozenset(config.configured_etfs())
    sections.extend(
        _render_account_toml(broker, name, acct, etfs, etf_groups) for broker, name, acct in config.iter_accounts()
    )
    if config.instruments.substitutions:
        sections.append(
            [
                "[instruments.substitutions]",
                *(f"{format_toml_key(s)} = {json.dumps(t)}" for s, t in config.instruments.substitutions.items()),
            ]
        )
    sections.extend(
        [
            [
                f"[instruments.futures.{format_toml_key(sym)}]",
                f"quote = {json.dumps(fut.quote)}",
                f"multiplier = {format_decimal(fut.multiplier)}",
                f"target = {json.dumps(fut.target)}",
            ]
            for sym, fut in config.instruments.futures.items()
        ]
    )
    return _join_sections(sections)
