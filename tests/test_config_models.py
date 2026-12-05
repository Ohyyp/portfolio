# Copyright Ohyyp 2026
# SPDX-License-Identifier: GPL-3.0-or-later

from decimal import Decimal

import pytest
from helpers import make_config
from pydantic import ValidationError

from configuration import AccountConfig, Config, get_all_tickers, load_config


def test_config_normalizes_tickers_and_collects_required_symbols() -> None:
    config = make_config(
        brokers={
            "test_broker": {
                "test_account": AccountConfig(
                    money=Decimal("1000"),
                    fixed_assets={" held ": Decimal("2"), "zero_held": Decimal("0")},
                    blocked_assets=[" target ", "vug"],
                )
            }
        },
        core={" core ": 100, "zero_core": 0},
        satellite={" target ": 75, "zero_target": 0},
        substitutions={" old_core ": " core "},
    )

    assert config.strategy.core == {"CORE": 100, "ZERO_CORE": 0}
    assert config.strategy.satellite == {"TARGET": 75, "ZERO_TARGET": 0}
    assert list(config.strategy.core) == ["CORE", "ZERO_CORE"]
    assert list(config.strategy.satellite) == ["TARGET", "ZERO_TARGET"]
    assert config.instruments.substitutions == {"OLD_CORE": "CORE"}
    assert config.accounts["test_broker"]["test_account"].blocked_assets == ["TARGET", "VUG"]
    assert get_all_tickers(config) == {"TARGET", "ZERO_TARGET", "HELD", "CORE"}


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"strategy": {"satellite": {"A": 60, "B": 41}}}, "cannot exceed 100%"),
        ({"strategy": {"core": {"A": 60, "B": 39}}}, "must equal 100%"),
        ({"strategy": {"core": {"A": 100}}}, "must be distinct"),
        ({"strategy": {"core": {"CORE": 100.0}}}, "valid integer"),
        ({"strategy": {"satellite": {"A": 50.0}}}, "valid integer"),
        ({"strategy": {"core": {}}}, "core cannot be empty"),
        ({"strategy": {"satellite": {}}}, "satellite cannot be empty"),
        ({"instruments": {"substitutions": {"OLD": "MISSING"}}}, "must be configured allocation tickers"),
        ({"instruments": {"substitutions": {"CORE": "CORE"}}}, "cannot also be allocation targets"),
        ({"instruments": {"substitutions": {" old ": "CORE", "OLD": "CORE"}}}, "duplicate ticker"),
        ({"strategy": {"unknown": {}}}, "Extra inputs are not permitted"),
        ({"instruments": {"unknown": {}}}, "Extra inputs are not permitted"),
        ({"allocation": {"A": 50}}, "Extra inputs are not permitted"),
        ({"asset_types": {}}, "Extra inputs are not permitted"),
        (
            {"accounts": {"test_broker": {"test_account": {"free_money_to": "CORE", "money": 100}}}},
            "Extra inputs are not permitted",
        ),
        ({"accounts": {"bad broker": {}}}, "must be snake_case"),
        ({"accounts": {}}, "accounts cannot be empty"),
        ({"accounts": {"broker": {}}}, "broker has no accounts"),
        ({"accounts": {"broker": {"bad account": {}}}}, "account name must be snake_case"),
    ],
)
def test_config_rejects_invalid_input(overrides, message: str) -> None:
    data = {
        "strategy": {"core": {"CORE": 100}, "satellite": {"A": 50}},
        "instruments": {},
        "accounts": {"test_broker": {"test_account": {"money": 100}}},
    }
    for section, values in overrides.items():
        if section in {"strategy", "instruments"}:
            data[section].update(values)
        else:
            data[section] = values
    with pytest.raises(ValidationError, match=message):
        Config.model_validate(data)


def test_load_config_uses_three_namespaces_and_preserves_declaration_order(tmp_path) -> None:
    path = tmp_path / "config.toml"
    path.write_text(
        """
[strategy.core]
b = 60
a = 40
[strategy.satellite]
stock = 0
[instruments.substitutions]
old = "a"
[instruments.futures.micro]
quote = "micro=f"
multiplier = 2
target = "a"
[accounts.second_broker.preferred]
money = 1000
leverage_amount = 10
blocked_assets = ["b"]
[accounts.second_broker.preferred.fixed_assets]
old = 1.5
[accounts.second_broker.preferred.futures]
micro = 1
[accounts.second_broker.later]
money = 100
[accounts.first_broker.account]
money = 50
""",
        encoding="utf-8",
    )

    config = load_config(path)

    assert set(config.model_dump()) == {"strategy", "accounts", "instruments"}
    assert list(config.strategy.core) == ["B", "A"]
    assert config.strategy.satellite == {"STOCK": 0}
    assert list(config.accounts) == ["second_broker", "first_broker"]
    assert list(config.accounts["second_broker"]) == ["preferred", "later"]
    account = config.accounts["second_broker"]["preferred"]
    assert account.fixed_assets == {"OLD": Decimal("1.5")}
    assert account.blocked_assets == ["B"]
    assert account.futures == {"MICRO": 1}
    assert config.instruments.substitutions == {"OLD": "A"}
    assert config.instruments.futures["MICRO"].quote == "MICRO=F"
    assert get_all_tickers(config) == {"A", "B", "STOCK", "OLD", "MICRO=F"}


