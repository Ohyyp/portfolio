# Copyright Ohyyp 2026
# SPDX-License-Identifier: GPL-3.0-or-later

from decimal import Decimal

import pytest

from allocation import (
    AccountState,
    allocate_core,
    allocate_satellite,
    apply_portfolio_leverage,
    calculate_core_targets,
    determine_buy_shares,
    distribute_shares,
    enforce_minimum_leverage,
    equity_owners,
)
from configuration import AccountConfig, Config, ConfigError
from market_data import MarketQuote


def quote(price: str, quote_type: str = "EQUITY") -> MarketQuote:
    return MarketQuote(price=Decimal(price), quote_type=quote_type)


@pytest.mark.parametrize("cash", ["0", "1234.567891", "-25.123456"])
def test_account_equity_includes_fixed_cash_without_creating_a_security(cash) -> None:
    market = {"STOCK": quote("100")}
    state = AccountState("account", "broker", AccountConfig(fixed_assets={"STOCK": 1, "CASH": Decimal(cash)}), market)

    assert state.holdings == state.fixed_holdings == {"STOCK": Decimal(1)}
    assert state.free_cash == Decimal(cash)
    assert state.base_money == 100 + Decimal(cash)
    assert equity_owners([state], market) == {"STOCK": state}


def test_cash_only_account_requires_no_market_data_and_keeps_usd_precision() -> None:
    state = AccountState("account", "broker", AccountConfig(fixed_assets={"CASH": Decimal("100.123456789")}), {})
    assert state.holdings == {}
    assert state.base_money == state.free_cash == Decimal("100.123456789")


def test_fixed_cash_cannot_make_account_net_equity_negative() -> None:
    with pytest.raises(ConfigError, match="Net account equity cannot be negative"):
        AccountState("account", "broker", AccountConfig(fixed_assets={"CASH": -1}), {})


@pytest.mark.parametrize("kind", ["EQUITY", "UNKNOWN", None])
def test_equity_ownership_rejects_duplicate_fractional_non_target_positions(kind) -> None:
    market = {"HELD": quote("100", kind)}
    states = [
        AccountState("first", "broker", AccountConfig(fixed_assets={"HELD": Decimal("0.4")}), market),
        AccountState("second", "broker", AccountConfig(fixed_assets={"HELD": Decimal("0.6")}), market),
    ]

    with pytest.raises(ConfigError, match=r"Equity HELD is held in multiple accounts: broker\.first, broker\.second"):
        distribute_shares({}, states, market)


def test_zero_share_entries_do_not_count_as_an_equity_owner() -> None:
    market = {"STOCK": quote("100")}
    states = [
        AccountState("empty", "broker", AccountConfig(fixed_assets={"STOCK": 0}), market),
        AccountState("owner", "broker", AccountConfig(fixed_assets={"STOCK": 1}), market),
    ]

    assert equity_owners(states, market) == {"STOCK": states[1]}


@pytest.mark.parametrize(
    "requested, first_money, second_money, owner, shares",
    [(10, 600, 800, 1, 8), (3, 300, 1000, 0, 3), (4, 350, 390, 0, 3), (1, 0, 100, 1, 1)],
)
def test_unowned_equity_uses_best_request_fulfillment_without_splitting(
    requested, first_money, second_money, owner, shares
) -> None:
    market = {"STOCK": quote("100")}
    states = [
        AccountState("first", "broker", AccountConfig(money=first_money), market),
        AccountState("second", "broker", AccountConfig(money=second_money), market),
    ]

    distribute_shares({"STOCK": requested}, states, market)

    assert states[owner].holdings == {"STOCK": Decimal(shares)}
    assert states[1 - owner].holdings == {}
    assert sum(state.free_cash for state in states) == first_money + second_money - 100 * shares
    distribute_shares({"STOCK": 1}, states, market)
    assert states[1 - owner].holdings == {}


@pytest.mark.parametrize("blocked, owner_money", [(False, 100), (True, 1000)])
def test_equity_owner_cannot_be_bypassed_when_unfunded_or_blocked(blocked, owner_money) -> None:
    market = {"STOCK": quote("100")}
    states = [
        AccountState("rich", "broker", AccountConfig(money=2000), market),
        AccountState(
            "owner",
            "broker",
            AccountConfig(money=owner_money, fixed_assets={"STOCK": 1}, blocked_assets=["STOCK"] if blocked else []),
            market,
        ),
    ]

    distribute_shares({"STOCK": 10}, states, market)

    assert states[0].holdings == {}
    assert states[1].holdings == {"STOCK": Decimal(1)}


def test_best_fulfillment_excludes_blocked_accounts_and_uses_minimum_share_rounding() -> None:
    market = {"STOCK": quote("100")}
    states = [
        AccountState("blocked", "broker", AccountConfig(money=1000, blocked_assets=["STOCK"]), market),
        AccountState("borrower", "broker", AccountConfig(money=0, leverage_amount=5, leverage_mode="min"), market),
        AccountState("cash", "broker", AccountConfig(money=99), market),
    ]
    apply_portfolio_leverage(states)

    distribute_shares({"STOCK": 1}, states, market)

    assert equity_owners(states, market) == {"STOCK": states[1]}
    assert states[1].free_cash == -100
    assert states[0].free_cash == 1000
    assert states[2].free_cash == 99


