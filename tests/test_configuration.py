# Copyright Ohyyp 2026
# SPDX-License-Identifier: GPL-3.0-or-later

from decimal import Decimal

import pytest
from pydantic import ValidationError

from configuration import AccountConfig, Config, get_all_tickers, load_config


def test_config_normalizes_tickers_and_collects_required_symbols() -> None:
    config = Config(
        strategy={"core": {" core ": 100, "zero_core": 0}, "satellite": {" target ": 75, "zero_target": 0}},
        accounts={
            "test_broker": {
                "test_account": AccountConfig(
                    money=Decimal("1000"),
                    fixed_assets={" held ": Decimal("2"), "zero_held": Decimal("0")},
                    blocked_assets=[" target ", "vug"],
                )
            }
        },
        instruments={"substitutions": {" old_core ": " core "}},
    )

    assert config.strategy.core == {
        "CORE": 100,
        "ZERO_CORE": 0,
    }
    assert config.strategy.satellite == {
        "TARGET": 75,
        "ZERO_TARGET": 0,
    }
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
            {
                "accounts": {
                    "test_broker": {
                        "test_account": {
                            "free_money_to": "CORE",
                            "money": 100,
                        }
                    }
                }
            },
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
        "accounts": {
            "test_broker": {
                "test_account": {
                    "money": 100,
                }
            }
        },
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
    config = Config(
        strategy={"core": {"CORE": 100}, "satellite": {"STOCK": 0}},
        accounts={"broker": {"account": {"money": 100}}},
    )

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


def test_config_allows_leverage_in_only_one_account() -> None:
    with pytest.raises(ValidationError, match="at most one account"):
        Config(
            strategy={"core": {"CORE": 100}, "satellite": {"TARGET": 50}},
            accounts={
                "test_broker": {
                    "first": {"money": 100, "leverage_rate": 1},
                    "second": {"money": 100, "leverage_rate": 2},
                }
            },
        )


def test_account_requires_one_leverage_unit_and_unique_blocked_assets() -> None:
    with pytest.raises(ValidationError, match="mutually exclusive"):
        AccountConfig(money=100, leverage_rate=1, leverage_amount=500)

    with pytest.raises(ValidationError, match="duplicate tickers"):
        AccountConfig(money=100, blocked_assets=["vug", " VUG "])


def test_config_counts_fixed_amount_as_the_one_leveraged_account() -> None:
    with pytest.raises(ValidationError, match="at most one account"):
        Config(
            strategy={"core": {"CORE": 100}, "satellite": {"TARGET": 50}},
            accounts={
                "test_broker": {
                    "first": {"money": 100, "leverage_amount": 500},
                    "second": {"money": 100, "leverage_rate": 2},
                }
            },
        )


@pytest.mark.parametrize("data", [{"leverage_mode": "minimum"}, {"leverage_mode": "min"}])
def test_config_rejects_invalid_or_unfunded_leverage_mode(data) -> None:
    with pytest.raises(ValidationError):
        AccountConfig.model_validate(data)


def test_leverage_modes_support_both_units_and_default_to_max() -> None:
    assert AccountConfig(leverage_amount=10).leverage_mode == "max"
    assert AccountConfig(leverage_amount=10, leverage_mode="min").leverage_amount == 10
    assert AccountConfig(leverage_rate=10, leverage_mode="min").leverage_rate == 10
    assert AccountConfig(leverage_amount=0, leverage_mode="min").leverage_amount == 0


@pytest.mark.parametrize("cash", ["0", "1234.567891", "-25.123456"])
def test_fixed_cash_is_a_normalized_finite_usd_amount_not_shares(cash) -> None:
    account = AccountConfig(fixed_assets={" cash ": Decimal(cash), "stock": Decimal("0.25")})
    assert account.fixed_assets == {"CASH": Decimal(cash), "STOCK": Decimal("0.25")}


@pytest.mark.parametrize("cash", ["NaN", "Infinity", "-Infinity"])
def test_fixed_cash_rejects_non_finite_amounts(cash) -> None:
    with pytest.raises(ValidationError):
        AccountConfig(fixed_assets={"CASH": Decimal(cash)})


