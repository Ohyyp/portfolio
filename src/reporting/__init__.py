# Copyright Ohyyp 2026
# SPDX-License-Identifier: GPL-3.0-or-later

from collections.abc import Collection, Mapping, Sequence
from decimal import Decimal

from allocation import AccountState
from configuration import ZERO
from market_data import MarketQuote

from .formatting import (
    account_value as account_value,
)
from .formatting import (
    format_identifier,
    format_percentage,
    partition_holdings,
    percentage,
    portfolio_totals,
)
from .formatting import (
    format_money as format_money,
)
from .formatting import (
    format_price_highs as format_price_highs,
)
from .formatting import (
    format_shares as format_shares,
)
from .markdown import print_exposure_report, print_planned_purchases, print_section
from .shareable import (
    build_shareable_snapshot as build_shareable_snapshot,
)
from .shareable import (
    print_shareable_report,
)


def _print_asset_blocks(
    holdings: Mapping[str, Decimal],
    crypto: Mapping[str, Decimal],
    states: Sequence[AccountState],
    market_data: Mapping[str, MarketQuote],
    account_total: Decimal | None,
    portfolio_total: Decimal,
    substitutions: Mapping[str, str],
) -> None:
    etfs, equities = partition_holdings(holdings, market_data)
    print_section("ETFs", etfs, market_data, account_total, portfolio_total, substitutions)
    print_section("Equities", equities, market_data, account_total, portfolio_total, substitutions)
    print_section("Crypto", crypto, market_data, account_total, portfolio_total, substitutions)
    print_exposure_report(states, market_data, substitutions, portfolio_total, account=account_total is not None)


def print_report(
    account_states: Sequence[AccountState],
    market_data: Mapping[str, MarketQuote],
    *,
    substitutions: Mapping[str, str] | None = None,
    core_tickers: Collection[str] = (),
    shareable: bool = False,
) -> None:
    substitutions = substitutions or {}
    if shareable:
        print_shareable_report(account_states, market_data, substitutions, core_tickers)
        return

    account_totals = [account_value(state, market_data) for state in account_states]
    portfolio_total, invested_total, _, futures_notional = portfolio_totals(account_states, market_data)
    gross_exposure = invested_total + futures_notional
    spot_note = (
        f" · **Spot:** {format_percentage(percentage(invested_total, portfolio_total))}"
        if futures_notional > ZERO
        else ""
    )
    portfolio_cash = sum((state.free_cash for state in account_states), ZERO)
    portfolio_derivatives = sum((state.derivatives_equity for state in account_states), ZERO)
    deriv_note = (
        f" · **Derivatives equity:** {format_money(portfolio_derivatives)}" if portfolio_derivatives != ZERO else ""
    )

    print("# Portfolio Allocation\n\n## Portfolio\n")
    print(
        f"**Equity:** {format_money(portfolio_total)} · "
        f"**Gross exposure:** {format_percentage(percentage(gross_exposure, portfolio_total))}{spot_note} · "
        f"**Cash:** {format_money(portfolio_cash)}{deriv_note}"
    )
    print_planned_purchases(account_states, market_data)

    portfolio_holdings: dict[str, Decimal] = {}
    portfolio_crypto: dict[str, Decimal] = {}
    for state in account_states:
        for ticker, shares in state.holdings.items():
            if shares > ZERO:
                portfolio_holdings[ticker] = portfolio_holdings.get(ticker, ZERO) + shares
        for symbol, quantity in state.crypto.items():
            if quantity > ZERO:
                portfolio_crypto[symbol] = portfolio_crypto.get(symbol, ZERO) + quantity
    _print_asset_blocks(
        portfolio_holdings, portfolio_crypto, account_states, market_data, None, portfolio_total, substitutions
    )

    for state, account_total in zip(account_states, account_totals, strict=True):
        print(f"\n## {format_identifier(state.broker)} · {format_identifier(state.name)}\n")
        summary = [f"**Equity:** {format_money(account_total)}", f"**Cash:** {format_money(state.free_cash)}"]
        if state.derivatives_equity != ZERO:
            summary.append(f"**Derivatives equity:** {format_money(state.derivatives_equity)}")
        if state.leverage_limit > ZERO:
            budget = (
                f"{state.leverage_rate}% ({format_money(state.leverage_limit)})"
                if state.leverage_rate > 0
                else format_money(state.leverage_limit)
            )
            summary.extend(
                (
                    f"**Leverage {'minimum' if state.leverage_mode == 'min' else 'maximum'}:** {budget}",
                    f"**Borrowed:** {format_money(state.borrowed)}",
                )
            )
        elif state.borrowed > ZERO:
            summary.append(f"**Borrowed:** {format_money(state.borrowed)}")
        if state.blocked_assets:
            summary.append(f"**Blocked purchases:** {', '.join(sorted(state.blocked_assets))}")
        if not state.allow_purchases:
            summary.append("**Purchases:** disabled")
        print(" · ".join(summary))
        _print_asset_blocks(
            state.holdings, state.crypto, [state], market_data, account_total, portfolio_total, substitutions
        )
