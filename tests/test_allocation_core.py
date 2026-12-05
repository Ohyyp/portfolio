# Copyright Ohyyp 2026
# SPDX-License-Identifier: GPL-3.0-or-later

from decimal import Decimal

import pytest
from helpers import make_config, make_state, make_states, quote

from allocation import allocate_core, allocate_satellite, calculate_core_targets, equity_owners, share_capacity
from configuration import ConfigError


def test_core_targets_include_and_deduct_existing_core_positions() -> None:
    market = {"CORE_A": quote(100, "ETF"), "CORE_B": quote(100, "ETF")}
    accounts = make_states(
        {
            "a_holder": {"money": 301, "fixed_assets": {"CORE_A": 1}},
            "b_holder": {"money": 401, "fixed_assets": {"CORE_B": 1}},
            "unassigned": {"money": 498},
        },
        market,
    )
    allocate_core(accounts, {"CORE_A": 40, "CORE_B": 60, "ZERO_CORE": 0}, market)
    assert accounts[0].holdings == {"CORE_A": Decimal(3)}
    assert accounts[1].holdings == {"CORE_B": Decimal(3), "CORE_A": Decimal(1)}
    assert accounts[2].holdings == {"CORE_B": Decimal(4)}
    assert [account.free_cash for account in accounts] == [Decimal(1), Decimal(1), Decimal(98)]


def test_core_assets_use_declared_order_and_account_priority() -> None:
    market = {"A_CORE": quote(100, "ETF"), "Z_CORE": quote(100, "ETF")}
    accounts = make_states({"first": {"money": 500}, "second": {"money": 500}}, market)
    allocate_core(accounts, {"Z_CORE": 60, "A_CORE": 40}, market)
    assert accounts[0].holdings == {"Z_CORE": Decimal(5)}
    assert accounts[1].holdings == {"Z_CORE": Decimal(1), "A_CORE": Decimal(4)}


def test_existing_substitute_counts_toward_core_target_but_new_buys_use_target() -> None:
    market = {"NEW": quote(100, "ETF"), "OLD": quote(100, "ETF"), "OTHER": quote(100, "ETF")}
    account = make_state(market=market, money=1000, fixed_assets={"OLD": 4})
    allocate_core([account], {"NEW": 50, "OTHER": 50}, market, {"OLD": "NEW"})
    assert account.holdings == {"OLD": Decimal(4), "NEW": Decimal(1), "OTHER": Decimal(5)} and account.free_cash == 0


def test_core_surplus_is_frozen_and_cash_is_redistributed() -> None:
    market = {"FIRST": quote(100, "ETF"), "SECOND": quote(100, "ETF"), "SURPLUS": quote(100, "ETF")}
    account = make_state(market=market, money=1000, fixed_assets={"SURPLUS": 8})
    allocate_core([account], {"FIRST": 40, "SECOND": 40, "SURPLUS": 20}, market)
    assert (
        account.holdings == {"SURPLUS": Decimal(8), "FIRST": Decimal(1), "SECOND": Decimal(1)}
        and account.free_cash == 0
    )


def test_core_redistribution_repeats_when_another_asset_becomes_overweight() -> None:
    market = {t: quote(1, "ETF") for t in ("FIRST", "SECOND", "THIRD", "FOURTH")}
    account = make_state(market=market, money=1000, fixed_assets={"FIRST": 600, "SECOND": 250})
    allocate_core([account], {"FIRST": 40, "SECOND": 30, "THIRD": 20, "FOURTH": 10}, market)
    assert account.holdings == {
        "FIRST": Decimal(600),
        "SECOND": Decimal(250),
        "THIRD": Decimal(100),
        "FOURTH": Decimal(50),
    }
    assert account.free_cash == 0


def test_core_redistribution_preserves_the_exact_pool_value() -> None:
    market = {t: quote(1, "ETF") for t in ("OVERWEIGHT", "SECOND", "THIRD")}
    account = make_state(market=market, money=1000, fixed_assets={"OVERWEIGHT": 500})
    targets, holdings = calculate_core_targets([account], {"OVERWEIGHT": 40, "SECOND": 35, "THIRD": 25}, market)
    assert targets["OVERWEIGHT"] == holdings["OVERWEIGHT"] and sum(targets.values(), Decimal(0)) == Decimal(
        "1000.00000"
    )
    assert all(targets[ticker] >= holdings[ticker] for ticker in targets)


