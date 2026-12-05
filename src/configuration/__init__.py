# Copyright Ohyyp 2026
# SPDX-License-Identifier: GPL-3.0-or-later

import tomllib
from collections.abc import Mapping
from decimal import Decimal
from pathlib import Path

from pydantic import ValidationError

from .models import CASH as CASH
from .models import DEFAULT_EQUITY_LOT_SIZE as DEFAULT_EQUITY_LOT_SIZE
from .models import HUNDRED as HUNDRED
from .models import ZERO as ZERO
from .models import AccountConfig as AccountConfig
from .models import Config as Config
from .models import ConfigError as ConfigError
from .models import FutureConfig as FutureConfig
from .models import HoldingsConfig, PolicyAccountsConfig
from .models import crypto_quote_ticker as crypto_quote_ticker
from .models import normalize_crypto_ticker as normalize_crypto_ticker
from .models import normalize_ticker as normalize_ticker


def get_all_tickers(config: Config, *, include_targets: bool = True) -> set[str]:
    tickers: set[str] = set()
    if include_targets:
        tickers.update(config.strategy.satellite)
        tickers.update(ticker for ticker, percentage in config.strategy.core.items() if percentage > 0)
    for _, _, account in config.iter_accounts():
        tickers.update(ticker for ticker, shares in account.fixed_assets.items() if ticker != CASH and shares > ZERO)
        tickers.update(config.instruments.futures[symbol].quote for symbol in account.futures)
        tickers.update(crypto_quote_ticker(symbol) for symbol, quantity in account.crypto.items() if quantity > ZERO)
    return tickers


def read_toml(path: Path, label: str = "config") -> dict[str, object]:
    try:
        with path.open("rb") as toml_file:
            return tomllib.load(toml_file, parse_float=Decimal)
    except (OSError, tomllib.TOMLDecodeError) as error:
        raise ConfigError(f"Unable to read {label} {path}: {error}") from error


def _resolve_holdings_ref(raw_value: object, config_path: Path) -> Path:
    if not isinstance(raw_value, str) or not raw_value.strip():
        raise ConfigError(f"Invalid holdings path in {config_path}: must be a non-empty string")
    candidate = Path(raw_value.strip())
    return candidate if candidate.is_absolute() else config_path.parent / candidate


def resolve_holdings_path(path: Path) -> Path | None:
    data = read_toml(path, "config")
    return _resolve_holdings_ref(data["holdings"], path) if "holdings" in data else None


def merge_split_config(
    config_data: Mapping[str, object],
    holdings_data: Mapping[str, object],
    holdings_label: str,
) -> Config:
    HoldingsConfig.model_validate(holdings_data)
    raw_holdings = holdings_data["accounts"]
    assert isinstance(raw_holdings, Mapping)

    raw_policy = config_data.get("accounts")
    if raw_policy is not None:
        PolicyAccountsConfig.model_validate({"accounts": raw_policy})
        assert isinstance(raw_policy, Mapping)
        for broker_name, broker_accounts in raw_policy.items():
            target_broker = raw_holdings.get(broker_name)
            for account_name in broker_accounts:
                if not isinstance(target_broker, Mapping) or account_name not in target_broker:
                    raise ConfigError(
                        f"Policy account {broker_name}.{account_name} is not defined in holdings file {holdings_label}"
                    )

    merged_accounts = {
        broker: {
            acct: {**holdings, **(raw_policy.get(broker, {}) if isinstance(raw_policy, Mapping) else {}).get(acct, {})}
            for acct, holdings in accounts.items()
        }
        for broker, accounts in raw_holdings.items()
    }
    merged_payload = {k: v for k, v in config_data.items() if k not in {"holdings", "accounts"}}
    merged_payload["accounts"] = merged_accounts
    return Config.model_validate(merged_payload)


def load_config(path: Path) -> Config:
    data = read_toml(path, "config")
    try:
        if "holdings" not in data:
            return Config.model_validate(data)
        holdings_path = _resolve_holdings_ref(data["holdings"], path)
        return merge_split_config(data, read_toml(holdings_path, "holdings"), str(holdings_path))
    except ValidationError as error:
        raise ConfigError(f"Invalid config {path}:\n{error}") from error
