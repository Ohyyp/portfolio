# Copyright Ohyyp 2026
# SPDX-License-Identifier: GPL-3.0-or-later

from collections.abc import Mapping, Sequence
from decimal import ROUND_DOWN, ROUND_FLOOR, ROUND_HALF_UP, Decimal

from allocation import AccountState, FuturePosition, compute_holding_values
from configuration import HUNDRED, ZERO, crypto_quote_ticker
from market_data import MarketQuote

MONEY_QUANTUM = Decimal("0.01")
SHARE_QUANTUM = Decimal("0.001")
CRYPTO_QUANTUM = Decimal("0.00000001")
PERCENTAGE_QUANTUM = Decimal("0.01")
MISSING_VALUE = "—"
ACCOUNT_TERMS = {"401k": "401(k)", "hsa": "HSA", "ira": "IRA"}


def truncate_money(value: Decimal) -> Decimal:
    return value.quantize(MONEY_QUANTUM, rounding=ROUND_DOWN)


def format_money(value: Decimal) -> str:
    truncated = truncate_money(value)
    if truncated == ZERO:
        return "$0.00"
    return f"-${abs(truncated):,.2f}" if truncated < ZERO else f"${truncated:,.2f}"


def format_identifier(value: str) -> str:
    return " ".join(ACCOUNT_TERMS.get(part, part.title()) for part in value.split("_"))


def escape_markdown(value: str) -> str:
    return " ".join(value.replace("|", "\\|").split())


def partition_holdings(
    holdings: Mapping[str, Decimal], market_data: Mapping[str, MarketQuote]
) -> tuple[dict[str, Decimal], dict[str, Decimal]]:
    etfs: dict[str, Decimal] = {}
    equities: dict[str, Decimal] = {}
    for ticker, shares in holdings.items():
        if shares > ZERO:
            (etfs if market_data[ticker].is_etf else equities)[ticker] = shares
    return etfs, equities


def format_shares(shares: Decimal) -> str:
    if shares == shares.to_integral_value():
        return str(int(shares))
    return f"{shares.quantize(SHARE_QUANTUM, rounding=ROUND_HALF_UP):.3f}"


def format_crypto_quantity(quantity: Decimal) -> str:
    if quantity == quantity.to_integral_value():
        return str(int(quantity))
    rounded = quantity.quantize(CRYPTO_QUANTUM, rounding=ROUND_HALF_UP)
    if rounded == rounded.to_integral_value():
        return str(int(rounded)) if rounded > ZERO else "0.00000000"
    return format(rounded.normalize(), "f")


def crypto_holdings_values(
    states: Sequence[AccountState], market_data: Mapping[str, MarketQuote]
) -> dict[str, Decimal]:
    values: dict[str, Decimal] = {}
    for state in states:
        for symbol, quantity in state.crypto.items():
            if quantity > ZERO:
                values[symbol] = values.get(symbol, ZERO) + quantity * market_data[crypto_quote_ticker(symbol)].price
    return values


def account_value(state: AccountState, market_data: Mapping[str, MarketQuote]) -> Decimal:
    return state.equity(market_data)


def portfolio_totals(
    states: Sequence[AccountState], market_data: Mapping[str, MarketQuote]
) -> tuple[Decimal, Decimal, Decimal, Decimal]:
    return (
        sum((state.equity(market_data) for state in states), ZERO),
        sum((state.invested_value(market_data) for state in states), ZERO),
        sum((state.borrowed for state in states), ZERO),
        sum((future.exposure for state in states for future in state.futures), ZERO),
    )


def group_futures(states: Sequence[AccountState]) -> dict[str, tuple[FuturePosition, int, Decimal]]:
    grouped: dict[str, tuple[FuturePosition, int, Decimal]] = {}
    for state in states:
        for future in state.futures:
            _, contracts, notional = grouped.get(future.symbol, (future, 0, ZERO))
            grouped[future.symbol] = (future, contracts + future.contracts, notional + future.exposure)
    return grouped


def exposure_by_target(
    states: Sequence[AccountState],
    market_data: Mapping[str, MarketQuote],
    substitutions: Mapping[str, str],
) -> tuple[dict[str, Decimal], dict[str, Decimal]]:
    sec_vals: dict[str, Decimal] = {}
    fut_vals: dict[str, Decimal] = {}
    for ticker, value in compute_holding_values(states, market_data).items():
        if value > ZERO:
            target = substitutions.get(ticker, ticker)
            sec_vals[target] = sec_vals.get(target, ZERO) + value
    for state in states:
        for future in state.futures:
            fut_vals[future.target] = fut_vals.get(future.target, ZERO) + future.exposure
    for symbol, value in crypto_holdings_values(states, market_data).items():
        if value > ZERO:
            target = crypto_quote_ticker(symbol) if symbol in sec_vals or symbol in fut_vals else symbol
            sec_vals[target] = sec_vals.get(target, ZERO) + value
    return sec_vals, fut_vals


def percentage(value: Decimal, total: Decimal) -> Decimal:
    return value / total * HUNDRED if total > ZERO else ZERO


def apportioned_percentages(values: Sequence[Decimal]) -> list[Decimal]:
    total = sum(values, ZERO)
    if total <= ZERO:
        return [ZERO] * len(values)
    exact = [percentage(value, total) for value in values]
    result = [value.quantize(PERCENTAGE_QUANTUM, rounding=ROUND_FLOOR) for value in exact]
    remainder = int((HUNDRED - sum(result, ZERO)) / PERCENTAGE_QUANTUM)
    for index in sorted(range(len(values)), key=lambda i: (-(exact[i] - result[i]), i))[:remainder]:
        result[index] += PERCENTAGE_QUANTUM
    return result


def format_percentage(value: Decimal) -> str:
    return f"{value:.2f}%"


def format_ratio(value: Decimal | None) -> str:
    return format_percentage(value * HUNDRED) if value is not None else MISSING_VALUE


def format_market_cap(value: Decimal | None) -> str:
    if value is None:
        return MISSING_VALUE
    for scale, suffix in (
        (Decimal("1000000000000"), "T"),
        (Decimal("1000000000"), "B"),
        (Decimal("1000000"), "M"),
    ):
        if value >= scale:
            return f"${truncate_money(value / scale):,.2f}{suffix}"
    return format_money(value)


def drawdown_ratio(price: Decimal, high: Decimal | None) -> Decimal | None:
    return min(price / high - 1, ZERO) if high is not None and high > ZERO else None


def price_high_cells(quote: MarketQuote) -> tuple[str, str, str]:
    ath = format_money(quote.all_time_high) if quote.all_time_high is not None else MISSING_VALUE
    return (
        ath,
        format_ratio(drawdown_ratio(quote.price, quote.all_time_high)),
        format_ratio(drawdown_ratio(quote.price, quote.ytd_high)),
    )


def format_price_highs(quote: MarketQuote) -> str:
    return f" {' | '.join(price_high_cells(quote))} |"
