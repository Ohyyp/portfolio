# Copyright Ohyyp 2026
# SPDX-License-Identifier: GPL-3.0-or-later

import re
from collections.abc import Callable, Iterator, Mapping
from decimal import Decimal
from typing import Annotated, Literal, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    ValidationInfo,
    field_validator,
    model_validator,
)

ZERO = Decimal("0")
HUNDRED = Decimal("100")
CASH = "CASH"
PERCENT_MAX = 100
DEFAULT_EQUITY_LOT_SIZE = 100
SNAKE_CASE = re.compile(r"^[a-z0-9]+(?:_[a-z0-9]+)*$")
CLASS_SHARE_RE = re.compile(r"^([A-Z0-9]+)\.([A-Z])$")
CRYPTO_SYMBOL_RE = re.compile(r"^[A-Z0-9]+$")

FiniteDecimal = Annotated[Decimal, Field(allow_inf_nan=False)]
NonNegativeDecimal = Annotated[Decimal, Field(ge=ZERO, allow_inf_nan=False)]
Percentage = Annotated[int, Field(strict=True, ge=0, le=PERCENT_MAX)]
LeveragePercentage = Annotated[int, Field(strict=True, ge=0, lt=PERCENT_MAX)]
PositiveInt = Annotated[int, Field(strict=True, ge=1)]


class ConfigError(Exception):
    pass


def normalize_ticker(ticker: str, *, allow_cash: bool = False) -> str:
    normalized = CLASS_SHARE_RE.sub(r"\1-\2", ticker.strip().upper())
    if not normalized:
        raise ValueError("ticker symbols cannot be empty")
    if normalized == CASH and not allow_cash:
        raise ValueError("CASH is reserved for account fixed_assets cash amounts")
    return normalized


def normalize_crypto_ticker(symbol: str) -> str:
    normalized = symbol.strip().upper().removesuffix("-USD").strip()
    if not normalized or not CRYPTO_SYMBOL_RE.fullmatch(normalized):
        raise ValueError(f"invalid crypto symbol: {symbol!r}")
    if normalized in {CASH, "USD"}:
        raise ValueError(f"{normalized} cannot be used as a crypto symbol")
    return normalized


def crypto_quote_ticker(symbol: str) -> str:
    return f"{symbol}-USD"


def normalize_mapping[T](
    values: Mapping[str, T],
    normalizer: Callable[[str], str] = normalize_ticker,
    label: str = "ticker",
) -> dict[str, T]:
    normalized: dict[str, T] = {}
    for key, value in values.items():
        symbol = normalizer(key)
        if symbol in normalized:
            raise ValueError(f"duplicate {label} after normalization: {symbol}")
        normalized[symbol] = value
    return normalized


def normalize_ticker_mapping[T](values: Mapping[str, T], *, allow_cash: bool = False) -> dict[str, T]:
    return normalize_mapping(values, lambda ticker: normalize_ticker(ticker, allow_cash=allow_cash))


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _validate_broker_accounts[T](brokers: dict[str, dict[str, T]]) -> dict[str, dict[str, T]]:
    if not brokers:
        raise ValueError("accounts cannot be empty")
    for broker_name, accounts in brokers.items():
        if not SNAKE_CASE.fullmatch(broker_name):
            raise ValueError(f"broker name must be snake_case: {broker_name}")
        if not accounts:
            raise ValueError(f"broker has no accounts: {broker_name}")
        for account_name in accounts:
            if not SNAKE_CASE.fullmatch(account_name):
                raise ValueError(f"account name must be snake_case: {account_name}")
    return brokers


type AccountMap[T] = Annotated[dict[str, dict[str, T]], AfterValidator(_validate_broker_accounts)]


class FutureConfig(StrictModel):
    quote: str
    multiplier: Annotated[Decimal, Field(gt=ZERO, allow_inf_nan=False)]
    target: str

    @field_validator("quote", "target")
    @classmethod
    def normalize_symbol(cls, value: str) -> str:
        return normalize_ticker(value)


