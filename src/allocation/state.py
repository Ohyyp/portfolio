# Copyright Ohyyp 2026
# SPDX-License-Identifier: GPL-3.0-or-later

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import ROUND_CEILING, ROUND_DOWN, Decimal

from configuration import CASH, HUNDRED, ZERO, AccountConfig, ConfigError, FutureConfig, crypto_quote_ticker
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
        "allow_purchases",
        "base_money",
        "blocked_assets",
        "broker",
        "crypto",
        "derivatives_equity",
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
        self.allow_purchases = config.allow_purchases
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
        self.derivatives_equity = config.derivatives_equity or ZERO
        self.crypto = {symbol: quantity for symbol, quantity in config.crypto.items() if quantity > ZERO}
        invested = self.invested_value(market_data)
        cash = config.fixed_assets.get(CASH, ZERO) if config.money is None else config.money - invested
        self.base_money = invested + cash + self.derivatives_equity
        self.free_cash = cash
        if self.base_money < ZERO:
            raise ConfigError(f"Net account equity cannot be negative: {broker}.{name}")
        self.leverage_limit = ZERO

    def invested_value(self, market_data: Mapping[str, MarketQuote]) -> Decimal:
        securities = sum((shares * market_data[t].price for t, shares in self.holdings.items() if shares > ZERO), ZERO)
        crypto = sum((qty * market_data[crypto_quote_ticker(s)].price for s, qty in self.crypto.items()), ZERO)
        return securities + crypto

    def equity(self, market_data: Mapping[str, MarketQuote]) -> Decimal:
        return self.invested_value(market_data) + self.free_cash + self.derivatives_equity

    @property
    def borrowed(self) -> Decimal:
        return max(-self.free_cash, ZERO)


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
    if not state.allow_purchases:
        return 0
    available = state.free_cash + state.leverage_limit
    if available <= ZERO:
        return 0
    rounding = ROUND_CEILING if state.leverage_mode == "min" and state.leverage_limit > ZERO else ROUND_DOWN
    return int((available / price).to_integral_value(rounding=rounding))


def _equity_lot_request(held: Decimal, raw_shares: int, lot_size: int) -> int:
    if raw_shares <= 0 or lot_size <= 1:
        return raw_shares
    if held != held.to_integral_value():
        return 0
    return ((int(held) + raw_shares + lot_size - 1) // lot_size) * lot_size - int(held)


def _purchasable_equity_shares(held: Decimal, requested: int, capacity: int, lot_size: int) -> int:
    if lot_size <= 1:
        return min(requested, capacity)
    max_buy = min(requested, capacity)
    if max_buy <= 0 or held != held.to_integral_value():
        return 0
    return max(((int(held) + max_buy) // lot_size) * lot_size - int(held), 0)


def equivalent_tickers(ticker: str, substitutions: Mapping[str, str]) -> set[str]:
    return {ticker, *(substitute for substitute, target in substitutions.items() if target == ticker)}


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


def distribute_shares(
    purchases: Mapping[str, int],
    account_states: Sequence[AccountState],
    market_data: Mapping[str, MarketQuote],
    substitutions: Mapping[str, str] | None = None,
    *,
    equity_lot_size: int = 1,
) -> None:
    substitutions = substitutions or {}
    owners = equity_owners(account_states, market_data)
    for ticker, remaining in purchases.items():
        price, is_etf = market_data[ticker].price, market_data[ticker].is_etf
        equivalents = equivalent_tickers(ticker, substitutions)
        eligible = [state for state in account_states if state.allow_purchases and ticker not in state.blocked_assets]
        if not is_etf:
            if ticker in owners:
                candidates = [owners[ticker]] if owners[ticker] in eligible else []
            elif eligible:
                candidates = [
                    max(
                        eligible,
                        key=lambda state: _purchasable_equity_shares(
                            ZERO, remaining, share_capacity(state, price), equity_lot_size
                        ),
                    )
                ]
            else:
                candidates = []
        else:
            holders = [s for s in eligible if any(s.holdings.get(eq, ZERO) > ZERO for eq in equivalents)]
            non_holders = [s for s in eligible if s not in holders]
            candidates = [
                s
                for group in (holders, non_holders)
                for s in sorted(group, key=lambda state: -min(remaining, share_capacity(state, price)))
            ]

        for state in candidates:
            if remaining <= 0:
                break
            capacity = share_capacity(state, price)
            shares = (
                min(remaining, capacity)
                if is_etf
                else _purchasable_equity_shares(state.holdings.get(ticker, ZERO), remaining, capacity, equity_lot_size)
            )
            if shares <= 0:
                continue
            state.holdings[ticker] = state.holdings.get(ticker, ZERO) + shares
            state.free_cash -= price * shares
            remaining -= shares
            if not is_etf:
                owners[ticker] = state
