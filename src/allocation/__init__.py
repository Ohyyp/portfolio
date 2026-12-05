# Copyright Ohyyp 2026
# SPDX-License-Identifier: GPL-3.0-or-later

from collections.abc import Mapping, Sequence
from decimal import ROUND_CEILING, Decimal

from configuration import HUNDRED, ZERO, Config, ConfigError
from market_data import MarketQuote

from .state import AccountState as AccountState
from .state import FuturePosition as FuturePosition
from .state import _equity_lot_request, equivalent_tickers
from .state import apply_portfolio_leverage as apply_portfolio_leverage
from .state import compute_holding_values as compute_holding_values
from .state import compute_target_holding_values as compute_target_holding_values
from .state import distribute_shares as distribute_shares
from .state import equity_owners as equity_owners
from .state import share_capacity as share_capacity


def calculate_satellite_targets(config: Config, total_money: Decimal) -> dict[str, Decimal]:
    return {ticker: total_money * percentage / HUNDRED for ticker, percentage in config.strategy.satellite.items()}


def allocate_satellite(
    account_states: Sequence[AccountState],
    config: Config,
    market_data: Mapping[str, MarketQuote],
    total_money: Decimal,
) -> dict[str, Decimal]:
    targets = calculate_satellite_targets(config, total_money)
    holding_values = compute_target_holding_values(
        targets, compute_holding_values(account_states, market_data), config.instruments.substitutions, account_states
    )
    lot_size = config.strategy.equity_lot_size
    purchases: dict[str, int] = {}
    for ticker, target in targets.items():
        equivalents = equivalent_tickers(ticker, config.instruments.substitutions)
        held_shares = sum(
            (state.holdings.get(symbol, ZERO) for state in account_states for symbol in equivalents), ZERO
        )
        deficit = max(target - holding_values[ticker], ZERO)
        raw_shares = max(
            int((deficit / market_data[ticker].price).to_integral_value(rounding=ROUND_CEILING)),
            int(held_shares < 1),
        )
        shares = raw_shares if market_data[ticker].is_etf else _equity_lot_request(held_shares, raw_shares, lot_size)
        if shares:
            purchases[ticker] = shares
    distribute_shares(
        purchases, account_states, market_data, config.instruments.substitutions, equity_lot_size=lot_size
    )
    return targets


def determine_buy_shares(
    target_values: Mapping[str, Decimal],
    holding_values: Mapping[str, Decimal],
    market_data: Mapping[str, MarketQuote],
) -> dict[str, int]:
    purchases: dict[str, int] = {}
    for ticker, target_value in target_values.items():
        deficit = target_value - holding_values.get(ticker, ZERO)
        if deficit <= ZERO:
            continue
        shares = int(deficit / market_data[ticker].price)
        if shares > 0:
            purchases[ticker] = shares
    return purchases


def calculate_core_targets(
    account_states: Sequence[AccountState],
    core: Mapping[str, int],
    market_data: Mapping[str, MarketQuote],
    substitutions: Mapping[str, str] | None = None,
) -> tuple[dict[str, Decimal], dict[str, Decimal]]:
    holding_values = compute_holding_values(account_states, market_data)
    target_holding_values = compute_target_holding_values(core, holding_values, substitutions or {}, account_states)
    remaining_buying_power = sum(
        (max(state.free_cash + state.leverage_limit, ZERO) for state in account_states if state.allow_purchases), ZERO
    )
    core_value = remaining_buying_power + sum(target_holding_values.values(), ZERO)
    targets = {ticker: target_holding_values[ticker] for ticker, percentage in core.items() if percentage == 0}
    active = {ticker: Decimal(percentage) for ticker, percentage in core.items() if percentage > 0}
    remaining_value = core_value - sum(targets.values(), ZERO)
    while active:
        weight_total = sum(active.values(), ZERO)
        provisional: dict[str, Decimal] = {}
        allocated = ZERO
        for index, (ticker, weight) in enumerate(active.items()):
            target = (
                remaining_value - allocated if index == len(active) - 1 else remaining_value * weight / weight_total
            )
            provisional[ticker] = target
            allocated += target
        overweight = [ticker for ticker in active if target_holding_values[ticker] > provisional[ticker]]
        if not overweight:
            targets.update(provisional)
            break
        for ticker in overweight:
            targets[ticker] = target_holding_values[ticker]
            remaining_value -= targets[ticker]
            del active[ticker]

    ordered_targets = {ticker: targets[ticker] for ticker in core}
    final_ticker = next(
        (ticker for ticker in reversed(ordered_targets) if ordered_targets[ticker] > target_holding_values[ticker]),
        None,
    )
    if final_ticker is not None:
        ordered_targets = {ticker: target for ticker, target in ordered_targets.items() if ticker != final_ticker}
        ordered_targets[final_ticker] = core_value - sum(ordered_targets.values(), ZERO)
    return ordered_targets, target_holding_values


