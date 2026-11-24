# Copyright Ohyyp 2026
# SPDX-License-Identifier: GPL-3.0-or-later

from decimal import Decimal

import pytest
from pydantic import ValidationError

import portfolio_allocator
from allocation import (
    AccountState,
    allocate_core,
    allocate_satellite,
    apply_portfolio_leverage,
    distribute_shares,
    enforce_minimum_leverage,
)
from configuration import Config, get_all_tickers
from market_data import MarketQuote
from reporting import account_value, print_report


def config_for(**account) -> Config:
    return Config.model_validate(
        {
            "strategy": {"core": {"A": 50, "B": 50}, "satellite": {"S": 0}},
            "instruments": {"futures": {"MICRO": {"quote": "MICRO=F", "multiplier": 5, "target": "A"}}},
            "accounts": {"private_broker": {"private_account": {"money": 1000, "futures": {"MICRO": 1}, **account}}},
        }
    )


def market_for(price="100"):
    return {
        t: MarketQuote(Decimal(p), kind)
        for t, p, kind in (
            ("A", "10", "ETF"),
            ("B", "10", "ETF"),
            ("S", "10", "EQUITY"),
            ("MICRO=F", price, "FUTURE"),
        )
    }


def state_for(config, market):
    return AccountState(
        "private_account",
        "private_broker",
        config.accounts["private_broker"]["private_account"],
        market,
        config.instruments.futures,
    )


@pytest.mark.parametrize("count", [0, -1, 1.5, True, "1"])
def test_futures_require_positive_integer_contracts(count):
    with pytest.raises(ValidationError):
        config_for(futures={"MICRO": count})


@pytest.mark.parametrize(
    "change",
    [
        {"futures": {"UNKNOWN": 1}},
        {"futures": {"micro": 1, " MICRO ": 1}},
        {"fixed_assets": {"MICRO": 1}},
        {"fixed_assets": {"MICRO=F": 1}},
    ],
)
def test_invalid_future_accounts(change):
    with pytest.raises(ValidationError):
        config_for(**change)


@pytest.mark.parametrize("cash", ["0", "100.123456", "-20"])
def test_futures_can_use_explicit_fixed_cash_instead_of_total_equity(cash):
    config, market = config_for(money=None, fixed_assets={"A": 10, "CASH": Decimal(cash)}), market_for()
    state = state_for(config, market)

    assert state.free_cash == Decimal(cash)
    assert state.base_money == 100 + Decimal(cash)
    assert state.futures[0].exposure == 500
    assert account_value(state, market) == state.base_money
    assert "CASH" not in get_all_tickers(config)


def test_futures_default_to_zero_cash_when_money_and_cash_are_omitted():
    implicit = config_for(money=None, fixed_assets={"A": 10})
    explicit = config_for(money=None, fixed_assets={"A": 10, "CASH": 0})
    market = market_for()
    implicit_state, explicit_state = state_for(implicit, market), state_for(explicit, market)

    assert implicit_state.base_money == explicit_state.base_money == 100
    assert implicit_state.free_cash == explicit_state.free_cash == 0
    assert implicit_state.holdings == explicit_state.holdings == {"A": 10}
    assert implicit_state.futures == explicit_state.futures
    assert account_value(implicit_state, market) == 100
    assert get_all_tickers(implicit) == get_all_tickers(explicit)


@pytest.mark.parametrize(
    "definition",
    [
        {"multiplier": 0},
        {"multiplier": -1},
        {"multiplier": "NaN"},
        {"target": "UNKNOWN"},
        {"quote": " "},
        {"unexpected": 1},
    ],
)
def test_invalid_contract_definitions(definition):
    data = config_for().model_dump()
    data["instruments"]["futures"]["MICRO"].update(definition)
    with pytest.raises(ValidationError):
        Config.model_validate(data)


def test_futures_reduce_deficits_without_creating_cash_or_equity():
    config, market = config_for(), market_for()
    state = state_for(config, market)
    assert get_all_tickers(config) == {"A", "B", "S", "MICRO=F"}
    assert state.free_cash == state.base_money == 1000
    assert state.futures[0].exposure == 500
    targets = allocate_core([state], config.strategy.core, market)
    assert targets == {"A": 750, "B": 750}
    assert state.holdings == {"A": 25, "B": 75}
    assert state.free_cash == 0
    assert account_value(state, market) == 1000


def test_futures_satisfy_satellite_exposure_but_not_the_one_share_minimum():
    data = config_for().model_dump()
    data["strategy"]["satellite"] = {"S": 20}
    data["instruments"]["futures"]["MICRO"]["target"] = "S"
    config, market = Config.model_validate(data), market_for()
    state = state_for(config, market)

    targets = allocate_satellite([state], config, market, Decimal(1500))

    assert targets == {"S": 300}
    assert state.holdings == {"S": 1}
    assert state.free_cash == 990
    assert account_value(state, market) == 1000


def test_overweight_future_group_is_frozen():
    config, market = config_for(), market_for("400")
    state = state_for(config, market)
    targets = allocate_core([state], config.strategy.core, market)
    assert targets == {"A": 2000, "B": 1000}
    assert state.holdings == {"B": 100}


def test_future_substitution_and_blocked_purchases():
    data = config_for(fixed_assets={"OLD": 10}, blocked_assets=["A"]).model_dump()
    data["instruments"]["substitutions"] = {"OLD": "A"}
    config, market = Config.model_validate(data), market_for()
    market["OLD"] = MarketQuote(Decimal(10), "ETF")
    state = state_for(config, market)
    allocate_core([state], config.strategy.core, market, config.instruments.substitutions)
    assert state.holdings == {"OLD": 10, "B": 75}
    assert state.free_cash == 150