def test_core_redistribution_corrects_decimal_precision_residue() -> None:
    core = {"T0": 19, "T1": 5, "T2": 14, "T3": 19, "T4": 5, "T5": 1, "T6": 12, "T7": 25}
    fixed = {"T0": 1768, "T1": 509, "T2": 929, "T3": 225, "T4": 254, "T5": 1118, "T6": 363, "T7": 936}
    market = {t: quote(1, "ETF") for t in core}
    targets, holdings = calculate_core_targets(
        [make_state(market=market, money=7449, fixed_assets=fixed)], core, market
    )
    assert sum(targets.values(), Decimal(0)) == Decimal("7449.00000")
    assert all(targets[ticker] >= holdings[ticker] for ticker in targets)


def test_fixed_shares_keep_input_precision_and_new_core_shares_are_whole() -> None:
    fixed_market = {"FIXED": quote(1)}
    fixed = make_state("fixed", "broker", fixed_market, money=2, fixed_assets={"FIXED": Decimal("1.234567")})
    core_market = {"CORE": quote(3, "ETF")}
    core_acct = make_state("core", "broker", core_market, money=10)
    allocate_core([core_acct], {"CORE": 100}, core_market)
    assert fixed.holdings == fixed.fixed_holdings == {"FIXED": Decimal("1.234567")} and fixed.free_cash == Decimal(
        "0.765433"
    )
    assert core_acct.holdings == {"CORE": Decimal(3)} and core_acct.free_cash == Decimal(1)


def test_core_purchase_floor_uses_all_existing_share_digits() -> None:
    market = {"CORE": quote(1, "ETF")}
    state = make_state(market=market, money=2, fixed_assets={"CORE": "1.000009"})
    allocate_core([state], {"CORE": 100}, market)
    assert state.holdings == {"CORE": Decimal("1.000009")} and state.free_cash == Decimal("0.999991")


def test_sub_display_precision_equity_positions_still_count_as_owners() -> None:
    market = {"STOCK": quote(100)}
    states = make_states(
        {"tiny": {"fixed_assets": {"STOCK": "0.00000001"}}, "other": {"fixed_assets": {"STOCK": 1}}}, market
    )
    with pytest.raises(ConfigError, match="held in multiple accounts"):
        equity_owners(states, market)


def test_combined_rounding_remainders_stay_cash_even_when_another_share_is_affordable() -> None:
    market = {"FIRST": quote(180, "ETF"), "LAST": quote(70, "ETF")}
    account = make_state(market=market, money=1000)
    allocate_core([account], {"FIRST": 50, "LAST": 50}, market)
    assert account.holdings == {"FIRST": Decimal(2), "LAST": Decimal(7)} and account.free_cash == Decimal(150)


def test_allow_purchases_false_excludes_cash_from_buying_while_counting_holdings() -> None:
    market = {"CORE": quote(100, "ETF"), "ALT": quote(50, "ETF"), "HELD_EQ": quote(100)}
    accts = {
        "locked": {"allow_purchases": False, "fixed_assets": {"CORE": 10, "HELD_EQ": 1, "CASH": 1000}},
        "active": {"fixed_assets": {"CASH": 500}},
    }
    locked, active = make_states(accts, market)
    cfg = make_config(accts, core={"CORE": 50, "ALT": 50}, satellite={"HELD_EQ": 20})
    assert share_capacity(locked, Decimal(100)) == 0
    allocate_satellite([locked, active], cfg, market, Decimal(2600))
    assert (
        locked.holdings == {"CORE": Decimal(10), "HELD_EQ": Decimal(1)}
        and active.holdings == {}
        and locked.free_cash == 1000
    )
    targets = allocate_core([locked, active], cfg.strategy.core, market)
    assert targets == {"CORE": Decimal(1000), "ALT": Decimal(500)}
    assert locked.holdings == {"CORE": Decimal(10), "HELD_EQ": Decimal(1)} and locked.free_cash == 1000
    assert active.holdings == {"ALT": Decimal(10)} and active.free_cash == 0
