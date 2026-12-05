# Copyright Ohyyp 2026
# SPDX-License-Identifier: GPL-3.0-or-later

from collections.abc import Mapping, Sequence
from decimal import Decimal

from allocation import AccountState
from configuration import ZERO, crypto_quote_ticker
from market_data import MarketQuote

from .formatting import (
    MISSING_VALUE,
    escape_markdown,
    exposure_by_target,
    format_crypto_quantity,
    format_identifier,
    format_market_cap,
    format_money,
    format_percentage,
    format_ratio,
    format_shares,
    group_futures,
    percentage,
    portfolio_totals,
    price_high_cells,
)


def _print_table(columns: Sequence[tuple[str, str]], rows: Sequence[Sequence[str]]) -> None:
    print("| " + " | ".join(header for header, _ in columns) + " |")
    print("| " + " | ".join(align for _, align in columns) + " |")
    for row in rows:
        print("| " + " | ".join(row) + " |")


def print_section(
    title: str,
    assets: Mapping[str, Decimal],
    market_data: Mapping[str, MarketQuote],
    account_total: Decimal | None,
    portfolio_total: Decimal,
    substitutions: Mapping[str, str],
) -> None:
    is_crypto = title == "Crypto"
    entries = sorted(
        (
            (ticker, shares, shares * market_data[crypto_quote_ticker(ticker) if is_crypto else ticker].price)
            for ticker, shares in assets.items()
            if shares > ZERO
        ),
        key=(lambda item: (-item[2], item[0])) if is_crypto else (lambda item: -item[2]),
    )
    if not entries:
        return

    print(f"\n### {title}\n")
    section_value = sum((value for _, _, value in entries), ZERO)
    summary = [f"**Section value:** {format_money(section_value)}"]
    if account_total is not None:
        pct = format_percentage(percentage(section_value, account_total)) if account_total > ZERO else MISSING_VALUE
        summary.append(f"**Account:** {pct}")
    summary.append(f"**Portfolio:** {format_percentage(percentage(section_value, portfolio_total))}")
    print(" · ".join(summary) + "\n")

    columns: list[tuple[str, str]] = [
        ("Ticker", ":---"),
        ("Name", ":---"),
        ("Price", "---:"),
        ("Quantity" if is_crypto else "Shares", "---:"),
        ("Value", "---:"),
    ]
    if title == "ETFs":
        columns.extend([("Expense Ratio", "---:"), ("Category", ":---"), ("Counts Toward", ":---")])
    elif not is_crypto:
        columns.extend([("Market Cap", "---:"), ("1Y Change", "---:")])
    if account_total is not None:
        columns.append(("Account", "---:"))
    columns.extend([("Portfolio", "---:"), ("ATH", "---:"), ("ATH Drawdown", "---:"), ("YTD High Drawdown", "---:")])

    rows: list[list[str]] = []
    for ticker, shares, value in entries:
        quote = market_data[crypto_quote_ticker(ticker) if is_crypto else ticker]
        row = [
            ticker,
            escape_markdown(quote.name or ticker),
            format_money(quote.price),
            format_crypto_quantity(shares) if is_crypto else format_shares(shares),
            format_money(value),
        ]
        if title == "ETFs":
            category = escape_markdown(quote.category) if quote.category else MISSING_VALUE
            row.extend([format_ratio(quote.expense_ratio), category, substitutions.get(ticker, MISSING_VALUE)])
        elif not is_crypto:
            row.extend([format_market_cap(quote.market_cap), format_ratio(quote.year_change)])
        if account_total is not None:
            row.append(format_percentage(percentage(value, account_total)) if account_total > ZERO else MISSING_VALUE)
        row.append(format_percentage(percentage(value, portfolio_total)))
        row.extend(price_high_cells(quote))
        rows.append(row)
    _print_table(columns, rows)


def print_exposure_report(
    states: Sequence[AccountState],
    market_data: Mapping[str, MarketQuote],
    substitutions: Mapping[str, str],
    portfolio_total: Decimal,
    *,
    account: bool = False,
) -> None:
    equity, securities, debt, notional = portfolio_totals(states, market_data)

    def rate(value: Decimal) -> str:
        return format_percentage(percentage(value, equity)) if equity > ZERO else MISSING_VALUE

    print("\n### Assets and Exposure\n")
    _print_table(
        [("Metric", ":---"), ("Amount", "---:"), ("Equity %", "---:")],
        [
            [label, format_money(val), rate(val)]
            for label, val in (
                ("Net equity", equity),
                ("Total assets", equity + debt),
                ("Borrowing / equity", debt),
                ("Futures exposure", notional),
                ("Exposure / equity", securities + notional),
            )
        ],
    )
    grouped = group_futures(states)
    if not grouped:
        return

    print("\n### Futures\n")
    _print_table(
        [
            ("Symbol", ":---"),
            ("Quote", ":---"),
            ("Price", "---:"),
            ("Multiplier", "---:"),
            ("Counts Toward", ":---"),
            ("Contracts", "---:"),
            ("Notional", "---:"),
            *(("Account", "---:"),) * account,
            ("Portfolio", "---:"),
        ],
        [
            [
                escape_markdown(symbol),
                escape_markdown(future.quote),
                format_money(future.price),
                str(future.multiplier),
                escape_markdown(future.target),
                str(contracts),
                format_money(value),
                *(rate(value),) * account,
                format_percentage(percentage(value, portfolio_total)),
            ]
            for symbol, (future, contracts, value) in grouped.items()
        ],
    )

    sec_vals, fut_vals = exposure_by_target(states, market_data, substitutions)
    targets = {t: sec_vals.get(t, ZERO) + fut_vals.get(t, ZERO) for t in set(sec_vals) | set(fut_vals)}
    print("\n### Exposure by Target\n")
    _print_table(
        [("Target", ":---"), ("Exposure", "---:"), *(("Account", "---:"),) * account, ("Portfolio", "---:")],
        [
            [
                escape_markdown(target),
                format_money(value),
                *(rate(value),) * account,
                format_percentage(percentage(value, portfolio_total)),
            ]
            for target, value in sorted(targets.items(), key=lambda item: (-item[1], item[0]))
        ],
    )


def print_planned_purchases(account_states: Sequence[AccountState], market_data: Mapping[str, MarketQuote]) -> None:
    trades: list[tuple[str, str, MarketQuote, Decimal, Decimal]] = []
    for state in account_states:
        account_label = f"{format_identifier(state.broker)} · {format_identifier(state.name)}"
        account_trades = [
            (ticker, market_data[ticker], bought, bought * market_data[ticker].price)
            for ticker, shares in state.holdings.items()
            if (bought := shares - state.fixed_holdings.get(ticker, ZERO)) > ZERO
        ]
        account_trades.sort(key=lambda item: (-item[3], item[0]))
        trades.extend((account_label, *item) for item in account_trades)
    if not trades:
        return

    print("\n### Planned Purchases\n")
    print(f"**Total planned purchases:** {format_money(sum((cost for _, _, _, _, cost in trades), ZERO))}\n")
    _print_table(
        [
            ("Account", ":---"),
            ("Ticker", ":---"),
            ("Name", ":---"),
            ("Price", "---:"),
            ("Buy Shares", "---:"),
            ("Est. Cost", "---:"),
        ],
        [
            [
                acct,
                ticker,
                escape_markdown(quote.name or ticker),
                format_money(quote.price),
                format_shares(bought),
                format_money(cost),
            ]
            for acct, ticker, quote, bought, cost in trades
        ],
    )