def test_cash_does_not_allow_negative_security_shares_or_duplicate_cash_entries() -> None:
    with pytest.raises(ValidationError, match="shares must be non-negative"):
        AccountConfig(fixed_assets={"CASH": -10, "STOCK": -1})
    with pytest.raises(ValidationError, match="duplicate ticker"):
        AccountConfig(fixed_assets={"CASH": 10, " cash ": 20})


def test_explicit_equity_and_fixed_cash_cannot_both_be_supplied() -> None:
    with pytest.raises(ValidationError, match=r"money and fixed_assets\.CASH are mutually exclusive"):
        AccountConfig(money=0, fixed_assets={"CASH": 0})


@pytest.mark.parametrize("cash", [100, -10, 0])
def test_fixed_cash_is_never_requested_as_a_market_quote(cash) -> None:
    config = Config(
        strategy={"core": {"CORE": 100}, "satellite": {"STOCK": 0}},
        accounts={"broker": {"account": {"fixed_assets": {"CASH": cash, "HELD": 1}}}},
    )
    assert get_all_tickers(config) == {"CORE", "STOCK", "HELD"}


@pytest.mark.parametrize(
    "section, data",
    [
        ("strategy", {"core": {"CASH": 100}, "satellite": {"STOCK": 0}}),
        ("strategy", {"core": {"CORE": 100}, "satellite": {" cash ": 0}}),
        ("instruments", {"substitutions": {"CASH": "CORE"}}),
        ("instruments", {"substitutions": {"OLD": "CASH"}}),
        ("instruments", {"futures": {"CASH": {"quote": "MICRO=F", "multiplier": 2, "target": "CORE"}}}),
        ("instruments", {"futures": {"MICRO": {"quote": "CASH", "multiplier": 2, "target": "CORE"}}}),
        ("instruments", {"futures": {"MICRO": {"quote": "MICRO=F", "multiplier": 2, "target": "CASH"}}}),
    ],
)
def test_cash_is_reserved_for_fixed_asset_amounts(section, data) -> None:
    config = {
        "strategy": {"core": {"CORE": 100}, "satellite": {"STOCK": 0}},
        "accounts": {"broker": {"account": {"fixed_assets": {"CASH": 100}}}},
    }
    config[section] = data
    with pytest.raises(ValidationError, match="CASH is reserved"):
        Config.model_validate(config)


@pytest.mark.parametrize("data", [{"blocked_assets": ["CASH"]}, {"futures": {"CASH": 1}}])
def test_cash_cannot_be_blocked_or_held_as_a_future(data) -> None:
    with pytest.raises(ValidationError, match="CASH is reserved"):
        AccountConfig.model_validate(data)


def test_cash_decimal_strings_round_trip_through_toml_without_losing_precision(tmp_path) -> None:
    path = tmp_path / "config.toml"
    path.write_text(
        """
[strategy.core]
CORE = 100
[strategy.satellite]
STOCK = 0
[accounts.broker.account.fixed_assets]
CASH = "100.123456789012345678901"
""",
        encoding="utf-8",
    )

    config = load_config(path)

    assert config.accounts["broker"]["account"].money is None
    assert config.accounts["broker"]["account"].fixed_assets["CASH"] == Decimal("100.123456789012345678901")


def test_toml_decimal_literals_keep_input_precision_without_binary_float_conversion(tmp_path) -> None:
    path = tmp_path / "config.toml"
    path.write_text(
        """
[strategy.core]
CORE = 100
[strategy.satellite]
STOCK = 0
[accounts.broker.account.fixed_assets]
STOCK = 1.123456789012345678901
CASH = 100.123456789012345678901
""",
        encoding="utf-8",
    )

    account = load_config(path).accounts["broker"]["account"]

    assert account.fixed_assets["STOCK"] == Decimal("1.123456789012345678901")
    assert account.fixed_assets["CASH"] == Decimal("100.123456789012345678901")
