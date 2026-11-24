# Copyright Ohyyp 2026
# SPDX-License-Identifier: GPL-3.0-or-later

from decimal import Decimal

import pytest

from allocation import AccountState, apply_portfolio_leverage, distribute_shares
from configuration import AccountConfig
from market_data import MarketQuote
from reporting import format_money, format_price_highs, format_shares, print_report


def quote(price: str, quote_type: str | None = "EQUITY") -> MarketQuote:
    return MarketQuote(price=Decimal(price), quote_type=quote_type)


def test_money_format_does_not_expose_negative_zero() -> None:
    assert format_money(Decimal("-0.001")) == "$0.00"


@pytest.mark.parametrize("kind", ["ETF", "EQUITY"])
@pytest.mark.parametrize("shareable", [False, True])
def test_peak_prices_and_current_drawdowns_appear_in_both_report_modes(capsys, kind, shareable) -> None:
    market = {
        "ASSET": MarketQuote(price=Decimal(80), quote_type=kind, all_time_high=Decimal(200), ytd_high=Decimal(100))
    }
    state = AccountState("private_account", "private_broker", AccountConfig(fixed_assets={"ASSET": 1}), market)

    print_report([state], market, shareable=shareable)

    report = capsys.readouterr().out
    headers = [line for line in report.splitlines() if line.startswith("| Ticker |")]
    rows = [line for line in report.splitlines() if line.startswith("| ASSET |")]
    assert all("| ATH | ATH Drawdown | YTD High Drawdown |" in header for header in headers)
    assert len(rows) == (1 if shareable else 2)
    for row, header in zip(rows, headers, strict=True):
        assert row.endswith("| $200.00 | -60.00% | -20.00% |")
        assert row.count("|") == header.count("|")
    assert state.holdings == {"ASSET": Decimal(1)}
    assert state.base_money == 80
    if shareable:
        assert "Private Account" not in report
        assert "| Shares |" not in report


@pytest.mark.parametrize(
    "ath, ytd, expected",
    [
        (None, None, " — | — | — |"),
        ("100", None, " $100.00 | -20.00% | — |"),
        ("80", "80", " $80.00 | 0.00% | 0.00% |"),
        ("100", "90", " $100.00 | -20.00% | -11.11% |"),
    ],
)
def test_peak_formatting_handles_missing_history_and_current_peaks(ath, ytd, expected) -> None:
    result = format_price_highs(
        MarketQuote(
            Decimal(80), "EQUITY", all_time_high=Decimal(ath) if ath else None, ytd_high=Decimal(ytd) if ytd else None
        )
    )
    assert result == expected


@pytest.mark.parametrize(
    "value, expected",
    [
        ("0", "0"),
        ("2", "2"),
        ("1.234567", "1.235"),
        ("1.2345", "1.235"),
        ("1.2344", "1.234"),
        ("1.9999", "2.000"),
        ("0.0004", "0.000"),
    ],
)
def test_share_formatting_rounds_only_the_display_to_three_decimals(value, expected) -> None:
    assert format_shares(Decimal(value)) == expected


def test_share_display_precision_does_not_change_values_or_aggregate_holdings(capsys) -> None:
    market = {"FUND": quote("10000", "ETF")}
    states = [
        AccountState(name, "broker", AccountConfig(fixed_assets={"FUND": "0.0004"}), market)
        for name in ("first", "second")
    ]

    print_report(states, market)

    portfolio, accounts = capsys.readouterr().out.split("## Broker · First\n", maxsplit=1)
    assert "| FUND | FUND | $10,000.00 | 0.001 | $8.00 |" in portfolio
    assert "| FUND | FUND | $10,000.00 | 0.000 | $4.00 |" in accounts
    assert all(state.holdings["FUND"] == Decimal("0.0004") for state in states)
    assert all(state.base_money == 4 for state in states)


