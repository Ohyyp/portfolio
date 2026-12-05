# Copyright Ohyyp 2026
# SPDX-License-Identifier: GPL-3.0-or-later

from decimal import Decimal

import pytest
from helpers import make_state, make_states, quote

from allocation import apply_portfolio_leverage, determine_buy_shares, distribute_shares, equity_owners
from configuration import ConfigError


@pytest.mark.parametrize("cash", ["0", "1234.567891", "-25.123456"])
def test_account_equity_includes_fixed_cash_without_creating_a_security(cash) -> None:
    market = {"STOCK": quote(100)}
    state = make_state(market=market, fixed_assets={"STOCK": 1, "CASH": Decimal(cash)})
    assert state.holdings == state.fixed_holdings == {"STOCK": Decimal(1)}
    assert state.free_cash == Decimal(cash) and state.base_money == 100 + Decimal(cash)
    assert equity_owners([state], market) == {"STOCK": state}


def test_cash_only_account_requires_no_market_data_and_keeps_usd_precision() -> None:
    state = make_state(fixed_assets={"CASH": Decimal("100.123456789")})
    assert state.holdings == {} and state.base_money == state.free_cash == Decimal("100.123456789")


def test_fixed_cash_cannot_make_account_net_equity_negative() -> None:
    with pytest.raises(ConfigError, match="Net account equity cannot be negative"):
        make_state(fixed_assets={"CASH": -1})


@pytest.mark.parametrize("kind", ["EQUITY", "UNKNOWN", None])
def test_equity_ownership_rejects_duplicate_fractional_non_target_positions(kind) -> None:
    market = {"HELD": quote(100, kind)}
    states = make_states(
        {"first": {"fixed_assets": {"HELD": Decimal("0.4")}}, "second": {"fixed_assets": {"HELD": Decimal("0.6")}}},
        market,
    )
    with pytest.raises(ConfigError, match=r"Equity HELD is held in multiple accounts: broker\.first, broker\.second"):
        distribute_shares({}, states, market)


def test_zero_share_entries_do_not_count_as_an_equity_owner() -> None:
    market = {"STOCK": quote(100)}
    states = make_states({"empty": {"fixed_assets": {"STOCK": 0}}, "owner": {"fixed_assets": {"STOCK": 1}}}, market)
    assert equity_owners(states, market) == {"STOCK": states[1]}


@pytest.mark.parametrize(
    "requested, first_money, second_money, owner, shares",
    [(10, 600, 800, 1, 8), (3, 300, 1000, 0, 3), (4, 350, 390, 0, 3), (1, 0, 100, 1, 1)],
)
def test_unowned_equity_uses_best_request_fulfillment_without_splitting(
    requested, first_money, second_money, owner, shares
) -> None:
    market = {"STOCK": quote(100)}
    states = make_states({"first": {"money": first_money}, "second": {"money": second_money}}, market)
    distribute_shares({"STOCK": requested}, states, market)
    assert states[owner].holdings == {"STOCK": Decimal(shares)} and states[1 - owner].holdings == {}
    assert sum(state.free_cash for state in states) == first_money + second_money - 100 * shares
    distribute_shares({"STOCK": 1}, states, market)
    assert states[1 - owner].holdings == {}


@pytest.mark.parametrize("blocked, owner_money", [(False, 100), (True, 1000)])
def test_equity_owner_cannot_be_bypassed_when_unfunded_or_blocked(blocked, owner_money) -> None:
    market = {"STOCK": quote(100)}
    states = make_states(
        {
            "rich": {"money": 2000},
            "owner": {
                "money": owner_money,
                "fixed_assets": {"STOCK": 1},
                "blocked_assets": ["STOCK"] if blocked else [],
            },
        },
        market,
    )
    distribute_shares({"STOCK": 10}, states, market)
    assert states[0].holdings == {} and states[1].holdings == {"STOCK": Decimal(1)}


def test_best_fulfillment_excludes_blocked_accounts_and_uses_minimum_share_rounding() -> None:
    market = {"STOCK": quote(100)}
    states = make_states(
        {
            "blocked": {"money": 1000, "blocked_assets": ["STOCK"]},
            "borrower": {"money": 0, "leverage_amount": 5, "leverage_mode": "min"},
            "cash": {"money": 99},
        },
        market,
    )
    apply_portfolio_leverage(states)
    distribute_shares({"STOCK": 1}, states, market)
    assert equity_owners(states, market) == {"STOCK": states[1]} and states[1].free_cash == -100
    assert states[0].free_cash == 1000 and states[2].free_cash == 99


