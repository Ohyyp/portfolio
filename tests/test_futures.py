# Copyright Ohyyp 2026
# SPDX-License-Identifier: GPL-3.0-or-later

import json
from decimal import Decimal

import pytest
from helpers import make_config, quote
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
from reporting import account_value, print_report


def config_for(**account) -> Config:
    return make_config(
        brokers={"private_broker": {"private_account": {"money": 1000, "futures": {"MICRO": 1}, **account}}},
        core={"A": 50, "B": 50},
        satellite={"S": 0},
        futures={"MICRO": {"quote": "MICRO=F", "multiplier": 5, "target": "A"}},
    )


def market_for(price="100"):
    return {"A": quote(10, "ETF"), "B": quote(10, "ETF"), "S": quote(10), "MICRO=F": quote(price, "FUTURE")}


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
    assert state.free_cash == Decimal(cash) and state.base_money == 100 + Decimal(cash)
    assert state.futures[0].exposure == 500 and account_value(state, market) == state.base_money
    assert "CASH" not in get_all_tickers(config)


def test_futures_default_to_zero_cash_when_money_and_cash_are_omitted():
    implicit, explicit, market = (
        config_for(money=None, fixed_assets={"A": 10}),
        config_for(money=None, fixed_assets={"A": 10, "CASH": 0}),
        market_for(),
    )
    s1, s2 = state_for(implicit, market), state_for(explicit, market)
    assert s1.base_money == s2.base_money == 100 and s1.free_cash == s2.free_cash == 0
    assert s1.holdings == s2.holdings == {"A": 10} and s1.futures == s2.futures and account_value(s1, market) == 100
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
    assert state.free_cash == state.base_money == 1000 and state.futures[0].exposure == 500
    assert allocate_core([state], config.strategy.core, market) == {"A": 750, "B": 750}
    assert state.holdings == {"A": 25, "B": 75} and state.free_cash == 0 and account_value(state, market) == 1000


def test_overweight_future_group_is_frozen():
    config, market = config_for(), market_for("400")
    state = state_for(config, market)
    assert allocate_core([state], config.strategy.core, market) == {"A": 2000, "B": 1000} and state.holdings == {
        "B": 100
    }


def test_future_substitution_and_blocked_purchases():
    data = config_for(fixed_assets={"OLD": 10}, blocked_assets=["A"]).model_dump()
    data["instruments"]["substitutions"] = {"OLD": "A"}
    config, market = Config.model_validate(data), {**market_for(), "OLD": quote(10, "ETF")}
    state = state_for(config, market)
    allocate_core([state], config.strategy.core, market, config.instruments.substitutions)
    assert state.holdings == {"OLD": 10, "B": 75} and state.free_cash == 150


def test_futures_satisfy_satellite_exposure_but_not_the_one_share_minimum():
    data = config_for().model_dump()
    data["strategy"]["equity_lot_size"], data["strategy"]["satellite"] = 1, {"S": 20}
    data["instruments"]["futures"]["MICRO"]["target"] = "S"
    config, market = Config.model_validate(data), market_for()
    state = state_for(config, market)
    assert allocate_satellite([state], config, market, Decimal(1500)) == {"S": 300}
    assert state.holdings == {"S": 1} and state.free_cash == 990 and account_value(state, market) == 1000


@pytest.mark.parametrize("mode", ["max", "min"])
def test_futures_do_not_consume_or_inflate_borrowing(mode):
    config, market = config_for(leverage_amount=100, leverage_mode=mode), market_for()
    state = state_for(config, market)
    apply_portfolio_leverage([state])
    enforce_minimum_leverage([state], config, market, allocate_core([state], config.strategy.core, market))
    assert state.free_cash == -100 and state.holdings == {"A": 30, "B": 80} and account_value(state, market) == 1000


def test_minimum_extra_purchase_scoring_includes_future_exposure():
    config, market = config_for(money=0, leverage_amount=10, leverage_mode="min"), market_for()
    state = state_for(config, market)
    apply_portfolio_leverage([state])
    enforce_minimum_leverage([state], config, market, {"A": Decimal(100), "B": Decimal(100)})
    assert state.holdings == {"B": 1}


def test_future_holders_do_not_gain_security_holder_priority():
    config, market = config_for(), market_for()
    holder, first = state_for(config, market), state_for(config_for(futures={}), market)
    distribute_shares({"A": 10}, [first, holder], market)
    assert first.holdings == {"A": 10} and holder.holdings == {}