def test_etf_placement_keeps_holder_priority_then_ranks_by_fulfillment() -> None:
    market = {"FUND": quote("100", "ETF")}
    states = [
        AccountState("non_holder", "broker", AccountConfig(money=1000), market),
        AccountState("small_holder", "broker", AccountConfig(money=200, fixed_assets={"FUND": 1}), market),
        AccountState("large_holder", "broker", AccountConfig(money=400, fixed_assets={"FUND": 1}), market),
    ]

    distribute_shares({"FUND": 5}, states, market)

    assert [state.holdings["FUND"] for state in states] == [Decimal(1), Decimal(2), Decimal(4)]


def test_satellite_positive_percentage_is_partially_filled_in_one_account() -> None:
    config = Config(
        strategy={"core": {"CORE": 100}, "satellite": {"STOCK": 50}},
        accounts={"broker": {"first": {"money": 100}, "second": {"money": 200}}},
    )
    market = {"STOCK": quote("100")}
    states = [AccountState(name, "broker", account, market) for name, account in config.accounts["broker"].items()]

    targets = allocate_satellite(states, config, market, Decimal(1000))

    assert targets == {"STOCK": 500}
    assert states[0].holdings == {}
    assert states[1].holdings == {"STOCK": Decimal(2)}
    assert states[0].free_cash == 100


@pytest.mark.parametrize("fixed", [0, 1])
def test_minimum_borrowing_never_reassigns_an_equity_or_splits_its_position(fixed) -> None:
    config = Config(
        strategy={"core": {"CORE": 100}, "satellite": {"STOCK": 50}},
        accounts={
            "broker": {
                "donor": {"money": 300, "fixed_assets": {"STOCK": fixed}},
                "borrower": {"money": 0, "leverage_amount": 20, "leverage_mode": "min"},
            }
        },
    )
    market = {"STOCK": quote("100"), "CORE": quote("30", "ETF")}
    states = [AccountState(name, "broker", account, market) for name, account in config.accounts["broker"].items()]
    apply_portfolio_leverage(states)
    distribute_shares({"STOCK": 2}, states, market)

    enforce_minimum_leverage(states, config, market, {"STOCK": Decimal(150), "CORE": Decimal(170)})

    assert states[0].holdings == {"STOCK": Decimal(fixed + 2)}
    assert states[1].holdings == {"CORE": Decimal(1)}
    assert states[1].free_cash == -30
    assert equity_owners(states, market) == {"STOCK": states[0]}


def test_minimum_borrowing_still_fails_if_only_equities_owned_elsewhere_are_available() -> None:
    config = Config(
        strategy={"core": {"CORE": 100}, "satellite": {"STOCK": 50}},
        accounts={
            "broker": {
                "owner": {"fixed_assets": {"STOCK": 1}},
                "borrower": {"money": 0, "leverage_amount": 20, "leverage_mode": "min", "blocked_assets": ["CORE"]},
            }
        },
    )
    market = {"STOCK": quote("100"), "CORE": quote("30", "ETF")}
    states = [AccountState(name, "broker", account, market) for name, account in config.accounts["broker"].items()]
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
    config = Config(
        strategy={"core": {"CORE": 100}, "satellite": {"STOCK": percentage}},
        accounts={"broker": {"account": {"money": 10000, "fixed_assets": {"STOCK": Decimal(fixed)}}}},
    )
    account = AccountState("account", "broker", config.accounts["broker"]["account"], market)

    targets = allocate_satellite([account], config, market, Decimal(10000))

    assert targets == {"STOCK": Decimal(10000) * percentage / 100}
    assert account.holdings["STOCK"] == Decimal(expected)
    assert account.holdings["STOCK"] * market["STOCK"].price >= targets["STOCK"]
    assert account.free_cash + account.holdings["STOCK"] * market["STOCK"].price == 10000
    assert (account.holdings["STOCK"] - Decimal(fixed)) % 1 == 0


def test_etf_satellite_minimum_is_portfolio_wide_and_respects_blocked_existing_holdings() -> None:
    config = Config(
        strategy={"core": {"CORE": 100}, "satellite": {"STOCK": 0}},
        accounts={
            "broker": {
                "first": {"money": 100, "fixed_assets": {"STOCK": Decimal("0.4")}, "blocked_assets": ["STOCK"]},
                "second": {"money": 100, "fixed_assets": {"STOCK": Decimal("0.6")}, "blocked_assets": ["STOCK"]},
            }
        },
    )
    market = {"STOCK": quote("100", "ETF")}
    accounts = [AccountState(name, "broker", account, market) for name, account in config.accounts["broker"].items()]

    allocate_satellite(accounts, config, market, Decimal(200))

    assert [state.holdings["STOCK"] for state in accounts] == [Decimal("0.4"), Decimal("0.6")]