def test_report_treats_non_etf_quote_types_as_equities(capsys) -> None:
    market = {
        "FUND": MarketQuote(
            price=Decimal("100"),
            quote_type="ETF",
            name="Fund Name",
            expense_ratio=Decimal("0.0015"),
            category="Large Growth",
        ),
        "UNKNOWN": MarketQuote(
            price=Decimal("200"),
            quote_type=None,
            name="Mystery | Corp",
            market_cap=Decimal("1234567890000"),
            year_change=Decimal("0.1234"),
        ),
    }
    account = AccountState(
        "roth_401k",
        "charles_schwab",
        AccountConfig(
            money=Decimal("300"),
            fixed_assets={"FUND": Decimal("1"), "UNKNOWN": Decimal("1")},
        ),
        market,
    )

    print_report([account], market)

    report = capsys.readouterr().out
    account_report = report.split("## Charles Schwab · Roth 401(k)\n", maxsplit=1)[1]
    etf_section, equity_section = account_report.split("### Equities")
    assert report.startswith("# Portfolio Allocation")
    assert "**Equity:** $300.00 · **Gross exposure:** 100.00% · **Cash:** $0.00" in report
    assert "Prices are the latest" not in report
    assert "This plan excludes" not in report
    assert "## Charles Schwab · Roth 401(k)" in report
    assert "### ETFs" in etf_section
    assert "FUND" in etf_section
    assert "Fund Name" in etf_section
    assert "0.15%" in etf_section
    assert "Large Growth" in etf_section
    assert "UNKNOWN" in equity_section
    assert "Mystery \\| Corp" in equity_section
    assert "$1.23T" in equity_section
    assert "12.34%" in equity_section


def test_report_includes_cash_in_final_values_and_percentages(capsys) -> None:
    market = {"FUND": quote("3", "ETF")}
    account = AccountState(
        "account",
        "broker",
        AccountConfig(
            money=Decimal("1.5"),
            fixed_assets={"FUND": Decimal("0.333333")},
        ),
        market,
    )

    print_report([account], market)

    report = capsys.readouterr().out
    assert report.count("**Equity:** $1.50") == 2
    assert "**Cash:** $0.50" in report
    assert "| FUND | FUND | $3.00 | 0.333 | $0.99 |" in report
    assert "**Section value:** $0.99" in report
    assert "66.67%" in report


def test_report_aggregates_positions_across_accounts_and_preserves_account_details(capsys) -> None:
    market = {
        "FUND": quote("10", "ETF"),
        "STOCK": quote("20"),
        "OLD": quote("25", "ETF"),
        "NEW": quote("50", "ETF"),
    }
    accounts = [
        AccountState(
            "first",
            "broker",
            AccountConfig(money=500, fixed_assets={"FUND": Decimal("1.12567"), "STOCK": 3, "OLD": 2}),
            market,
        ),
        AccountState(
            "second",
            "broker",
            AccountConfig(money=500, fixed_assets={"FUND": Decimal("2.5"), "STOCK": 4, "NEW": 1}),
            market,
        ),
    ]

    print_report(accounts, market, substitutions={"OLD": "NEW"})

    report = capsys.readouterr().out
    portfolio, account_reports = report.split("## Broker · First\n", maxsplit=1)
    first, second = account_reports.split("## Broker · Second\n", maxsplit=1)
    assert "## Portfolio\n" in portfolio
    assert "**Equity:** $1,000.00 · **Gross exposure:** 27.63% · **Cash:** $723.74" in portfolio
    assert "| FUND | FUND | $10.00 | 3.626 | $36.25 | — | — | — | 3.63% |" in portfolio
    assert "| STOCK | STOCK | $20.00 | 7 | $140.00 | — | — | 14.00% |" in portfolio
    assert "| OLD | OLD | $25.00 | 2 | $50.00 | — | — | NEW | 5.00% |" in portfolio
    assert "| NEW | NEW | $50.00 | 1 | $50.00 | — | — | — | 5.00% |" in portfolio
    assert portfolio.count("| FUND |") == 1
    assert "| Account |" not in portfolio
    assert "**Account:**" not in portfolio
    assert "| FUND | FUND | $10.00 | 1.126 | $11.25 | — | — | — | 2.25% | 1.13% |" in first
    assert "| FUND | FUND | $10.00 | 2.500 | $25.00 | — | — | — | 5.00% | 2.50% |" in second