class AccountPolicyConfig(StrictModel):
    leverage_rate: LeveragePercentage | None = None
    leverage_amount: NonNegativeDecimal | None = None
    leverage_mode: Literal["max", "min"] = "max"
    allow_purchases: StrictBool = True
    blocked_assets: list[str] = Field(default_factory=list)

    @field_validator("blocked_assets")
    @classmethod
    def normalize_blocked_assets(cls, assets: list[str]) -> list[str]:
        normalized = [normalize_ticker(ticker) for ticker in assets]
        if len(normalized) != len(set(normalized)):
            raise ValueError("blocked_assets contains duplicate tickers after normalization")
        return normalized

    @model_validator(mode="after")
    def validate_policy(self) -> Self:
        if self.leverage_rate is not None and self.leverage_amount is not None:
            raise ValueError("leverage_rate and leverage_amount are mutually exclusive")
        if self.leverage_mode == "min" and self.leverage_rate is None and self.leverage_amount is None:
            raise ValueError("leverage_mode=min requires leverage_rate or leverage_amount")
        if not self.allow_purchases:
            if self.leverage_rate is not None or self.leverage_amount is not None or self.leverage_mode == "min":
                raise ValueError("allow_purchases=false cannot be combined with leverage settings")
            if self.blocked_assets:
                raise ValueError("allow_purchases=false cannot be combined with blocked_assets")
        return self


class AccountHoldingsConfig(StrictModel):
    money: NonNegativeDecimal | None = None
    fixed_assets: dict[str, FiniteDecimal] = Field(default_factory=dict)
    derivatives_equity: FiniteDecimal | None = None
    futures: dict[str, Annotated[int, Field(strict=True, gt=0)]] = Field(default_factory=dict)
    crypto: dict[str, NonNegativeDecimal] = Field(default_factory=dict)

    @field_validator("futures")
    @classmethod
    def normalize_futures(cls, values: dict[str, int]) -> dict[str, int]:
        return normalize_ticker_mapping(values)

    @field_validator("crypto")
    @classmethod
    def normalize_crypto(cls, values: dict[str, NonNegativeDecimal]) -> dict[str, NonNegativeDecimal]:
        return normalize_mapping(values, normalize_crypto_ticker, "crypto symbol")

    @field_validator("fixed_assets")
    @classmethod
    def normalize_fixed_assets(cls, assets: dict[str, FiniteDecimal]) -> dict[str, FiniteDecimal]:
        normalized = normalize_ticker_mapping(assets, allow_cash=True)
        for ticker, shares in normalized.items():
            if ticker != CASH and shares < ZERO:
                raise ValueError(f"fixed asset shares must be non-negative: {ticker}")
        return normalized

    @model_validator(mode="after")
    def validate_holdings(self) -> Self:
        if self.money is not None and CASH in self.fixed_assets:
            raise ValueError("money and fixed_assets.CASH are mutually exclusive")
        if self.money is not None and self.derivatives_equity is not None:
            raise ValueError("money and derivatives_equity are mutually exclusive")
        return self


class AccountConfig(AccountHoldingsConfig, AccountPolicyConfig):
    pass


class HoldingsConfig(StrictModel):
    accounts: AccountMap[AccountHoldingsConfig]


class PolicyAccountsConfig(StrictModel):
    accounts: AccountMap[AccountPolicyConfig]