@pytest.mark.parametrize("fixed, expected", [("2", "0"), ("0.5", "1")])
def test_satellite_substitutes_count_toward_share_and_exposure_minimums(fixed, expected) -> None:
    config = Config(
        strategy={"core": {"CORE": 100}, "satellite": {"NEW": 3}},
        accounts={"broker": {"account": {"money": 1000, "fixed_assets": {"OLD": Decimal(fixed)}}}},
        instruments={"substitutions": {"OLD": "NEW"}},
    )
    market = {"NEW": quote("100", "ETF"), "OLD": quote("200", "ETF")}
    account = AccountState("account", "broker", config.accounts["broker"]["account"], market)

    allocate_satellite([account], config, market, Decimal(1000))

    assert account.holdings.get("NEW", 0) == Decimal(expected)
    assert account.holdings["OLD"] == Decimal(fixed)


@pytest.mark.parametrize(
    "accounts",
    [
        {"account": {"money": 99}},
        {"account": {"money": 1000, "blocked_assets": ["STOCK"]}},
        {"first": {"money": 60}, "second": {"money": 60}},
    ],
)
def test_satellite_unfillable_minimum_leaves_cash_without_error(accounts) -> None:
    config = Config(strategy={"core": {"CORE": 100}, "satellite": {"STOCK": 0}}, accounts={"broker": accounts})
    market = {"STOCK": quote("100")}
    states = [AccountState(name, "broker", account, market) for name, account in config.accounts["broker"].items()]

    before = [state.free_cash for state in states]
    allocate_satellite(states, config, market, sum((state.base_money for state in states), Decimal(0)))

    assert all(not state.holdings for state in states)
    assert [state.free_cash for state in states] == before


def test_satellite_minimum_purchases_preserve_declaration_order() -> None:
    config = Config(
        strategy={"core": {"CORE": 100}, "satellite": {"FIRST": 0, "SECOND": 0}},
        accounts={"broker": {"account": {"money": 150}}},
    )
    market = {"FIRST": quote("100"), "SECOND": quote("100")}
    account = AccountState("account", "broker", config.accounts["broker"]["account"], market)

    allocate_satellite([account], config, market, Decimal(150))

    assert account.holdings == {"FIRST": Decimal(1)}
    assert account.free_cash == 50


@pytest.mark.parametrize("mode, amount, succeeds", [("max", 10, True), ("max", 9, False), ("min", 5, True)])
def test_satellite_minimum_respects_borrowing_constraints(mode, amount, succeeds) -> None:
    config = Config(
        strategy={"core": {"CORE": 100}, "satellite": {"STOCK": 0}},
        accounts={"broker": {"account": {"money": 100, "leverage_amount": amount, "leverage_mode": mode}}},
    )
    market = {"STOCK": quote("110")}
    account = AccountState("account", "broker", config.accounts["broker"]["account"], market)
    apply_portfolio_leverage([account])

    allocate_satellite([account], config, market, Decimal(100 + amount))
    if succeeds:
        assert account.holdings == {"STOCK": Decimal(1)}
        assert account.free_cash == -10
    else:
        assert account.holdings == {}
        assert account.free_cash == 100


def test_minimum_borrowing_can_reassign_zero_percent_satellite_purchases() -> None:
    config = Config(
        strategy={"core": {"CORE": 100}, "satellite": {"STOCK": 0}},
        accounts={
            "broker": {
                "donor": {"money": 100},
                "borrower": {"money": 0, "leverage_amount": 20, "leverage_mode": "min", "blocked_assets": ["CORE"]},
            }
        },
    )
    market = {"STOCK": quote("30", "ETF"), "CORE": quote("10", "ETF")}
    accounts = [AccountState(name, "broker", account, market) for name, account in config.accounts["broker"].items()]
    apply_portfolio_leverage(accounts)
    targets = allocate_satellite(accounts, config, market, Decimal(120))
    targets.update(allocate_core(accounts, config.strategy.core, market))

    enforce_minimum_leverage(accounts, config, market, targets)

    assert accounts[0].holdings["STOCK"] == 0
    assert accounts[1].holdings == {"STOCK": Decimal(1)}
    assert accounts[1].free_cash == -30


def test_distribution_selects_the_account_that_can_fill_more_shares() -> None:
    market = {"TARGET": quote("100")}
    accounts = [
        AccountState(
            "first",
            "broker",
            AccountConfig(money=200),
            market,
        ),
        AccountState(
            "second",
            "broker",
            AccountConfig(money=300),
            market,
        ),
    ]

    purchases = determine_buy_shares({"TARGET": Decimal("300")}, {"TARGET": Decimal("0")}, market)
    distribute_shares(purchases, accounts, market)

    assert accounts[0].holdings == {}
    assert accounts[1].holdings == {"TARGET": Decimal("3")}
    assert accounts[0].free_cash == Decimal("200")
    assert accounts[1].free_cash == Decimal("0")


