# Copyright Ohyyp 2026
# SPDX-License-Identifier: GPL-3.0-or-later

from decimal import Decimal

import pytest
from helpers import make_config
from pydantic import ValidationError

from configuration import AccountConfig, Config, ConfigError, get_all_tickers, load_config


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
    config = make_config({"account": {"fixed_assets": {"CASH": cash, "HELD": 1}}})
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
        "[strategy.core]\nCORE = 100\n[strategy.satellite]\nSTOCK = 0\n"
        '[accounts.broker.account.fixed_assets]\nCASH = "100.123456789012345678901"\n',
        encoding="utf-8",
    )
    account = load_config(path).accounts["broker"]["account"]
    assert account.money is None and account.fixed_assets["CASH"] == Decimal("100.123456789012345678901")


def test_toml_decimal_literals_keep_input_precision_without_binary_float_conversion(tmp_path) -> None:
    path = tmp_path / "config.toml"
    path.write_text(
        "[strategy.core]\nCORE = 100\n[strategy.satellite]\nSTOCK = 0\n"
        "[accounts.broker.account.fixed_assets]\nSTOCK = 1.123456789012345678901\nCASH = 100.123456789012345678901\n",
        encoding="utf-8",
    )
    account = load_config(path).accounts["broker"]["account"]
    assert account.fixed_assets["STOCK"] == Decimal("1.123456789012345678901")
    assert account.fixed_assets["CASH"] == Decimal("100.123456789012345678901")


@pytest.mark.parametrize("amount", ["0", "250.75", "-40.25"])
def test_derivatives_equity_accepts_signed_finite_usd(amount) -> None:
    assert AccountConfig(derivatives_equity=Decimal(amount)).derivatives_equity == Decimal(amount)


@pytest.mark.parametrize("amount", ["NaN", "Infinity", "-Infinity"])
def test_derivatives_equity_rejects_non_finite_amounts(amount) -> None:
    with pytest.raises(ValidationError):
        AccountConfig(derivatives_equity=Decimal(amount))


def test_explicit_equity_and_derivatives_equity_are_mutually_exclusive() -> None:
    with pytest.raises(ValidationError, match="money and derivatives_equity are mutually exclusive"):
        AccountConfig(money=100, derivatives_equity=0)


def test_class_share_dot_tickers_normalize_without_changing_dated_future_quotes() -> None:
    config = make_config(
        {"account": {"fixed_assets": {"bf.b": 2}, "futures": {"MINI": 1}}},
        satellite={" brk.b ": 10},
        futures={"MINI": {"quote": "MESZ26.CME", "multiplier": 5, "target": "CORE"}},
    )
    assert list(config.strategy.satellite) == ["BRK-B"]
    assert config.accounts["broker"]["account"].fixed_assets == {"BF-B": Decimal("2")}
    assert config.instruments.futures["MINI"].quote == "MESZ26.CME"


def test_crypto_normalization_and_quote_collision_validation() -> None:
    config = make_config(
        {
            "first": {"crypto": {" btc ": Decimal("0.25")}},
            "second": {"crypto": {"eth-usd": Decimal("1.5"), "SOL": Decimal("0")}},
        },
        satellite={"BTC": 0},
    )
    assert config.accounts["broker"]["first"].crypto == {"BTC": Decimal("0.25")}
    assert config.accounts["broker"]["second"].crypto == {"ETH": Decimal("1.5"), "SOL": Decimal("0")}
    assert get_all_tickers(config) == {"CORE", "BTC", "BTC-USD", "ETH-USD"}

    with pytest.raises(ValidationError, match="duplicate crypto symbol"):
        AccountConfig(crypto={"BTC": 1, "btc-usd": 2})
    for bad in ("CASH", "USD", "BTC.USD", ""):
        with pytest.raises(ValidationError):
            AccountConfig(crypto={bad: 1})
    with pytest.raises(ValidationError, match="crypto quote symbols cannot collide"):
        make_config({"account": {"crypto": {"BTC": 1}}}, satellite={"BTC-USD": 0})


