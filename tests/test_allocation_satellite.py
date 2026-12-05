# Copyright Ohyyp 2026
# SPDX-License-Identifier: GPL-3.0-or-later

from decimal import Decimal

import pytest
from helpers import make_config, quote, states_from_config

from allocation import (
    allocate_core,
    allocate_satellite,
    apply_portfolio_leverage,
    distribute_shares,
    enforce_minimum_leverage,
    equity_owners,
)
from configuration import ZERO, ConfigError


def test_satellite_positive_percentage_is_partially_filled_in_one_account() -> None:
    market = {"STOCK": quote(100)}
    config = make_config(
        {"first": {"money": 100}, "second": {"money": 200}}, satellite={"STOCK": 50}, equity_lot_size=1
    )
    states = states_from_config(config, market)
    targets = allocate_satellite(states, config, market, Decimal(1000))
    assert targets == {"STOCK": 500} and states[0].holdings == {} and states[1].holdings == {"STOCK": Decimal(2)}
    assert states[0].free_cash == 100


@pytest.mark.parametrize("fixed", [0, 1])
def test_minimum_borrowing_never_reassigns_an_equity_or_splits_its_position(fixed) -> None:
    config = make_config(
        {
            "donor": {"money": 300, "fixed_assets": {"STOCK": fixed}},
            "borrower": {"money": 0, "leverage_amount": 20, "leverage_mode": "min"},
        },
        satellite={"STOCK": 50},
    )
    market = {"STOCK": quote(100), "CORE": quote(30, "ETF")}
    states = states_from_config(config, market)
    apply_portfolio_leverage(states)
    distribute_shares({"STOCK": 2}, states, market)
    enforce_minimum_leverage(states, config, market, {"STOCK": Decimal(150), "CORE": Decimal(170)})
    assert states[0].holdings == {"STOCK": Decimal(fixed + 2)} and states[1].holdings == {"CORE": Decimal(1)}
    assert states[1].free_cash == -30 and equity_owners(states, market) == {"STOCK": states[0]}


def test_minimum_borrowing_still_fails_if_only_equities_owned_elsewhere_are_available() -> None:
    config = make_config(
        {
            "owner": {"fixed_assets": {"STOCK": 1}},
            "borrower": {"money": 0, "leverage_amount": 20, "leverage_mode": "min", "blocked_assets": ["CORE"]},
        },
        satellite={"STOCK": 50},
    )
    market = {"STOCK": quote(100), "CORE": quote(30, "ETF")}
    states = states_from_config(config, market)
    apply_portfolio_leverage(states)
    with pytest.raises(ConfigError, match="Cannot satisfy minimum borrowing: no eligible asset"):
        enforce_minimum_leverage(states, config, market, {"STOCK": Decimal(60), "CORE": Decimal(60)})
    assert states[1].holdings == {}


@pytest.mark.parametrize(
    "percentage, price, fixed, expected",
    [
        (0, "200", "0", "1"),
        (3, "200", "0", "2"),
        (3, "1000", "0", "1"),
        (3, "200", "1", "2"),
        (3, "200", "3", "3"),
        (0, "200", "0.25", "1.25"),
        (3, "200", "0.5", "1.5"),
    ],
)
def test_satellite_requires_minimum_percentage_and_one_share(percentage, price, fixed, expected) -> None:
    market = {"STOCK": quote(price)}
    config = make_config(
        {"account": {"money": 10000, "fixed_assets": {"STOCK": Decimal(fixed)}}},
        satellite={"STOCK": percentage},
        equity_lot_size=1,
    )
    account = states_from_config(config, market)[0]
    targets = allocate_satellite([account], config, market, Decimal(10000))
    assert targets == {"STOCK": Decimal(10000) * percentage / 100} and account.holdings["STOCK"] == Decimal(expected)
    assert account.holdings["STOCK"] * market["STOCK"].price >= targets["STOCK"]
    assert account.free_cash + account.holdings["STOCK"] * market["STOCK"].price == 10000
    assert (account.holdings["STOCK"] - Decimal(fixed)) % 1 == 0


def test_etf_satellite_minimum_is_portfolio_wide_and_respects_blocked_existing_holdings() -> None:
    config = make_config(
        {
            "first": {"money": 100, "fixed_assets": {"STOCK": Decimal("0.4")}, "blocked_assets": ["STOCK"]},
            "second": {"money": 100, "fixed_assets": {"STOCK": Decimal("0.6")}, "blocked_assets": ["STOCK"]},
        }
    )
    market = {"STOCK": quote(100, "ETF")}
    accounts = states_from_config(config, market)
    allocate_satellite(accounts, config, market, Decimal(200))
    assert [state.holdings["STOCK"] for state in accounts] == [Decimal("0.4"), Decimal("0.6")]


@pytest.mark.parametrize("fixed, expected", [("2", "0"), ("0.5", "1")])
def test_satellite_substitutes_count_toward_share_and_exposure_minimums(fixed, expected) -> None:
    config = make_config(
        {"account": {"money": 1000, "fixed_assets": {"OLD": Decimal(fixed)}}},
        satellite={"NEW": 3},
        substitutions={"OLD": "NEW"},
    )
    market = {"NEW": quote(100, "ETF"), "OLD": quote(200, "ETF")}
    account = states_from_config(config, market)[0]
    allocate_satellite([account], config, market, Decimal(1000))
    assert account.holdings.get("NEW", 0) == Decimal(expected) and account.holdings["OLD"] == Decimal(fixed)


