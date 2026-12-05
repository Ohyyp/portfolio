# Copyright Ohyyp 2026
# SPDX-License-Identifier: GPL-3.0-or-later

import argparse
import sys
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

from allocation import (
    AccountState,
    allocate_core,
    allocate_satellite,
    apply_portfolio_leverage,
    enforce_minimum_leverage,
    equity_owners,
)
from configuration import ZERO, Config, ConfigError, get_all_tickers, load_config
from market_data import MarketDataError, fetch_market_data
from reporting import print_report


def run(config: Config, *, shareable: bool = False, current: bool = False) -> None:
    market_data = fetch_market_data(get_all_tickers(config, include_targets=not current))
    configured_etfs = config.configured_etfs()
    type_mismatches = [ticker for ticker in configured_etfs if ticker in market_data and not market_data[ticker].is_etf]
    if type_mismatches:
        symbols = ", ".join(type_mismatches)
        print(
            f"Warning: Yahoo did not classify configured ETF assets as ETFs: {symbols}; treating them as ETFs.",
            file=sys.stderr,
        )
        for ticker in type_mismatches:
            market_data[ticker] = replace(market_data[ticker], quote_type="ETF", market_cap=None)
    account_states = [
        AccountState(account_name, broker_name, account, market_data, config.instruments.futures)
        for broker_name, account_name, account in config.iter_accounts()
    ]
    equity_owners(account_states, market_data)
    apply_portfolio_leverage(account_states)
    total_money = sum(
        (state.base_money + max(state.leverage_limit, -state.free_cash) for state in account_states), ZERO
    )
    total_money += sum((future.exposure for state in account_states for future in state.futures), ZERO)
    if sum((state.base_money for state in account_states), ZERO) <= ZERO:
        raise ConfigError("Total portfolio base equity must be greater than zero")

    if not current:
        targets = allocate_satellite(account_states, config, market_data, total_money)
        targets.update(
            allocate_core(account_states, config.strategy.core, market_data, config.instruments.substitutions)
        )
        enforce_minimum_leverage(account_states, config, market_data, targets)
    print_report(
        account_states,
        market_data,
        substitutions=config.instruments.substitutions,
        core_tickers=config.strategy.core,
        shareable=shareable,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="portfolio-allocator",
        description="Calculate a target allocation across brokerage accounts.",
    )
    parser.add_argument(
        "--shareable",
        action="store_true",
        help="omit private accounts, position sizes, and portfolio amounts",
    )
    parser.add_argument(
        "--current",
        action="store_true",
        help="report current holdings without simulating planned purchases",
    )
    parser.add_argument("config", type=Path, help="path to a TOML configuration file")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        run(load_config(args.config), shareable=args.shareable, current=args.current)
    except (ConfigError, MarketDataError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