def test_load_split_config_merges_policy_and_holdings(tmp_path) -> None:
    (tmp_path / "holdings.toml").write_text(
        "[accounts.second_broker.preferred]\nderivatives_equity = 250.5\n"
        "[accounts.second_broker.preferred.fixed_assets]\nCASH = -100\nCORE = 5\n"
        "[accounts.first_broker.account.fixed_assets]\nSTOCK = 2\n",
        encoding="utf-8",
    )
    config_path = tmp_path / "config.toml"
    config_path.write_text(
        'holdings = "holdings.toml"\n[strategy.core]\nCORE = 100\n[strategy.satellite]\nSTOCK = 10\n'
        '[accounts.second_broker.preferred]\nleverage_amount = 500\nleverage_mode = "min"\nblocked_assets = ["CORE"]\n',
        encoding="utf-8",
    )
    config = load_config(config_path)
    assert set(config.model_dump()) == {"strategy", "accounts", "instruments"}
    assert list(config.accounts) == ["second_broker", "first_broker"]
    preferred = config.accounts["second_broker"]["preferred"]
    assert preferred.derivatives_equity == Decimal("250.5")
    assert preferred.fixed_assets == {"CASH": Decimal("-100"), "CORE": Decimal("5")}
    assert preferred.leverage_amount == Decimal("500")
    assert preferred.leverage_mode == "min"
    assert preferred.blocked_assets == ["CORE"]
    assert config.accounts["first_broker"]["account"].fixed_assets == {"STOCK": Decimal("2")}


def test_load_split_config_works_without_policy_accounts_section(tmp_path) -> None:
    (tmp_path / "holdings.toml").write_text("[accounts.broker.account.fixed_assets]\nCASH = 1000\n", encoding="utf-8")
    cfg = tmp_path / "config.toml"
    cfg.write_text(
        'holdings = "holdings.toml"\n[strategy.core]\nCORE = 100\n[strategy.satellite]\nSTOCK = 0\n', encoding="utf-8"
    )
    assert load_config(cfg).accounts["broker"]["account"].fixed_assets == {"CASH": Decimal("1000")}


@pytest.mark.parametrize(
    ("config_text", "holdings_text", "message"),
    [
        (
            'holdings = ""\n[strategy.core]\nCORE = 100\n[strategy.satellite]\nSTOCK = 0\n',
            "[accounts.broker.account.fixed_assets]\nCASH = 1\n",
            "must be a non-empty string",
        ),
        (
            'holdings = "missing.toml"\n[strategy.core]\nCORE = 100\n[strategy.satellite]\nSTOCK = 0\n',
            None,
            "Unable to read holdings",
        ),
        (
            'holdings = "holdings.toml"\n[strategy.core]\nCORE = 100\n[strategy.satellite]\nSTOCK = 0\n'
            "[accounts.broker.account.fixed_assets]\nCASH = 1\n",
            "[accounts.broker.account.fixed_assets]\nCASH = 1\n",
            "Extra inputs are not permitted",
        ),
        (
            'holdings = "holdings.toml"\n[strategy.core]\nCORE = 100\n[strategy.satellite]\nSTOCK = 0\n',
            "[accounts.broker.account]\nleverage_amount = 100\n",
            "Extra inputs are not permitted",
        ),
        (
            'holdings = "holdings.toml"\n[strategy.core]\nCORE = 100\n[strategy.satellite]\nSTOCK = 0\n',
            "[strategy.core]\nCORE = 100\n[accounts.broker.account.fixed_assets]\nCASH = 1\n",
            "Extra inputs are not permitted",
        ),
        (
            'holdings = "holdings.toml"\n[strategy.core]\nCORE = 100\n[strategy.satellite]\nSTOCK = 0\n'
            "[accounts.broker.missing]\nleverage_amount = 100\n",
            "[accounts.broker.account.fixed_assets]\nCASH = 1\n",
            "is not defined in holdings file",
        ),
    ],
)
def test_load_split_config_rejects_invalid_files_and_misplaced_fields(
    tmp_path, config_text, holdings_text, message
) -> None:
    if holdings_text is not None:
        (tmp_path / "holdings.toml").write_text(holdings_text, encoding="utf-8")
    cfg = tmp_path / "config.toml"
    cfg.write_text(config_text, encoding="utf-8")
    with pytest.raises(ConfigError, match=message):
        load_config(cfg)