def test_distribution_prioritizes_an_existing_position() -> None:
    market = {"TARGET": quote("100")}
    accounts = [
        AccountState("rich", "broker", AccountConfig(money=500), market),
        AccountState(
            "holder",
            "broker",
            AccountConfig(money=300, fixed_assets={"TARGET": 1}),
            market,
        ),
    ]

    distribute_shares({"TARGET": 2}, accounts, market)

    assert accounts[0].holdings == {}
    assert accounts[1].holdings == {"TARGET": Decimal("3")}


def test_distribution_preserves_config_order_between_existing_holders() -> None:
    market = {"TARGET": quote("100", "ETF")}
    accounts = [
        AccountState("first", "broker", AccountConfig(money=300, fixed_assets={"TARGET": 1}), market),
        AccountState("second", "broker", AccountConfig(money=1200, fixed_assets={"TARGET": 10}), market),
    ]

    distribute_shares({"TARGET": 2}, accounts, market)

    assert accounts[0].holdings == {"TARGET": Decimal("3")}
    assert accounts[1].holdings == {"TARGET": Decimal("10")}


def test_distribution_treats_a_substitute_holder_as_an_existing_holder() -> None:
    market = {
        "NEW": quote("100", "ETF"),
        "OLD": quote("100", "ETF"),
    }
    accounts = [
        AccountState("non_holder", "broker", AccountConfig(money=100), market),
        AccountState("substitute_holder", "broker", AccountConfig(money=200, fixed_assets={"OLD": 1}), market),
    ]

    distribute_shares({"NEW": 1}, accounts, market, {"OLD": "NEW"})

    assert accounts[0].holdings == {}
    assert accounts[1].holdings == {"OLD": Decimal("1"), "NEW": Decimal("1")}


def test_distribution_does_not_add_a_blocked_asset_to_an_existing_position() -> None:
    market = {"TARGET": quote("100", "ETF")}
    accounts = [
        AccountState(
            "blocked_holder",
            "broker",
            AccountConfig(money=500, fixed_assets={"TARGET": 1}, blocked_assets=["target"]),
            market,
        ),
        AccountState("eligible", "broker", AccountConfig(money=200), market),
    ]

    distribute_shares({"TARGET": 2}, accounts, market)

    assert accounts[0].holdings == {"TARGET": Decimal("1")}
    assert accounts[0].free_cash == Decimal("400.00000")
    assert accounts[1].holdings == {"TARGET": Decimal("2")}
    assert accounts[1].free_cash == Decimal("0")


def test_distribution_uses_toml_order_to_break_ties() -> None:
    market = {"TARGET": quote("100")}
    accounts = [
        AccountState("first", "broker", AccountConfig(money=200), market),
        AccountState("second", "broker", AccountConfig(money=200), market),
    ]

    distribute_shares({"TARGET": 2}, accounts, market)

    assert accounts[0].holdings == {"TARGET": Decimal("2")}
    assert accounts[1].holdings == {}


def test_distribution_preserves_asset_declaration_order() -> None:
    market = {
        "A_ETF": quote("100", "ETF"),
        "A_STOCK": quote("100"),
        "Z_STOCK": quote("100"),
    }
    accounts = [
        AccountState("first", "broker", AccountConfig(money=100), market),
        AccountState("second", "broker", AccountConfig(money=100), market),
        AccountState("third", "broker", AccountConfig(money=100), market),
    ]

    distribute_shares(
        {"Z_STOCK": 1, "A_ETF": 1, "A_STOCK": 1},
        accounts,
        market,
    )

    assert accounts[0].holdings == {"Z_STOCK": Decimal("1")}
    assert accounts[1].holdings == {"A_ETF": Decimal("1")}
    assert accounts[2].holdings == {"A_STOCK": Decimal("1")}


def test_core_targets_include_and_deduct_existing_core_positions() -> None:
    market = {
        "CORE_A": quote("100", "ETF"),
        "CORE_B": quote("100", "ETF"),
    }
    accounts = [
        AccountState(
            "a_holder",
            "broker",
            AccountConfig(money=301, fixed_assets={"CORE_A": 1}),
            market,
        ),
        AccountState(
            "b_holder",
            "broker",
            AccountConfig(money=401, fixed_assets={"CORE_B": 1}),
            market,
        ),
        AccountState("unassigned", "broker", AccountConfig(money=498), market),
    ]

    allocate_core(
        accounts,
        {
            "CORE_A": 40,
            "CORE_B": 60,
            "ZERO_CORE": 0,
        },
        market,
    )

    assert accounts[0].holdings == {"CORE_A": Decimal("3")}
    assert accounts[1].holdings == {
        "CORE_B": Decimal("3"),
        "CORE_A": Decimal("1"),
    }
    assert accounts[2].holdings == {"CORE_B": Decimal("4")}
    assert [account.free_cash for account in accounts] == [Decimal("1"), Decimal("1"), Decimal("98")]


