# Copyright Ohyyp 2026
# SPDX-License-Identifier: GPL-3.0-or-later

from decimal import Decimal

import pytest
from helpers import make_config, make_state, make_states, quote, states_from_config

from allocation import (
    allocate_core,
    apply_portfolio_leverage,
    distribute_shares,
    enforce_minimum_leverage,
    equity_owners,
)
from configuration import ConfigError


def test_minimum_respects_blocks_substitutions_and_zero_weights() -> None:
    market = {t: quote(10, "ETF") for t in ("BLOCKED", "NEW", "OLD", "OTHER", "ZERO")}
    config = make_config(
        {
            "account": {
                "fixed_assets": {"OLD": 10, "BLOCKED": Decimal("1.25")},
                "leverage_amount": 5,
                "leverage_mode": "min",
                "blocked_assets": ["BLOCKED"],
            }
        },
        core={"NEW": 50, "OTHER": 50, "ZERO": 0},
        satellite={"BLOCKED": 10},
        substitutions={"OLD": "NEW"},
    )
    account = states_from_config(config, market)[0]
    apply_portfolio_leverage([account])
    targets = {"BLOCKED": Decimal(50), "NEW": Decimal(100), "OTHER": Decimal(5), "ZERO": Decimal(0)}
    enforce_minimum_leverage([account], config, market, targets)
    assert (
        account.holdings == {"OLD": Decimal(10), "BLOCKED": Decimal("1.25"), "OTHER": Decimal(1)}
        and account.free_cash == -10
    )


def test_minimum_fails_when_every_positive_weight_asset_is_blocked() -> None:
    config = make_config(
        {"account": {"money": 100, "leverage_amount": 20, "leverage_mode": "min", "blocked_assets": ["CORE"]}},
        satellite={"UNUSED": 0},
    )
    account = states_from_config(config, {"CORE": quote(10, "ETF")})[0]
    apply_portfolio_leverage([account])
    with pytest.raises(ConfigError, match="no eligible asset"):
        enforce_minimum_leverage([account], config, {"CORE": quote(10, "ETF")}, {"CORE": Decimal(120)})


def test_minimum_reassignment_skips_blocked_purchases_and_preserves_asset_order() -> None:
    market = {"BLOCKED": quote(1), "EXPENSIVE": quote(30, "ETF"), "CHEAP": quote(10, "ETF")}
    config = make_config(
        {
            "donor": {"money": 100},
            "borrower": {"money": 0, "leverage_amount": 5, "leverage_mode": "min", "blocked_assets": ["BLOCKED"]},
        },
        core={"EXPENSIVE": 50, "CHEAP": 50},
        satellite={"BLOCKED": 50},
    )
    accounts = states_from_config(config, market)
    apply_portfolio_leverage(accounts)
    distribute_shares({"BLOCKED": 5, "EXPENSIVE": 1, "CHEAP": 1}, accounts, market)
    enforce_minimum_leverage(accounts, config, market, {})
    assert accounts[1].holdings == {"EXPENSIVE": Decimal(1)} and accounts[1].free_cash == -30
    assert accounts[0].holdings["BLOCKED"] == 5 and accounts[0].holdings["CHEAP"] == 1


def test_minimum_top_up_breaks_score_ties_by_overshoot_then_declaration_order() -> None:
    market = {"EXPENSIVE": quote(20), "FIRST": quote(10), "SECOND": quote(10)}
    config = make_config(
        {"account": {"money": 0, "leverage_amount": 5, "leverage_mode": "min"}},
        core={"EXPENSIVE": 50, "FIRST": 25, "SECOND": 25},
        satellite={"UNUSED": 0},
        equity_lot_size=1,
    )
    account = states_from_config(config, market)[0]
    apply_portfolio_leverage([account])
    targets = {"EXPENSIVE": Decimal(10), "FIRST": Decimal(5), "SECOND": Decimal(5)}
    enforce_minimum_leverage([account], config, market, targets)
    assert account.holdings == {"FIRST": Decimal(1)} and account.free_cash == -10
    enforce_minimum_leverage([account], config, market, targets)
    assert account.holdings == {"FIRST": Decimal(1)}


def test_minimum_closes_the_borrower_at_the_boundary_without_a_second_shared_asset() -> None:
    market = {"FIRST": quote(70, "ETF"), "LATER": quote(10, "ETF")}
    accounts = make_states(
        {"borrower": {"money": 100, "leverage_amount": 20, "leverage_mode": "min"}, "other": {"money": 200}}, market
    )
    apply_portfolio_leverage(accounts)
    distribute_shares({"FIRST": 3, "LATER": 5}, accounts, market)
    assert accounts[0].holdings == {"FIRST": Decimal(2)} and accounts[0].free_cash == -40
    assert accounts[1].holdings == {"FIRST": Decimal(1), "LATER": Decimal(5)} and accounts[1].free_cash == 80


