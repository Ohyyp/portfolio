# Copyright Ohyyp 2026
# SPDX-License-Identifier: GPL-3.0-or-later

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import ROUND_CEILING, ROUND_DOWN, Decimal

from configuration import CASH, HUNDRED, ZERO, AccountConfig, Config, ConfigError, FutureConfig
from market_data import MarketQuote


@dataclass(frozen=True, slots=True)
class FuturePosition:
    symbol: str
    quote: str
    target: str
    contracts: int
    multiplier: Decimal
    price: Decimal

    @property
    def exposure(self) -> Decimal:
        return self.price * self.multiplier * self.contracts


class AccountState:
    __slots__ = (
        "base_money",
        "blocked_assets",
        "broker",
        "fixed_holdings",
        "free_cash",
        "futures",
        "holdings",
        "leverage_amount",
        "leverage_limit",
        "leverage_mode",
        "leverage_rate",
        "name",
    )

    def __init__(
        self,
        name: str,
        broker: str,
        config: AccountConfig,
        market_data: Mapping[str, MarketQuote],
        futures: Mapping[str, FutureConfig] | None = None,
    ) -> None:
        self.name = name
        self.broker = broker
        self.leverage_rate = config.leverage_rate or 0
        self.leverage_amount = config.leverage_amount or ZERO
        self.leverage_mode = config.leverage_mode
        self.blocked_assets = frozenset(config.blocked_assets)
        self.holdings = {ticker: shares for ticker, shares in config.fixed_assets.items() if ticker != CASH}
        self.fixed_holdings = self.holdings.copy()
        definitions = futures or {}
        self.futures = tuple(
            FuturePosition(
                symbol,
                definitions[symbol].quote,
                definitions[symbol].target,
                contracts,
                definitions[symbol].multiplier,
                market_data[definitions[symbol].quote].price,
            )
            for symbol, contracts in config.futures.items()
        )

        fixed_value = sum(
            (shares * market_data[ticker].price for ticker, shares in self.holdings.items() if shares > ZERO), ZERO
        )
        self.base_money = (
            config.money if config.money is not None else fixed_value + config.fixed_assets.get(CASH, ZERO)
        )
        if self.base_money < ZERO:
            raise ConfigError(f"Net account equity cannot be negative: {broker}.{name}")
        self.leverage_limit = ZERO
        self.free_cash = self.base_money - fixed_value


def apply_portfolio_leverage(account_states: Sequence[AccountState]) -> None:
    leveraged_account = next(
        (state for state in account_states if state.leverage_rate > 0 or state.leverage_amount > ZERO),
        None,
    )
    if leveraged_account is None:
        return
    if leveraged_account.leverage_amount > ZERO:
        leveraged_account.leverage_limit = leveraged_account.leverage_amount
    else:
        portfolio_base_money = sum((state.base_money for state in account_states), ZERO)
        leverage_ratio = Decimal(leveraged_account.leverage_rate) / HUNDRED
        leveraged_account.leverage_limit = portfolio_base_money * leverage_ratio


def calculate_satellite_targets(config: Config, total_money: Decimal) -> dict[str, Decimal]:
    return {ticker: total_money * percentage / HUNDRED for ticker, percentage in config.strategy.satellite.items()}


def equity_owners(
    account_states: Sequence[AccountState], market_data: Mapping[str, MarketQuote]
) -> dict[str, AccountState]:
    owners: dict[str, AccountState] = {}
    for state in account_states:
        for ticker, shares in state.holdings.items():
            if shares <= ZERO or market_data[ticker].is_etf:
                continue
            if ticker in owners:
                previous = owners[ticker]
                raise ConfigError(
                    f"Equity {ticker} is held in multiple accounts: "
                    f"{previous.broker}.{previous.name}, {state.broker}.{state.name}"
                )
            owners[ticker] = state
    return owners


def share_capacity(state: AccountState, price: Decimal) -> int:
    available = state.free_cash + state.leverage_limit
    if available <= ZERO:
        return 0
    rounding = ROUND_CEILING if state.leverage_mode == "min" and state.leverage_limit > ZERO else ROUND_DOWN
    return int((available / price).to_integral_value(rounding=rounding))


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
    purchases: dict[str, int] = {}
    for ticker, target in targets.items():
        equivalents = {
            ticker,
            *(source for source, target in config.instruments.substitutions.items() if target == ticker),
        }
        held_shares = sum(
            (state.holdings.get(symbol, ZERO) for state in account_states for symbol in equivalents), ZERO
        )
        deficit = max(target - holding_values[ticker], ZERO)
        shares = max(
            int((deficit / market_data[ticker].price).to_integral_value(rounding=ROUND_CEILING)),
            int(held_shares < 1),
        )
        if shares:
            purchases[ticker] = shares
    distribute_shares(purchases, account_states, market_data, config.instruments.substitutions)
    return targets