def test_core_assets_use_declared_order_and_account_priority() -> None:
    market = {
        "A_CORE": quote("100", "ETF"),
        "Z_CORE": quote("100", "ETF"),
    }
    accounts = [
        AccountState("first", "broker", AccountConfig(money=500), market),
        AccountState("second", "broker", AccountConfig(money=500), market),
    ]

    allocate_core(
        accounts,
        {"Z_CORE": 60, "A_CORE": 40},
        market,
    )

    assert accounts[0].holdings == {
        "Z_CORE": Decimal("5"),
    }
    assert accounts[1].holdings == {
        "Z_CORE": Decimal("1"),
        "A_CORE": Decimal("4"),
    }


def test_existing_substitute_counts_toward_core_target_but_new_buys_use_target() -> None:
    market = {
        "NEW": quote("100", "ETF"),
        "OLD": quote("100", "ETF"),
        "OTHER": quote("100", "ETF"),
    }
    account = AccountState(
        "account",
        "broker",
        AccountConfig(money=1000, fixed_assets={"OLD": 4}),
        market,
    )

    allocate_core(
        [account],
        {"NEW": 50, "OTHER": 50},
        market,
        {"OLD": "NEW"},
    )

    assert account.holdings == {
        "OLD": Decimal("4"),
        "NEW": Decimal("1"),
        "OTHER": Decimal("5"),
    }
    assert account.free_cash == Decimal("0")


def test_core_surplus_is_frozen_and_cash_is_redistributed() -> None:
    market = {
        "FIRST": quote("100", "ETF"),
        "SECOND": quote("100", "ETF"),
        "SURPLUS": quote("100", "ETF"),
    }
    account = AccountState(
        "account",
        "broker",
        AccountConfig(money=1000, fixed_assets={"SURPLUS": 8}),
        market,
    )

    allocate_core(
        [account],
        {"FIRST": 40, "SECOND": 40, "SURPLUS": 20},
        market,
    )

    assert account.holdings == {
        "SURPLUS": Decimal("8"),
        "FIRST": Decimal("1"),
        "SECOND": Decimal("1"),
    }
    assert account.free_cash == Decimal("0")


def test_core_redistribution_repeats_when_another_asset_becomes_overweight() -> None:
    market = {ticker: quote("1", "ETF") for ticker in ("FIRST", "SECOND", "THIRD", "FOURTH")}
    account = AccountState(
        "account",
        "broker",
        AccountConfig(money=1000, fixed_assets={"FIRST": 600, "SECOND": 250}),
        market,
    )

    allocate_core(
        [account],
        {"FIRST": 40, "SECOND": 30, "THIRD": 20, "FOURTH": 10},
        market,
    )

    assert account.holdings == {
        "FIRST": Decimal("600"),
        "SECOND": Decimal("250"),
        "THIRD": Decimal("100"),
        "FOURTH": Decimal("50"),
    }
    assert account.free_cash == Decimal("0")


def test_core_redistribution_preserves_the_exact_pool_value() -> None:
    market = {ticker: quote("1", "ETF") for ticker in ("OVERWEIGHT", "SECOND", "THIRD")}
    account = AccountState(
        "account",
        "broker",
        AccountConfig(money=1000, fixed_assets={"OVERWEIGHT": 500}),
        market,
    )

    targets, holdings = calculate_core_targets(
        [account],
        {"OVERWEIGHT": 40, "SECOND": 35, "THIRD": 25},
        market,
    )

    assert targets["OVERWEIGHT"] == holdings["OVERWEIGHT"]
    assert sum(targets.values(), Decimal("0")) == Decimal("1000.00000")
    assert all(targets[ticker] >= holdings[ticker] for ticker in targets)


def test_core_redistribution_corrects_decimal_precision_residue() -> None:
    core = {"T0": 19, "T1": 5, "T2": 14, "T3": 19, "T4": 5, "T5": 1, "T6": 12, "T7": 25}
    fixed_assets = {"T0": 1768, "T1": 509, "T2": 929, "T3": 225, "T4": 254, "T5": 1118, "T6": 363, "T7": 936}
    market = {ticker: quote("1", "ETF") for ticker in core}
    account = AccountState(
        "account",
        "broker",
        AccountConfig(money=7449, fixed_assets=fixed_assets),
        market,
    )

    targets, holdings = calculate_core_targets([account], core, market)

    assert sum(targets.values(), Decimal("0")) == Decimal("7449.00000")
    assert all(targets[ticker] >= holdings[ticker] for ticker in targets)


def test_fixed_shares_keep_input_precision_and_new_core_shares_are_whole() -> None:
    fixed_market = {"FIXED": quote("1")}
    fixed_account = AccountState(
        "fixed",
        "broker",
        AccountConfig(money=2, fixed_assets={"FIXED": Decimal("1.234567")}),
        fixed_market,
    )
    core_market = {"CORE": quote("3", "ETF")}
    core_account = AccountState(
        "core",
        "broker",
        AccountConfig(money=10),
        core_market,
    )

    allocate_core(
        [core_account],
        {"CORE": 100},
        core_market,
    )

    assert fixed_account.holdings == fixed_account.fixed_holdings == {"FIXED": Decimal("1.234567")}
    assert fixed_account.free_cash == Decimal("0.765433")
    assert core_account.holdings == {"CORE": Decimal("3")}
    assert core_account.free_cash == Decimal("1")