def test_minimum_respects_blocks_and_does_not_reopen_a_closed_existing_holder() -> None:
    market = {t: quote(70, "ETF") for t in ("BLOCKED", "BOUNDARY", "HELD")}
    accounts = make_states(
        {
            "borrower": {
                "money": 170,
                "fixed_assets": {"HELD": 1},
                "leverage_amount": 20,
                "leverage_mode": "min",
                "blocked_assets": ["BLOCKED"],
            },
            "other": {"money": 210},
        },
        market,
    )
    apply_portfolio_leverage(accounts)
    distribute_shares({"BLOCKED": 1, "BOUNDARY": 3, "HELD": 1}, accounts, market)
    assert accounts[0].holdings == {"HELD": Decimal(1), "BOUNDARY": Decimal(2)} and accounts[0].free_cash == -40
    assert accounts[1].holdings == {"BLOCKED": Decimal(1), "BOUNDARY": Decimal(1), "HELD": Decimal(1)}


def test_satellite_minimum_overshoot_does_not_reduce_other_accounts_core_buying_power() -> None:
    market = {"SAT": quote(70), "CORE": quote(10, "ETF")}
    accounts = make_states(
        {"borrower": {"money": 100, "leverage_amount": 20, "leverage_mode": "min"}, "other": {"money": 200}}, market
    )
    apply_portfolio_leverage(accounts)
    distribute_shares({"SAT": 2}, accounts, market)
    allocate_core(accounts, {"CORE": 100}, market)
    assert accounts[0].holdings == {"SAT": Decimal(2)} and accounts[0].free_cash == -40
    assert accounts[1].holdings == {"CORE": Decimal(20)} and accounts[1].free_cash == 0


def test_derivatives_equity_adds_to_net_equity_while_keeping_margin_debt_linked_to_cash() -> None:
    market = {"CORE": quote(50, "ETF")}
    acct = make_state(
        market=market,
        fixed_assets={"CORE": 10, "CASH": Decimal(-200)},
        derivatives_equity=Decimal(80),
        leverage_amount=Decimal(500),
        leverage_mode="min",
    )
    apply_portfolio_leverage([acct])
    assert acct.base_money == 380 and acct.free_cash == -200 and acct.derivatives_equity == 80
    enforce_minimum_leverage(
        [acct],
        make_config({"account": {"fixed_assets": {"CORE": 10, "CASH": -200}}}, satellite={"CORE_S": 0}),
        market,
        allocate_core([acct], {"CORE": 100}, market),
    )
    assert acct.holdings == {"CORE": Decimal(16)} and acct.free_cash == -500


def test_crypto_spans_accounts_counts_toward_equity_and_preserves_free_cash() -> None:
    market = {"CORE": quote(50, "ETF"), "BTC-USD": quote(50000, "CRYPTOCURRENCY")}
    accts = make_states(
        {
            "first": {
                "fixed_assets": {"CORE": 10, "CASH": Decimal(-100)},
                "crypto": {"BTC": Decimal("0.01")},
                "leverage_amount": Decimal(200),
                "leverage_mode": "min",
            },
            "second": {"crypto": {"BTC": Decimal("0.02")}},
        },
        market,
    )
    assert equity_owners(accts, market) == {}
    apply_portfolio_leverage(accts)
    assert (accts[0].base_money, accts[0].free_cash, accts[1].base_money, accts[1].free_cash) == (900, -100, 1000, 0)
    enforce_minimum_leverage(
        accts,
        make_config(
            {"first": {"fixed_assets": {"CORE": 10, "CASH": -100}, "crypto": {"BTC": "0.01"}}}, satellite={"CORE_S": 0}
        ),
        market,
        allocate_core(accts, {"CORE": 100}, market),
    )
    assert (
        accts[0].holdings == {"CORE": Decimal(12)}
        and accts[0].crypto == {"BTC": Decimal("0.01")}
        and accts[0].free_cash == -200
    )
    assert accts[1].crypto == {"BTC": Decimal("0.02")}


def test_explicit_money_with_crypto_deducts_both_securities_and_crypto() -> None:
    market = {"CORE": quote(50, "ETF"), "BTC-USD": quote(50000, "CRYPTOCURRENCY")}
    explicit = make_state(market=market, money=Decimal(1000), fixed_assets={"CORE": 4}, crypto={"BTC": Decimal("0.01")})
    assert explicit.base_money == 1000 and explicit.free_cash == 300


def test_enforce_minimum_leverage_respects_equity_lot_size() -> None:
    lot_market = {"CORE": quote(100, "ETF"), "EQ": quote(10)}
    lot_cfg = make_config(
        {"acct": {"fixed_assets": {"EQ": 100, "CORE": 5, "CASH": 100}, "leverage_amount": 500, "leverage_mode": "min"}},
        satellite={"EQ": 10},
        equity_lot_size=100,
    )
    lot_acct = states_from_config(lot_cfg, lot_market)[0]
    apply_portfolio_leverage([lot_acct])
    enforce_minimum_leverage([lot_acct], lot_cfg, lot_market, {"EQ": Decimal(1000), "CORE": Decimal(2000)})
    assert int(lot_acct.holdings["EQ"]) % 100 == 0 and lot_acct.free_cash == -500