@pytest.mark.parametrize("mode", ["max", "min"])
def test_futures_do_not_consume_or_inflate_borrowing(mode):
    config, market = config_for(leverage_amount=100, leverage_mode=mode), market_for()
    state = state_for(config, market)
    apply_portfolio_leverage([state])
    targets = allocate_core([state], config.strategy.core, market)
    enforce_minimum_leverage([state], config, market, targets)
    assert state.free_cash == -100
    assert state.holdings == {"A": 30, "B": 80}
    assert account_value(state, market) == 1000


def test_minimum_extra_purchase_scoring_includes_future_exposure():
    config, market = config_for(money=0, leverage_amount=10, leverage_mode="min"), market_for()
    state = state_for(config, market)
    apply_portfolio_leverage([state])
    enforce_minimum_leverage([state], config, market, {"A": Decimal(100), "B": Decimal(100)})
    assert state.holdings == {"B": 1}


def test_satellite_targets_use_total_exposure(monkeypatch):
    data = config_for().model_dump()
    data["strategy"]["satellite"] = {"S": 20}
    config = Config.model_validate(data)
    market = market_for()
    monkeypatch.setattr(portfolio_allocator, "fetch_market_data", lambda tickers: market)
    captured = []
    monkeypatch.setattr(portfolio_allocator, "print_report", lambda states, *args, **kwargs: captured.extend(states))
    portfolio_allocator.run(config)
    assert captured[0].holdings == {"S": 30, "A": 10, "B": 60}
    assert account_value(captured[0], market) == 1000


def test_report_separates_asset_and_exposure_percentages(capsys):
    config, market = config_for(leverage_amount=100), market_for()
    state = state_for(config, market)
    apply_portfolio_leverage([state])
    allocate_core([state], config.strategy.core, market)
    print_report([state], market)
    full = capsys.readouterr().out
    assert "| Total assets | $1,100.00 | 110.00% |" in full
    assert "| Borrowing / equity | $100.00 | 10.00% |" in full
    assert "| Exposure / equity | $1,600.00 | 160.00% |" in full
    assert "| MICRO | MICRO=F | $100.00 | 5 | A | 1 | $500.00 | 50.00% |" in full
    assert "| A | $800.00 | 80.00% |" in full
    print_report([state], market, shareable=True)
    public = capsys.readouterr().out
    assert "| Exposure / equity | 160.00% |" in public
    assert "| A | 80.00% |" in public
    for forbidden in ("Private", "Contracts", "Notional", "$500.00", "$1,000.00", "$1,600.00", "| Shares |"):
        assert forbidden not in public


def test_portfolio_futures_aggregate_contracts_without_aggregating_equity(capsys):
    config, market = config_for(), market_for()
    states = [state_for(config, market), state_for(config, market)]
    print_report(states, market)
    full = capsys.readouterr().out
    assert "| MICRO | MICRO=F | $100.00 | 5 | A | 2 | $1,000.00 | 50.00% |" in full
    assert "**Equity:** $2,000.00" in full


def test_zero_equity_account_ratios_are_undefined(capsys):
    config, market = config_for(money=0), market_for()
    print_report([state_for(config, market)], market)
    assert "| Exposure / equity | $500.00 | — |" in capsys.readouterr().out


def test_future_holders_do_not_gain_security_holder_priority():
    config, market = config_for(), market_for()
    holder = state_for(config, market)
    first = state_for(config_for(futures={}), market)
    distribute_shares({"A": 10}, [first, holder], market)
    assert first.holdings == {"A": 10}
    assert holder.holdings == {}


def test_futures_mapped_to_satellite_are_deducted(monkeypatch):
    data = config_for().model_dump()
    data["strategy"]["satellite"] = {"S": 40}
    data["instruments"]["futures"]["MICRO"]["target"] = "S"
    config, market = Config.model_validate(data), market_for()
    monkeypatch.setattr(portfolio_allocator, "fetch_market_data", lambda tickers: market)
    captured = []
    monkeypatch.setattr(portfolio_allocator, "print_report", lambda states, *args, **kwargs: captured.extend(states))
    portfolio_allocator.run(config)
    assert captured[0].holdings == {"S": 10, "A": 45, "B": 45}


def test_cash_elsewhere_does_not_offset_reported_borrowing(capsys):
    market = market_for()
    borrower = state_for(config_for(fixed_assets={"A": 110}), market)
    saver = state_for(config_for(futures={}), market)
    print_report([borrower, saver], market, shareable=True)
    report = capsys.readouterr().out
    assert "| Borrowing / equity | 5.00% |" in report
    assert "| Total assets | 105.00% |" in report
    assert "| Exposure / equity | 80.00% |" in report


def test_normalization_and_unused_future_quotes():
    data = config_for(futures={" micro ": 1}).model_dump()
    data["instruments"]["futures"][" micro "] = data["instruments"]["futures"].pop("MICRO")
    data["instruments"]["futures"][" micro "]["quote"] = " micro=f "
    data["instruments"]["futures"][" micro "]["target"] = " a "
    data["instruments"]["futures"]["UNUSED"] = {"quote": "UNUSED=F", "multiplier": 2, "target": "B"}
    config = Config.model_validate(data)
    assert config.instruments.futures["MICRO"].target == "A"
    assert get_all_tickers(config) == {"A", "B", "S", "MICRO=F"}