def compute_holding_values(
    account_states: Sequence[AccountState],
    market_data: Mapping[str, MarketQuote],
) -> dict[str, Decimal]:
    holding_values = dict.fromkeys(market_data, ZERO)
    for state in account_states:
        for ticker, shares in state.holdings.items():
            if shares > ZERO:
                holding_values[ticker] += shares * market_data[ticker].price
    return holding_values


def compute_target_holding_values(
    targets: Mapping[str, object],
    holding_values: Mapping[str, Decimal],
    substitutions: Mapping[str, str],
    account_states: Sequence[AccountState] = (),
) -> dict[str, Decimal]:
    values = {ticker: holding_values.get(ticker, ZERO) for ticker in targets}
    for substitute, target in substitutions.items():
        if target in values:
            values[target] += holding_values.get(substitute, ZERO)
    for state in account_states:
        for future in state.futures:
            if future.target in values:
                values[future.target] += future.exposure
    return values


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


def distribute_shares(
    purchases: Mapping[str, int],
    account_states: Sequence[AccountState],
    market_data: Mapping[str, MarketQuote],
    substitutions: Mapping[str, str] | None = None,
) -> None:
    substitutions = substitutions or {}
    owners = equity_owners(account_states, market_data)
    for ticker in purchases:
        price = market_data[ticker].price
        remaining = purchases[ticker]
        equivalent_tickers = {ticker, *(substitute for substitute, target in substitutions.items() if target == ticker)}
        eligible_accounts = [state for state in account_states if ticker not in state.blocked_assets]
        if not market_data[ticker].is_etf:
            if ticker in owners:
                owner = owners[ticker]
                candidates = [owner] if owner in eligible_accounts else []
            else:
                candidates = (
                    [max(eligible_accounts, key=lambda state: min(remaining, share_capacity(state, price)))]
                    if eligible_accounts
                    else []
                )
        else:
            holders = [
                state
                for state in eligible_accounts
                if any(state.holdings.get(equivalent, ZERO) > ZERO for equivalent in equivalent_tickers)
            ]
            non_holders = [state for state in eligible_accounts if state not in holders]
            candidates = [
                state
                for group in (holders, non_holders)
                for state in sorted(group, key=lambda state: -min(remaining, share_capacity(state, price)))
            ]

        for state in candidates:
            if remaining <= 0:
                break
            shares = min(remaining, share_capacity(state, price))
            if shares <= 0:
                continue
            state.holdings[ticker] = state.holdings.get(ticker, ZERO) + shares
            state.free_cash -= price * shares
            remaining -= shares
            if not market_data[ticker].is_etf:
                owners[ticker] = state


def calculate_core_targets(
    account_states: Sequence[AccountState],
    core: Mapping[str, int],
    market_data: Mapping[str, MarketQuote],
    substitutions: Mapping[str, str] | None = None,
) -> tuple[dict[str, Decimal], dict[str, Decimal]]:
    holding_values = compute_holding_values(account_states, market_data)
    target_holding_values = compute_target_holding_values(core, holding_values, substitutions or {}, account_states)
    remaining_buying_power = sum((max(state.free_cash + state.leverage_limit, ZERO) for state in account_states), ZERO)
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
    eligible = [
        ticker
        for ticker, weight in (*config.strategy.satellite.items(), *config.strategy.core.items())
        if weight > 0 and ticker not in borrower.blocked_assets and owners.get(ticker, borrower) is borrower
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
            reassign_purchase(ticker, shares, donor, borrower, price)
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
        price = market_data[ticker].price
        deviation = grouped_values[ticker] - target_values[ticker]
        gap = borrower.free_cash + borrower.leverage_limit
        new_position = borrower.holdings.get(ticker, ZERO) <= ZERO
        return new_position, price * (2 * deviation + price), max(price - gap, ZERO)

    while borrower.free_cash > -borrower.leverage_limit:
        ticker = min(eligible, key=score)
        price = market_data[ticker].price
        borrower.holdings[ticker] = borrower.holdings.get(ticker, ZERO) + 1
        borrower.free_cash -= price
        grouped_values[ticker] += price


def reassign_purchase(ticker: str, shares: int, donor: AccountState, borrower: AccountState, price: Decimal) -> None:
    donor.holdings[ticker] -= shares
    donor.free_cash += price * shares
    borrower.holdings[ticker] = borrower.holdings.get(ticker, ZERO) + shares
    borrower.free_cash -= price * shares