def test_core_purchase_floor_uses_all_existing_share_digits() -> None:
    market = {"CORE": quote("1", "ETF")}
    state = AccountState("account", "broker", AccountConfig(money=2, fixed_assets={"CORE": "1.000009"}), market)

    allocate_core([state], {"CORE": 100}, market)

    assert state.holdings == {"CORE": Decimal("1.000009")}
    assert state.free_cash == Decimal("0.999991")


def test_sub_display_precision_equity_positions_still_count_as_owners() -> None:
    market = {"STOCK": quote("100")}
    states = [
        AccountState("tiny", "broker", AccountConfig(fixed_assets={"STOCK": "0.00000001"}), market),
        AccountState("other", "broker", AccountConfig(fixed_assets={"STOCK": 1}), market),
    ]
    with pytest.raises(ConfigError, match="held in multiple accounts"):
        equity_owners(states, market)


def test_leverage_rate_uses_total_portfolio_equity_and_stays_in_its_account() -> None:
    market = {"FIXED": quote("200")}
    accounts = [
        AccountState(
            "leveraged",
            "broker",
            AccountConfig(money=100, leverage_rate=10),
            market,
        ),
        AccountState(
            "fixed_only",
            "broker",
            AccountConfig(fixed_assets={"FIXED": Decimal("1.5")}),
            market,
        ),
    ]

    apply_portfolio_leverage(accounts)

    assert accounts[0].leverage_limit == Decimal("40.0")
    assert accounts[0].free_cash == Decimal("100")
    assert accounts[1].leverage_limit == Decimal("0")
    assert accounts[1].free_cash == Decimal("0.0")


def test_leverage_amount_sets_a_fixed_budget_in_its_account() -> None:
    accounts = [
        AccountState(
            "leveraged",
            "broker",
            AccountConfig(money=100, leverage_amount=Decimal("500.25")),
            {},
        ),
        AccountState("other", "broker", AccountConfig(money=900), {}),
    ]

    apply_portfolio_leverage(accounts)

    assert accounts[0].leverage_limit == Decimal("500.25")
    assert accounts[0].free_cash == Decimal("100")
    assert accounts[1].leverage_limit == Decimal("0")


def test_leverage_is_buying_power_and_purchases_create_negative_cash() -> None:
    market = {
        "FIXED": quote("100"),
        "TARGET": quote("6"),
    }
    account = AccountState(
        "leveraged",
        "broker",
        AccountConfig(money=100, fixed_assets={"FIXED": 1}, leverage_rate=10),
        market,
    )
    apply_portfolio_leverage([account])

    distribute_shares({"TARGET": 2}, [account], market)

    assert account.holdings == {"FIXED": Decimal("1"), "TARGET": Decimal("1")}
    assert account.leverage_limit == Decimal("10.0")
    assert account.free_cash == Decimal("-6.00000")


def test_fixed_holdings_above_configured_money_represent_existing_debt(capsys) -> None:
    account = AccountState(
        "account",
        "broker",
        AccountConfig(money=150, fixed_assets={"FIXED": 2}),
        {"FIXED": quote("100")},
    )

    assert account.base_money == Decimal("150")
    assert account.free_cash == Decimal("-50.00000")
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize("mode", ["max", "min"])
def test_existing_debt_consumes_borrowing_threshold(mode) -> None:
    market = {"CORE": quote("10", "ETF")}
    account = AccountState(
        "account",
        "broker",
        AccountConfig(
            money=100,
            fixed_assets={"CORE": 12},
            leverage_amount=50,
            leverage_mode=mode,
        ),
        market,
    )
    apply_portfolio_leverage([account])
    assert account.free_cash + account.leverage_limit == 30
    distribute_shares({"CORE": 100}, [account], market)
    assert account.holdings["CORE"] == 15
    assert account.free_cash == -50


@pytest.mark.parametrize("mode", ["max", "min"])
@pytest.mark.parametrize("leverage", [{"leverage_amount": 50}, {"leverage_rate": 50}])
@pytest.mark.parametrize("fixed_shares", [15, 20])
def test_existing_debt_at_or_above_threshold_preserves_account(mode, leverage, fixed_shares) -> None:
    market = {"CORE": quote("10", "ETF"), "STOCK": quote("10")}
    account = AccountState(
        "account",
        "broker",
        AccountConfig(
            money=100,
            fixed_assets={"CORE": fixed_shares},
            leverage_mode=mode,
            **leverage,
        ),
        market,
    )
    initial_cash = account.free_cash

    apply_portfolio_leverage([account])
    distribute_shares({"CORE": 100, "STOCK": 100}, [account], market)

    assert account.leverage_limit == 50
    assert account.holdings == {"CORE": fixed_shares}
    assert account.free_cash == initial_cash
    assert account.base_money == 100