@pytest.mark.parametrize(
    "accounts",
    [
        {"account": {"money": 99}},
        {"account": {"money": 1000, "blocked_assets": ["STOCK"]}},
        {"first": {"money": 60}, "second": {"money": 60}},
    ],
)
def test_satellite_unfillable_minimum_leaves_cash_without_error(accounts) -> None:
    config = make_config(accounts)
    market = {"STOCK": quote(100)}
    states = states_from_config(config, market)
    before = [state.free_cash for state in states]
    allocate_satellite(states, config, market, sum((state.base_money for state in states), Decimal(0)))
    assert all(not state.holdings for state in states) and [state.free_cash for state in states] == before


def test_satellite_minimum_purchases_preserve_declaration_order() -> None:
    config = make_config({"account": {"money": 150}}, satellite={"FIRST": 0, "SECOND": 0}, equity_lot_size=1)
    market = {"FIRST": quote(100), "SECOND": quote(100)}
    account = states_from_config(config, market)[0]
    allocate_satellite([account], config, market, Decimal(150))
    assert account.holdings == {"FIRST": Decimal(1)} and account.free_cash == 50


@pytest.mark.parametrize("mode, amount, succeeds", [("max", 10, True), ("max", 9, False), ("min", 5, True)])
def test_satellite_minimum_respects_borrowing_constraints(mode, amount, succeeds) -> None:
    config = make_config(
        {"account": {"money": 100, "leverage_amount": amount, "leverage_mode": mode}}, equity_lot_size=1
    )
    market = {"STOCK": quote(110)}
    account = states_from_config(config, market)[0]
    apply_portfolio_leverage([account])
    allocate_satellite([account], config, market, Decimal(100 + amount))
    assert (account.holdings, account.free_cash) == (({"STOCK": Decimal(1)}, -10) if succeeds else ({}, 100))


def test_minimum_borrowing_can_reassign_zero_percent_satellite_purchases() -> None:
    config = make_config(
        {
            "donor": {"money": 100},
            "borrower": {"money": 0, "leverage_amount": 20, "leverage_mode": "min", "blocked_assets": ["CORE"]},
        }
    )
    market = {"STOCK": quote(30, "ETF"), "CORE": quote(10, "ETF")}
    accounts = states_from_config(config, market)
    apply_portfolio_leverage(accounts)
    targets = allocate_satellite(accounts, config, market, Decimal(120))
    targets.update(allocate_core(accounts, config.strategy.core, market))
    enforce_minimum_leverage(accounts, config, market, targets)
    assert (
        accounts[0].holdings["STOCK"] == 0
        and accounts[1].holdings == {"STOCK": Decimal(1)}
        and accounts[1].free_cash == -30
    )


@pytest.mark.parametrize(
    "sat_pct, accts, total_money, expected",
    [
        (10, {"acct": {"fixed_assets": {"EQ": 130, "CASH": 2000}}}, 3300, [("acct", "EQ", "130")]),
        (
            50,
            {"acct": {"fixed_assets": {"EQ": 100, "CASH": 1500}}},
            2500,
            [("acct", "EQ", "200"), ("acct", "CASH", "500")],
        ),
        (
            50,
            {"acct": {"fixed_assets": {"EQ": 130, "CASH": 1800}}},
            3100,
            [("acct", "EQ", "200"), ("acct", "CASH", "1100")],
        ),
        (
            50,
            {"acct": {"fixed_assets": {"EQ": 100, "CASH": 600}}},
            2500,
            [("acct", "EQ", "100"), ("acct", "CASH", "600")],
        ),
        (
            90,
            {"acct": {"fixed_assets": {"EQ": 100, "CASH": 1500}}},
            2500,
            [("acct", "EQ", "200"), ("acct", "CASH", "500")],
        ),
        (50, {"acct": {"fixed_assets": {"EQ": Decimal("0.5"), "CASH": 2000}}}, 2005, [("acct", "EQ", "0.5")]),
    ],
)
def test_equity_lot_size_rounds_purchases_up_and_skips_when_exceeded_or_unaffordable(
    sat_pct, accts, total_money, expected
) -> None:
    market = {"CORE": quote(10, "ETF"), "EQ": quote(10)}
    cfg = make_config(accts, satellite={"EQ": sat_pct}, equity_lot_size=100)
    acct = states_from_config(cfg, market)[0]
    allocate_satellite([acct], cfg, market, Decimal(total_money))
    for _, key, val in expected:
        assert (acct.free_cash if key == "CASH" else acct.holdings[key]) == Decimal(val)


def test_equity_lot_size_picks_unowned_holder_with_capacity_while_etf_stays_smaller() -> None:
    market = {"CORE": quote(10, "ETF"), "SAT_ETF": quote(10, "ETF"), "EQ": quote(10)}
    cfg = make_config(
        {"first": {"fixed_assets": {"CASH": 800}}, "second": {"fixed_assets": {"CASH": 1200}}},
        satellite={"EQ": 10, "SAT_ETF": 5},
        equity_lot_size=100,
    )
    accts = states_from_config(cfg, market)
    allocate_satellite(accts, cfg, market, Decimal(2000))
    assert (
        accts[0].holdings.get("EQ", ZERO) == ZERO
        and accts[1].holdings["EQ"] == 100
        and accts[0].holdings["SAT_ETF"] == 10
    )