def test_portfolio_summary_accounts_for_borrowing_without_double_counting(capsys) -> None:
    market = {"FUND": quote("5", "ETF")}
    account = AccountState(
        "leveraged", "broker", AccountConfig(money=100, fixed_assets={"FUND": 20}, leverage_rate=10), market
    )
    apply_portfolio_leverage([account])
    distribute_shares({"FUND": 1}, [account], market)

    print_report([account], market)

    portfolio = capsys.readouterr().out.split("## Broker · Leveraged\n", maxsplit=1)[0]
    assert "**Equity:** $100.00 · **Gross exposure:** 105.00% · **Cash:** -$5.00" in portfolio
    assert "| FUND | FUND | $5.00 | 21 | $105.00 | — | — | — | 105.00% |" in portfolio


def test_report_explains_portfolio_based_leverage(capsys) -> None:
    market = {"FUND": quote("5", "ETF")}
    accounts = [
        AccountState(
            "leveraged",
            "broker",
            AccountConfig(money=100, fixed_assets={"FUND": 20}, leverage_rate=1),
            market,
        ),
        AccountState("other", "broker", AccountConfig(money=900), market),
    ]
    apply_portfolio_leverage(accounts)
    distribute_shares({"FUND": 1}, accounts, market)

    print_report(accounts, market)

    report = capsys.readouterr().out
    assert "**Leverage maximum:** 1% ($10.00)" in report
    assert "**Borrowed:** $5.00" in report
    assert "**Cash:** -$5.00" in report
    assert "**Equity:** $1,000.00 · **Gross exposure:** 10.50% · **Cash:** $895.00" in report


def test_reports_show_fixed_leverage_without_exposing_its_amount_when_shareable(capsys) -> None:
    market = {"FUND": quote("5", "ETF")}
    account = AccountState(
        "private_account",
        "private_broker",
        AccountConfig(
            money=1000,
            fixed_assets={"FUND": 200},
            leverage_amount=100,
            blocked_assets=["fund"],
        ),
        market,
    )
    apply_portfolio_leverage([account])

    print_report([account], market)
    full_report = capsys.readouterr().out
    print_report([account], market, shareable=True)
    shareable_report = capsys.readouterr().out

    assert "**Leverage maximum:** $100.00" in full_report
    assert "**Blocked purchases:** FUND" in full_report
    assert "**Leverage:** 10.00% maximum / 0.00% used" in shareable_report
    assert "$100.00" not in shareable_report
    assert "Blocked purchases" not in shareable_report
    assert "FUND" in shareable_report


def test_shareable_report_keeps_public_metadata_and_omits_private_positions(capsys) -> None:
    market = {
        "FUND": MarketQuote(
            price=Decimal("100"),
            quote_type="ETF",
            name="Fund Name",
            expense_ratio=Decimal("0.0015"),
            category="Large Growth",
        ),
        "STOCK": MarketQuote(
            price=Decimal("200"),
            quote_type="EQUITY",
            name="Stock Name",
            market_cap=Decimal("1000000000"),
            year_change=Decimal("0.1"),
        ),
    }
    account = AccountState(
        "private_account",
        "private_broker",
        AccountConfig(money=1000, fixed_assets={"FUND": 2, "STOCK": 1}),
        market,
    )

    print_report([account], market, shareable=True)

    report = capsys.readouterr().out
    assert report.startswith("# Portfolio Allocation — Shareable")
    assert "**Gross exposure:** 40.00% · **Cash:** 60.00%" in report
    assert "| FUND | Fund Name | $100.00 | 0.15% | Large Growth | — | 20.00% |" in report
    assert "| STOCK | Stock Name | $200.00 | $1.00B | 10.00% | 20.00% |" in report
    assert "## ETFs" in report
    assert "## Equities" in report
    assert "Shares" not in report
    assert "Value" not in report
    assert "private_broker" not in report
    assert "private_account" not in report
    assert "Private Broker" not in report
    assert "Private Account" not in report
    assert "## Portfolio\n" not in report