def test_percentage_borrowing_uses_net_equity_even_with_existing_debt() -> None:
    market = {"CORE": quote("10", "ETF")}
    accounts = [
        AccountState(
            "borrower", "broker", AccountConfig(money=100, fixed_assets={"CORE": 12}, leverage_rate=10), market
        ),
        AccountState("other", "broker", AccountConfig(money=100), market),
    ]
    apply_portfolio_leverage(accounts)
    assert accounts[0].leverage_limit == 20
    assert accounts[0].free_cash + accounts[0].leverage_limit == 0


def test_minimum_reassigns_only_new_shares_and_preserves_portfolio_cash() -> None:
    market = {"CORE": quote("30", "ETF")}
    config = Config(
        strategy={"core": {"CORE": 100}, "satellite": {"UNUSED": 0}},
        accounts={
            "broker": {
                "donor": {"money": 200, "fixed_assets": {"CORE": Decimal("1.25")}},
                "borrower": {"money": 0, "leverage_amount": 50, "leverage_mode": "min"},
            }
        },
    )
    accounts = [AccountState(name, "broker", account, market) for name, account in config.accounts["broker"].items()]
    apply_portfolio_leverage(accounts)
    targets = allocate_core(accounts, config.strategy.core, market)
    before_shares = sum(state.holdings.get("CORE", 0) for state in accounts)
    before_cash = sum(state.free_cash for state in accounts)

    enforce_minimum_leverage(accounts, config, market, targets)

    assert accounts[0].holdings["CORE"] >= Decimal("1.25")
    assert accounts[1].holdings["CORE"] == 2
    assert accounts[1].free_cash == -60
    assert sum(state.holdings.get("CORE", 0) for state in accounts) == before_shares
    assert sum(state.free_cash for state in accounts) == before_cash


@pytest.mark.parametrize("mode, expected_debt", [("max", 0), ("min", 30)])
def test_minimum_tops_up_whole_shares_but_max_does_not(mode, expected_debt) -> None:
    market = {"CORE": quote("30", "ETF")}
    config = Config(
        strategy={"core": {"CORE": 100}, "satellite": {"UNUSED": 0}},
        accounts={
            "broker": {
                "account": {
                    "fixed_assets": {"CORE": Decimal("1.25")},
                    "leverage_amount": 20,
                    "leverage_mode": mode,
                }
            }
        },
    )
    account = AccountState("account", "broker", config.accounts["broker"]["account"], market)
    apply_portfolio_leverage([account])
    targets = allocate_core([account], config.strategy.core, market)
    enforce_minimum_leverage([account], config, market, targets)
    assert -account.free_cash == expected_debt
    assert account.holdings["CORE"] == Decimal("1.25") + Decimal(expected_debt) / 30


def test_minimum_respects_blocks_substitutions_and_zero_weights() -> None:
    market = {ticker: quote("10", "ETF") for ticker in ("BLOCKED", "NEW", "OLD", "OTHER", "ZERO")}
    config = Config(
        strategy={"core": {"NEW": 50, "OTHER": 50, "ZERO": 0}, "satellite": {"BLOCKED": 10}},
        accounts={
            "broker": {
                "account": {
                    "fixed_assets": {"OLD": 10, "BLOCKED": Decimal("1.25")},
                    "leverage_amount": 5,
                    "leverage_mode": "min",
                    "blocked_assets": ["BLOCKED"],
                }
            }
        },
        instruments={"substitutions": {"OLD": "NEW"}},
    )
    account = AccountState("account", "broker", config.accounts["broker"]["account"], market)
    apply_portfolio_leverage([account])
    targets = {"BLOCKED": Decimal(50), "NEW": Decimal(100), "OTHER": Decimal(5), "ZERO": Decimal(0)}
    enforce_minimum_leverage([account], config, market, targets)
    assert account.holdings == {"OLD": Decimal(10), "BLOCKED": Decimal("1.25"), "OTHER": Decimal(1)}
    assert account.free_cash == -10


def test_minimum_fails_when_every_positive_weight_asset_is_blocked() -> None:
    config = Config(
        strategy={"core": {"CORE": 100}, "satellite": {"UNUSED": 0}},
        accounts={
            "broker": {
                "account": {
                    "money": 100,
                    "leverage_amount": 20,
                    "leverage_mode": "min",
                    "blocked_assets": ["CORE"],
                }
            }
        },
    )
    market = {"CORE": quote("10", "ETF")}
    account = AccountState("account", "broker", config.accounts["broker"]["account"], market)
    apply_portfolio_leverage([account])
    with pytest.raises(ConfigError, match="no eligible asset"):
        enforce_minimum_leverage([account], config, market, {"CORE": Decimal(120)})