def test_instruments_section_can_be_omitted() -> None:
    config = make_config()
    assert config.instruments.substitutions == {}
    assert config.instruments.futures == {}


@pytest.mark.parametrize("legacy_field", ["core", "satellite", "broker", "substitutions", "futures"])
def test_config_rejects_legacy_fields_even_when_namespaced_fields_are_present(legacy_field) -> None:
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        Config.model_validate(
            {
                "strategy": {"core": {"CORE": 100}, "satellite": {"STOCK": 0}},
                "accounts": {"broker": {"account": {"money": 100}}},
                legacy_field: {},
            }
        )


@pytest.mark.parametrize("leverage_rate", [0.01, 1.0, 100])
def test_config_requires_integer_leverage_percent_below_100(leverage_rate) -> None:
    with pytest.raises(ValidationError):
        AccountConfig(money=100, leverage_rate=leverage_rate)


@pytest.mark.parametrize(
    "data",
    [
        {"money": Decimal("Infinity")},
        {"fixed_assets": {"ASSET": Decimal("Infinity")}},
        {"leverage_amount": Decimal("Infinity")},
    ],
)
def test_account_money_and_shares_must_be_finite(data) -> None:
    with pytest.raises(ValidationError):
        AccountConfig.model_validate(data)


@pytest.mark.parametrize("first_lev", [{"leverage_rate": 1}, {"leverage_amount": 500}])
def test_config_allows_leverage_in_only_one_account(first_lev) -> None:
    with pytest.raises(ValidationError, match="at most one account"):
        make_config({"first": {"money": 100, **first_lev}, "second": {"money": 100, "leverage_rate": 2}})


def test_account_requires_one_leverage_unit_and_unique_blocked_assets() -> None:
    with pytest.raises(ValidationError, match="mutually exclusive"):
        AccountConfig(money=100, leverage_rate=1, leverage_amount=500)
    with pytest.raises(ValidationError, match="duplicate tickers"):
        AccountConfig(money=100, blocked_assets=["vug", " VUG "])


@pytest.mark.parametrize("data", [{"leverage_mode": "minimum"}, {"leverage_mode": "min"}])
def test_config_rejects_invalid_or_unfunded_leverage_mode(data) -> None:
    with pytest.raises(ValidationError):
        AccountConfig.model_validate(data)


def test_leverage_modes_support_both_units_and_default_to_max() -> None:
    assert AccountConfig(leverage_amount=10).leverage_mode == "max"
    assert AccountConfig(leverage_amount=10, leverage_mode="min").leverage_amount == 10
    assert AccountConfig(leverage_rate=10, leverage_mode="min").leverage_rate == 10
    assert AccountConfig(leverage_amount=0, leverage_mode="min").leverage_amount == 0


def test_allow_purchases_defaults_true_and_rejects_non_bool_and_conflicts(tmp_path) -> None:
    assert AccountConfig().allow_purchases is True
    assert AccountConfig(allow_purchases=False).allow_purchases is False
    for bad in ("false", 0):
        with pytest.raises(ValidationError):
            AccountConfig.model_validate({"allow_purchases": bad})
    for conflict, match in (
        ({"allow_purchases": False, "leverage_rate": 10}, "cannot be combined with leverage"),
        ({"allow_purchases": False, "leverage_amount": 100}, "cannot be combined with leverage"),
        ({"allow_purchases": False, "blocked_assets": ["CORE"]}, "cannot be combined with blocked_assets"),
    ):
        with pytest.raises(ValidationError, match=match):
            AccountConfig.model_validate(conflict)
    (tmp_path / "holdings.toml").write_text("[accounts.broker.locked.fixed_assets]\nCASH = 100\n", encoding="utf-8")
    cfg = tmp_path / "config.toml"
    cfg.write_text(
        'holdings = "holdings.toml"\n[strategy.core]\nCORE = 100\n[strategy.satellite]\nSTOCK = 0\n'
        "[accounts.broker.locked]\nallow_purchases = false\n",
        encoding="utf-8",
    )
    assert load_config(cfg).accounts["broker"]["locked"].allow_purchases is False


def test_strategy_equity_lot_size_defaults_to_100_and_validates_strict_positive_int() -> None:
    assert make_config().strategy.equity_lot_size == 100
    assert make_config(equity_lot_size=1).strategy.equity_lot_size == 1
    for bad in (0, -100, 100.0, "100"):
        with pytest.raises(ValidationError):
            Config.model_validate(
                {
                    "strategy": {"equity_lot_size": bad, "core": {"CORE": 100}, "satellite": {"STOCK": 0}},
                    "accounts": {"broker": {"account": {"money": 100}}},
                }
            )