@pytest.mark.parametrize(
    "target, sat_pct, expected", [("A", 20, {"S": 30, "A": 10, "B": 60}), ("S", 40, {"S": 10, "A": 45, "B": 45})]
)
def test_futures_target_exposure_is_deducted(monkeypatch, target, sat_pct, expected):
    data = config_for().model_dump()
    data["strategy"]["equity_lot_size"], data["strategy"]["satellite"] = 1, {"S": sat_pct}
    data["instruments"]["futures"]["MICRO"]["target"] = target
    market = market_for()
    captured = []
    monkeypatch.setattr(portfolio_allocator, "fetch_market_data", lambda tickers: market)
    monkeypatch.setattr(portfolio_allocator, "print_report", lambda states, *a, **kw: captured.extend(states))
    portfolio_allocator.run(Config.model_validate(data))
    assert captured[0].holdings == expected and account_value(captured[0], market) == 1000


def test_report_separates_asset_and_exposure_percentages(capsys):
    config, market = config_for(leverage_amount=100), market_for()
    state = state_for(config, market)
    apply_portfolio_leverage([state])
    allocate_core([state], config.strategy.core, market)
    print_report([state], market)
    full = capsys.readouterr().out
    assert "**Gross exposure:** 160.00% · **Spot:** 110.00%" in full
    assert "| Total assets | $1,100.00 | 110.00% |" in full and "| Borrowing / equity | $100.00 | 10.00% |" in full
    assert (
        "| Exposure / equity | $1,600.00 | 160.00% |" in full
        and "| MICRO | MICRO=F | $100.00 | 5 | A | 1 | $500.00 | 50.00% |" in full
    )
    assert "| A | $800.00 | 80.00% |" in full
    print_report([state], market, core_tickers=["A", "B"], shareable=True)
    pub_raw = capsys.readouterr().out
    pub = json.loads(pub_raw)
    assert (
        pub["summary"]["borrowingPct"] == 10.0
        and pub["summary"]["futuresExposurePct"] == 50.0
        and pub["summary"]["totalExposurePct"] == 160.0
    )
    assert pub["exposureTargets"][0] == {
        "target": "A",
        "bucket": "Core",
        "securitiesPct": 30.0,
        "futuresPct": 50.0,
        "totalPct": 80.0,
    }
    micro = next(r for r in pub["holdings"] if r["ticker"] == "MICRO")
    assert (micro["assetClass"], micro["bucket"], micro["weightPct"], micro["exposurePct"], micro["countsToward"]) == (
        "Futures",
        "Futures",
        0.0,
        50.0,
        "A",
    )
    assert all(f not in pub_raw for f in ("Private", "contracts", "notional", "500.00", "1000.00", "1600.00"))


def test_portfolio_futures_aggregate_contracts_without_aggregating_equity(capsys):
    config, market = config_for(), market_for()
    print_report([state_for(config, market), state_for(config, market)], market)
    agg = capsys.readouterr().out
    assert "| MICRO | MICRO=F | $100.00 | 5 | A | 2 | $1,000.00 | 50.00% |" in agg and "**Equity:** $2,000.00" in agg


def test_zero_equity_account_ratios_are_undefined(capsys):
    print_report([state_for(config_for(money=0), market_for())], market_for())
    assert "| Exposure / equity | $500.00 | — |" in capsys.readouterr().out


def test_cash_elsewhere_does_not_offset_reported_borrowing(capsys):
    market = market_for()
    print_report(
        [state_for(config_for(fixed_assets={"A": 110}), market), state_for(config_for(futures={}), market)],
        market,
        core_tickers=["A", "B"],
        shareable=True,
    )
    summary = json.loads(capsys.readouterr().out)["summary"]
    assert (
        summary["borrowingPct"],
        summary["grossExposurePct"],
        summary["futuresExposurePct"],
        summary["totalExposurePct"],
    ) == (5.0, 55.0, 25.0, 80.0)


def test_normalization_and_unused_future_quotes():
    data = config_for(futures={" micro ": 1}).model_dump()
    data["instruments"]["futures"][" micro "] = data["instruments"]["futures"].pop("MICRO")
    data["instruments"]["futures"][" micro "].update({"quote": " micro=f ", "target": " a "})
    data["instruments"]["futures"]["UNUSED"] = {"quote": "UNUSED=F", "multiplier": 2, "target": "B"}
    config = Config.model_validate(data)
    assert config.instruments.futures["MICRO"].target == "A" and get_all_tickers(config) == {"A", "B", "S", "MICRO=F"}