def allocate_core(
    account_states: Sequence[AccountState],
    core: Mapping[str, int],
    market_data: Mapping[str, MarketQuote],
    substitutions: Mapping[str, str] | None = None,
) -> dict[str, Decimal]:
    substitutions = substitutions or {}
    target_values, holding_values = calculate_core_targets(account_states, core, market_data, substitutions)
    unordered_purchases = determine_buy_shares(target_values, holding_values, market_data)
    purchases = {ticker: unordered_purchases[ticker] for ticker in core if ticker in unordered_purchases}
    distribute_shares(purchases, account_states, market_data, substitutions)
    return target_values


def enforce_minimum_leverage(
    account_states: Sequence[AccountState],
    config: Config,
    market_data: Mapping[str, MarketQuote],
    target_values: Mapping[str, Decimal],
) -> None:
    borrower = next(
        (state for state in account_states if state.leverage_mode == "min" and state.leverage_limit > ZERO),
        None,
    )
    if borrower is None or borrower.free_cash <= -borrower.leverage_limit:
        return
    owners = equity_owners(account_states, market_data)
    movable_assets = [
        ticker
        for ticker in (
            *config.strategy.satellite,
            *(ticker for ticker, weight in config.strategy.core.items() if weight > 0),
        )
        if ticker not in borrower.blocked_assets
    ]
    lot_size = config.strategy.equity_lot_size

    def step_for(ticker: str) -> int | None:
        if market_data[ticker].is_etf or lot_size <= 1:
            return 1
        held = borrower.holdings.get(ticker, ZERO)
        if held != held.to_integral_value():
            return None
        return lot_size - (int(held) % lot_size)

    eligible = [
        ticker
        for ticker, weight in (*config.strategy.satellite.items(), *config.strategy.core.items())
        if weight > 0
        and ticker not in borrower.blocked_assets
        and owners.get(ticker, borrower) is borrower
        and step_for(ticker) is not None
    ]
    relocations = [
        (ticker, state)
        for ticker in movable_assets
        for state in account_states
        if state is not borrower
        and state.holdings.get(ticker, ZERO) > state.fixed_holdings.get(ticker, ZERO)
        and market_data[ticker].is_etf
    ]
    for ticker, donor in relocations:
        gap = borrower.free_cash + borrower.leverage_limit
        price = market_data[ticker].price
        movable = int(donor.holdings[ticker] - donor.fixed_holdings.get(ticker, ZERO))
        shares = min(movable, int((gap / price).to_integral_value(rounding=ROUND_CEILING)))
        if shares > 0:
            donor.holdings[ticker] -= shares
            donor.free_cash += price * shares
            borrower.holdings[ticker] = borrower.holdings.get(ticker, ZERO) + shares
            borrower.free_cash -= price * shares
        if borrower.free_cash <= -borrower.leverage_limit:
            return

    if not eligible:
        raise ConfigError(
            "Cannot satisfy minimum borrowing: no eligible asset under blocked-purchase and equity-ownership rules"
        )

    grouped_values = compute_target_holding_values(
        target_values,
        compute_holding_values(account_states, market_data),
        config.instruments.substitutions,
        account_states,
    )

    def score(ticker: str) -> tuple[bool, Decimal, Decimal]:
        step = step_for(ticker)
        assert step is not None
        cost = market_data[ticker].price * step
        deviation = grouped_values[ticker] - target_values[ticker]
        gap = borrower.free_cash + borrower.leverage_limit
        return borrower.holdings.get(ticker, ZERO) <= ZERO, cost * (2 * deviation + cost), max(cost - gap, ZERO)

    while borrower.free_cash > -borrower.leverage_limit:
        ticker = min(eligible, key=score)
        step = step_for(ticker)
        assert step is not None
        cost = market_data[ticker].price * step
        borrower.holdings[ticker] = borrower.holdings.get(ticker, ZERO) + step
        borrower.free_cash -= cost
        grouped_values[ticker] += cost