def test_shareable_report_apportions_rounding_to_exactly_one_hundred(capsys) -> None:
    market = {ticker: quote("1") for ticker in ("A", "B", "C")}
    account = AccountState(
        "account",
        "broker",
        AccountConfig(fixed_assets={"A": 1, "B": 1, "C": 1}),
        market,
    )

    print_report([account], market, shareable=True)

    report = capsys.readouterr().out
    assert "| A | A | $1.00 | — | — | 33.34% |" in report
    assert "| B | B | $1.00 | — | — | 33.33% |" in report
    assert "| C | C | $1.00 | — | — | 33.33% |" in report
    assert "**Cash:** 0.00%" in report


@pytest.mark.parametrize("shareable", [False, True])
def test_fixed_cash_is_reported_as_cash_not_a_security_row(capsys, shareable) -> None:
    market = {"STOCK": quote("25")}
    account = AccountState(
        "account",
        "broker",
        AccountConfig(fixed_assets={"STOCK": 1, "CASH": 75}),
        market,
    )

    print_report([account], market, shareable=shareable)

    report = capsys.readouterr().out
    assert "| CASH |" not in report
    assert "| STOCK |" in report
    expected_cash = "**Cash:** 75.00%" if shareable else "**Cash:** $75.00"
    assert expected_cash in report


def test_report_marks_account_percentages_undefined_for_zero_equity(capsys) -> None:
    market = {"FUND": quote("10", "ETF")}
    leveraged = AccountState(
        "leveraged",
        "broker",
        AccountConfig(money=0, leverage_rate=10),
        market,
    )
    other = AccountState("other", "broker", AccountConfig(money=100), market)
    apply_portfolio_leverage([leveraged, other])
    distribute_shares({"FUND": 1}, [leveraged, other], market)

    print_report([leveraged, other], market)

    leveraged_report = capsys.readouterr().out.split("## Broker · Other", maxsplit=1)[0]
    assert "**Equity:** $0.00" in leveraged_report
    assert "**Section value:** $10.00 · **Account:** — · **Portfolio:** 10.00%" in leveraged_report
    assert "| FUND | FUND | $10.00 | 1 | $10.00 | — | — | — | — | 10.00% |" in leveraged_report


def test_shareable_report_supports_negative_cash_and_hides_borrowing_amount(capsys) -> None:
    market = {"FUND": quote("5", "ETF")}
    account = AccountState(
        "private_account",
        "private_broker",
        AccountConfig(money=100, fixed_assets={"FUND": 20}, leverage_rate=10),
        market,
    )
    apply_portfolio_leverage([account])
    distribute_shares({"FUND": 1}, [account], market)

    print_report([account], market, shareable=True)

    report = capsys.readouterr().out
    assert "**Gross exposure:** 105.00% · **Cash:** -5.00% · **Leverage:** 10% maximum / 5.00% used" in report
    assert "**Leverage maximum:**" not in report
    assert "**Borrowed:**" not in report
    assert "private_account" not in report
    assert "private_broker" not in report


def test_reports_show_which_target_a_substitute_counts_toward(capsys) -> None:
    market = {
        "NEW": MarketQuote(price=Decimal("100"), quote_type="ETF"),
        "OLD": MarketQuote(price=Decimal("100"), quote_type="ETF"),
    }
    account = AccountState(
        "account",
        "broker",
        AccountConfig(fixed_assets={"OLD": 1}),
        market,
    )

    print_report([account], market, substitutions={"OLD": "NEW"})
    full_report = capsys.readouterr().out
    print_report([account], market, substitutions={"OLD": "NEW"}, shareable=True)
    shareable_report = capsys.readouterr().out

    assert "| OLD | OLD | $100.00 | 1 | $100.00 | — | — | NEW |" in full_report
    assert "| OLD | OLD | $100.00 | — | — | NEW | 100.00% |" in shareable_report


def test_reports_preserve_existing_debt_without_new_borrowing_settings(capsys) -> None:
    market = {"CORE": quote("10", "ETF")}
    account = AccountState("account", "broker", AccountConfig(money=100, fixed_assets={"CORE": 12}), market)
    print_report([account], market)
    full = capsys.readouterr().out
    assert "**Equity:** $100.00" in full
    assert "**Borrowed:** $20.00" in full
    print_report([account], market, shareable=True)
    public = capsys.readouterr().out
    assert "**Leverage:** 20.00% used" in public
    assert "**Cash:** -20.00%" in public
    assert "**Borrowed:**" not in public