def test_minimum_reassignment_skips_blocked_purchases_and_preserves_asset_order() -> None:
    market = {"BLOCKED": quote("1"), "EXPENSIVE": quote("30", "ETF"), "CHEAP": quote("10", "ETF")}
    config = Config(
        strategy={"core": {"EXPENSIVE": 50, "CHEAP": 50}, "satellite": {"BLOCKED": 50}},
        accounts={
            "broker": {
                "donor": {"money": 100},
                "borrower": {"money": 0, "leverage_amount": 5, "leverage_mode": "min", "blocked_assets": ["BLOCKED"]},
            }
        },
    )
    accounts = [AccountState(name, "broker", account, market) for name, account in config.accounts["broker"].items()]
    apply_portfolio_leverage(accounts)
    distribute_shares({"BLOCKED": 5, "EXPENSIVE": 1, "CHEAP": 1}, accounts, market)
    enforce_minimum_leverage(accounts, config, market, {})
    assert accounts[1].holdings == {"EXPENSIVE": Decimal(1)}
    assert accounts[1].free_cash == -30
    assert accounts[0].holdings["BLOCKED"] == 5
    assert accounts[0].holdings["CHEAP"] == 1


def test_minimum_top_up_breaks_score_ties_by_overshoot_then_declaration_order() -> None:
    market = {"EXPENSIVE": quote("20"), "FIRST": quote("10"), "SECOND": quote("10")}
    config = Config(
        strategy={"core": {"EXPENSIVE": 50, "FIRST": 25, "SECOND": 25}, "satellite": {"UNUSED": 0}},
        accounts={"broker": {"account": {"money": 0, "leverage_amount": 5, "leverage_mode": "min"}}},
    )
    account = AccountState("account", "broker", config.accounts["broker"]["account"], market)
    apply_portfolio_leverage([account])
    targets = {"EXPENSIVE": Decimal(10), "FIRST": Decimal(5), "SECOND": Decimal(5)}
    enforce_minimum_leverage([account], config, market, targets)
    assert account.holdings == {"FIRST": Decimal(1)}
    assert account.free_cash == -10
    enforce_minimum_leverage([account], config, market, targets)
    assert account.holdings == {"FIRST": Decimal(1)}


def test_minimum_closes_the_borrower_at_the_boundary_without_a_second_shared_asset() -> None:
    market = {"FIRST": quote("70", "ETF"), "LATER": quote("10", "ETF")}
    accounts = [
        AccountState("borrower", "broker", AccountConfig(money=100, leverage_amount=20, leverage_mode="min"), market),
        AccountState("other", "broker", AccountConfig(money=200), market),
    ]
    apply_portfolio_leverage(accounts)

    distribute_shares({"FIRST": 3, "LATER": 5}, accounts, market)

    assert accounts[0].holdings == {"FIRST": Decimal(2)}
    assert accounts[0].free_cash == -40
    assert accounts[1].holdings == {"FIRST": Decimal(1), "LATER": Decimal(5)}
    assert accounts[1].free_cash == 80


def test_minimum_respects_blocks_and_does_not_reopen_a_closed_existing_holder() -> None:
    market = {ticker: quote("70", "ETF") for ticker in ("BLOCKED", "BOUNDARY", "HELD")}
    accounts = [
        AccountState(
            "borrower",
            "broker",
            AccountConfig(
                money=170,
                fixed_assets={"HELD": 1},
                leverage_amount=20,
                leverage_mode="min",
                blocked_assets=["BLOCKED"],
            ),
            market,
        ),
        AccountState("other", "broker", AccountConfig(money=210), market),
    ]
    apply_portfolio_leverage(accounts)
    distribute_shares({"BLOCKED": 1, "BOUNDARY": 3, "HELD": 1}, accounts, market)
    assert accounts[0].holdings == {"HELD": Decimal(1), "BOUNDARY": Decimal(2)}
    assert accounts[0].free_cash == -40
    assert accounts[1].holdings == {"BLOCKED": Decimal(1), "BOUNDARY": Decimal(1), "HELD": Decimal(1)}


def test_satellite_minimum_overshoot_does_not_reduce_other_accounts_core_buying_power() -> None:
    market = {"SAT": quote("70"), "CORE": quote("10", "ETF")}
    accounts = [
        AccountState("borrower", "broker", AccountConfig(money=100, leverage_amount=20, leverage_mode="min"), market),
        AccountState("other", "broker", AccountConfig(money=200), market),
    ]
    apply_portfolio_leverage(accounts)
    distribute_shares({"SAT": 2}, accounts, market)
    allocate_core(accounts, {"CORE": 100}, market)
    assert accounts[0].holdings == {"SAT": Decimal(2)}
    assert accounts[0].free_cash == -40
    assert accounts[1].holdings == {"CORE": Decimal(20)}
    assert accounts[1].free_cash == 0


def test_combined_rounding_remainders_stay_cash_even_when_another_share_is_affordable() -> None:
    market = {"FIRST": quote("180", "ETF"), "LAST": quote("70", "ETF")}
    account = AccountState("account", "broker", AccountConfig(money=1000), market)
    allocate_core([account], {"FIRST": 50, "LAST": 50}, market)
    assert account.holdings == {"FIRST": Decimal(2), "LAST": Decimal(7)}
    assert account.free_cash == Decimal(150)