def test_etf_placement_keeps_holder_priority_then_ranks_by_fulfillment() -> None:
    market = {"FUND": quote(100, "ETF")}
    states = make_states(
        {
            "non_holder": {"money": 1000},
            "small_holder": {"money": 200, "fixed_assets": {"FUND": 1}},
            "large_holder": {"money": 400, "fixed_assets": {"FUND": 1}},
        },
        market,
    )
    distribute_shares({"FUND": 5}, states, market)
    assert [state.holdings["FUND"] for state in states] == [Decimal(1), Decimal(2), Decimal(4)]


def test_distribution_selects_the_account_that_can_fill_more_shares() -> None:
    market = {"TARGET": quote(100)}
    accounts = make_states({"first": {"money": 200}, "second": {"money": 300}}, market)
    distribute_shares(determine_buy_shares({"TARGET": Decimal(300)}, {"TARGET": Decimal(0)}, market), accounts, market)
    assert accounts[0].holdings == {} and accounts[1].holdings == {"TARGET": Decimal(3)}
    assert accounts[0].free_cash == Decimal(200) and accounts[1].free_cash == 0


def test_distribution_prioritizes_an_existing_position() -> None:
    market = {"TARGET": quote(100)}
    accounts = make_states({"rich": {"money": 500}, "holder": {"money": 300, "fixed_assets": {"TARGET": 1}}}, market)
    distribute_shares({"TARGET": 2}, accounts, market)
    assert accounts[0].holdings == {} and accounts[1].holdings == {"TARGET": Decimal(3)}


def test_distribution_preserves_config_order_between_existing_holders() -> None:
    market = {"TARGET": quote(100, "ETF")}
    accounts = make_states(
        {
            "first": {"money": 300, "fixed_assets": {"TARGET": 1}},
            "second": {"money": 1200, "fixed_assets": {"TARGET": 10}},
        },
        market,
    )
    distribute_shares({"TARGET": 2}, accounts, market)
    assert accounts[0].holdings == {"TARGET": Decimal(3)} and accounts[1].holdings == {"TARGET": Decimal(10)}


def test_distribution_treats_a_substitute_holder_as_an_existing_holder() -> None:
    market = {"NEW": quote(100, "ETF"), "OLD": quote(100, "ETF")}
    accounts = make_states(
        {"non_holder": {"money": 100}, "substitute_holder": {"money": 200, "fixed_assets": {"OLD": 1}}}, market
    )
    distribute_shares({"NEW": 1}, accounts, market, {"OLD": "NEW"})
    assert accounts[0].holdings == {} and accounts[1].holdings == {"OLD": Decimal(1), "NEW": Decimal(1)}


def test_distribution_does_not_add_a_blocked_asset_to_an_existing_position() -> None:
    market = {"TARGET": quote(100, "ETF")}
    accounts = make_states(
        {
            "blocked_holder": {"money": 500, "fixed_assets": {"TARGET": 1}, "blocked_assets": ["target"]},
            "eligible": {"money": 200},
        },
        market,
    )
    distribute_shares({"TARGET": 2}, accounts, market)
    assert accounts[0].holdings == {"TARGET": Decimal(1)} and accounts[0].free_cash == Decimal("400.00000")
    assert accounts[1].holdings == {"TARGET": Decimal(2)} and accounts[1].free_cash == 0


def test_distribution_uses_toml_order_to_break_ties() -> None:
    market = {"TARGET": quote(100)}
    accounts = make_states({"first": {"money": 200}, "second": {"money": 200}}, market)
    distribute_shares({"TARGET": 2}, accounts, market)
    assert accounts[0].holdings == {"TARGET": Decimal(2)} and accounts[1].holdings == {}


def test_distribution_preserves_asset_declaration_order() -> None:
    market = {"A_ETF": quote(100, "ETF"), "A_STOCK": quote(100), "Z_STOCK": quote(100)}
    accounts = make_states({"first": {"money": 100}, "second": {"money": 100}, "third": {"money": 100}}, market)
    distribute_shares({"Z_STOCK": 1, "A_ETF": 1, "A_STOCK": 1}, accounts, market)
    assert [acct.holdings for acct in accounts] == [
        {"Z_STOCK": Decimal(1)},
        {"A_ETF": Decimal(1)},
        {"A_STOCK": Decimal(1)},
    ]
