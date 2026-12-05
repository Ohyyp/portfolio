# Copyright Ohyyp 2026
# SPDX-License-Identifier: GPL-3.0-or-later

from decimal import Decimal

import pytest
from helpers import make_config, make_state, make_states, quote, states_from_config

from allocation import allocate_core, apply_portfolio_leverage, distribute_shares, enforce_minimum_leverage


def test_leverage_rate_uses_total_portfolio_equity_and_stays_in_its_account() -> None:
    market = {"FIXED": quote(200)}
    accounts = make_states(
        {"leveraged": {"money": 100, "leverage_rate": 10}, "fixed_only": {"fixed_assets": {"FIXED": Decimal("1.5")}}},
        market,
    )
    apply_portfolio_leverage(accounts)
    assert accounts[0].leverage_limit == Decimal("40.0") and accounts[0].free_cash == 100
    assert accounts[1].leverage_limit == 0 and accounts[1].free_cash == 0


def test_leverage_amount_sets_a_fixed_budget_in_its_account() -> None:
    accounts = make_states({"leveraged": {"money": 100, "leverage_amount": Decimal("500.25")}, "other": {"money": 900}})
    apply_portfolio_leverage(accounts)
    assert accounts[0].leverage_limit == Decimal("500.25") and accounts[0].free_cash == 100
    assert accounts[1].leverage_limit == 0


def test_leverage_is_buying_power_and_purchases_create_negative_cash() -> None:
    market = {"FIXED": quote(100), "TARGET": quote(6)}
    account = make_state("leveraged", "broker", market, money=100, fixed_assets={"FIXED": 1}, leverage_rate=10)
    apply_portfolio_leverage([account])
    distribute_shares({"TARGET": 2}, [account], market)
    assert account.holdings == {"FIXED": Decimal(1), "TARGET": Decimal(1)}
    assert account.leverage_limit == Decimal("10.0") and account.free_cash == Decimal("-6.00000")


def test_fixed_holdings_above_configured_money_represent_existing_debt(capsys) -> None:
    account = make_state(market={"FIXED": quote(100)}, money=150, fixed_assets={"FIXED": 2})
    assert account.base_money == 150 and account.free_cash == Decimal("-50.00000") and capsys.readouterr().err == ""


@pytest.mark.parametrize("mode", ["max", "min"])
def test_existing_debt_consumes_borrowing_threshold(mode) -> None:
    market = {"CORE": quote(10, "ETF")}
    account = make_state(market=market, money=100, fixed_assets={"CORE": 12}, leverage_amount=50, leverage_mode=mode)
    apply_portfolio_leverage([account])
    assert account.free_cash + account.leverage_limit == 30
    distribute_shares({"CORE": 100}, [account], market)
    assert account.holdings["CORE"] == 15 and account.free_cash == -50


@pytest.mark.parametrize("mode", ["max", "min"])
@pytest.mark.parametrize("leverage", [{"leverage_amount": 50}, {"leverage_rate": 50}])
@pytest.mark.parametrize("fixed_shares", [15, 20])
def test_existing_debt_at_or_above_threshold_preserves_account(mode, leverage, fixed_shares) -> None:
    market = {"CORE": quote(10, "ETF"), "STOCK": quote(10)}
    account = make_state(market=market, money=100, fixed_assets={"CORE": fixed_shares}, leverage_mode=mode, **leverage)
    initial_cash = account.free_cash
    apply_portfolio_leverage([account])
    distribute_shares({"CORE": 100, "STOCK": 100}, [account], market)
    assert account.leverage_limit == 50 and account.holdings == {"CORE": fixed_shares}
    assert account.free_cash == initial_cash and account.base_money == 100


def test_percentage_borrowing_uses_net_equity_even_with_existing_debt() -> None:
    market = {"CORE": quote(10, "ETF")}
    accounts = make_states(
        {"borrower": {"money": 100, "fixed_assets": {"CORE": 12}, "leverage_rate": 10}, "other": {"money": 100}},
        market,
    )
    apply_portfolio_leverage(accounts)
    assert accounts[0].leverage_limit == 20 and accounts[0].free_cash + accounts[0].leverage_limit == 0


def test_minimum_reassigns_only_new_shares_and_preserves_portfolio_cash() -> None:
    market = {"CORE": quote(30, "ETF")}
    config = make_config(
        {
            "donor": {"money": 200, "fixed_assets": {"CORE": Decimal("1.25")}},
            "borrower": {"money": 0, "leverage_amount": 50, "leverage_mode": "min"},
        },
        satellite={"UNUSED": 0},
    )
    accounts = states_from_config(config, market)
    apply_portfolio_leverage(accounts)
    targets = allocate_core(accounts, config.strategy.core, market)
    before_shares, before_cash = sum(s.holdings.get("CORE", 0) for s in accounts), sum(s.free_cash for s in accounts)
    enforce_minimum_leverage(accounts, config, market, targets)
    assert accounts[0].holdings["CORE"] >= Decimal("1.25")
    assert accounts[1].holdings["CORE"] == 2 and accounts[1].free_cash == -60
    assert sum(s.holdings.get("CORE", 0) for s in accounts) == before_shares
    assert sum(s.free_cash for s in accounts) == before_cash


@pytest.mark.parametrize("mode, expected_debt", [("max", 0), ("min", 30)])
def test_minimum_tops_up_whole_shares_but_max_does_not(mode, expected_debt) -> None:
    market = {"CORE": quote(30, "ETF")}
    config = make_config(
        {"account": {"fixed_assets": {"CORE": Decimal("1.25")}, "leverage_amount": 20, "leverage_mode": mode}},
        satellite={"UNUSED": 0},
    )
    account = states_from_config(config, market)[0]
    apply_portfolio_leverage([account])
    enforce_minimum_leverage([account], config, market, allocate_core([account], config.strategy.core, market))
    assert (
        -account.free_cash == expected_debt
        and account.holdings["CORE"] == Decimal("1.25") + Decimal(expected_debt) / 30
    )