class StrategyConfig(StrictModel):
    equity_lot_size: PositiveInt = DEFAULT_EQUITY_LOT_SIZE
    core: dict[str, Percentage]
    satellite: dict[str, Percentage]

    @field_validator("core", "satellite")
    @classmethod
    def normalize_weights(cls, values: dict[str, Percentage], info: ValidationInfo) -> dict[str, Percentage]:
        if not values:
            raise ValueError(f"{info.field_name} cannot be empty")
        return normalize_ticker_mapping(values)

    @model_validator(mode="after")
    def validate_weights(self) -> Self:
        satellite_total = sum(self.satellite.values())
        if satellite_total > PERCENT_MAX:
            raise ValueError(f"satellite total cannot exceed 100%, got {satellite_total}%")
        core_total = sum(self.core.values())
        if core_total != PERCENT_MAX:
            raise ValueError(f"core total must equal 100%, got {core_total}%")
        overlap = self.satellite.keys() & self.core.keys()
        if overlap:
            raise ValueError(f"satellite and core tickers must be distinct: {', '.join(sorted(overlap))}")
        return self


class InstrumentsConfig(StrictModel):
    substitutions: dict[str, str] = Field(default_factory=dict)
    futures: dict[str, FutureConfig] = Field(default_factory=dict)

    @field_validator("futures")
    @classmethod
    def normalize_futures(cls, values: dict[str, FutureConfig]) -> dict[str, FutureConfig]:
        return normalize_ticker_mapping(values)

    @field_validator("substitutions")
    @classmethod
    def normalize_substitutions(cls, substitutions: dict[str, str]) -> dict[str, str]:
        return {sub: normalize_ticker(target) for sub, target in normalize_ticker_mapping(substitutions).items()}


class Config(StrictModel):
    strategy: StrategyConfig
    accounts: AccountMap[AccountConfig]
    instruments: InstrumentsConfig = Field(default_factory=InstrumentsConfig)

    def iter_accounts(self) -> Iterator[tuple[str, str, AccountConfig]]:
        for broker, accounts in self.accounts.items():
            for name, account in accounts.items():
                yield broker, name, account

    def configured_etfs(self) -> tuple[str, ...]:
        subs = self.instruments.substitutions
        return tuple(dict.fromkeys((*self.strategy.core, *subs, *subs.values())))

    @model_validator(mode="after")
    def validate_portfolio(self) -> Self:
        allocation_tickers = self.strategy.satellite.keys() | self.strategy.core.keys()
        for symbol, future in self.instruments.futures.items():
            if future.target not in allocation_tickers:
                raise ValueError(f"future {symbol} target must be a configured allocation ticker")
        securities = allocation_tickers | self.instruments.substitutions.keys()
        crypto_quotes: set[str] = set()
        leveraged_accounts: list[str] = []
        for broker_name, account_name, account in self.iter_accounts():
            if account.futures.keys() - self.instruments.futures.keys():
                raise ValueError("account futures must have global contract definitions")
            securities |= account.fixed_assets.keys() - {CASH}
            crypto_quotes.update(crypto_quote_ticker(symbol) for symbol in account.crypto)
            if (account.leverage_rate or 0) > 0 or (account.leverage_amount or ZERO) > ZERO:
                leveraged_accounts.append(f"{broker_name}.{account_name}")
        futures_symbols = self.instruments.futures.keys() | {f.quote for f in self.instruments.futures.values()}
        if securities & futures_symbols:
            raise ValueError("futures cannot also be configured as securities")
        if crypto_quotes & (securities | futures_symbols):
            raise ValueError("crypto quote symbols cannot collide with configured securities or futures")
        invalid_targets = set(self.instruments.substitutions.values()) - allocation_tickers
        if invalid_targets:
            raise ValueError(
                f"substitution targets must be configured allocation tickers: {', '.join(sorted(invalid_targets))}"
            )
        conflicting_sources = self.instruments.substitutions.keys() & allocation_tickers
        if conflicting_sources:
            raise ValueError(
                f"substitution sources cannot also be allocation targets: {', '.join(sorted(conflicting_sources))}"
            )
        if len(leveraged_accounts) > 1:
            raise ValueError(f"leverage can be configured on at most one account: {', '.join(leveraged_accounts)}")
        return self
