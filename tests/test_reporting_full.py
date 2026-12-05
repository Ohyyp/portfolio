# Copyright Ohyyp 2026
# SPDX-License-Identifier: GPL-3.0-or-later

import json
from decimal import Decimal

import pytest
from helpers import assert_no_forbidden_keys, make_state, make_states, quote

from allocation import allocate_core, apply_portfolio_leverage, distribute_shares
from reporting import format_money, format_price_highs, format_shares, print_report


def test_money_format_does_not_expose_negative_zero() -> None:
    assert format_money(Decimal("-0.001")) == "$0.00"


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
    assert format_price_highs(quote(80, all_time_high=ath, ytd_high=ytd)) == expected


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
    states = make_states(
        {"first": {"fixed_assets": {"FUND": "0.0004"}}, "second": {"fixed_assets": {"FUND": "0.0004"}}}, market
    )
    print_report(states, market)
    portfolio, accounts = capsys.readouterr().out.split("## Broker · First\n", maxsplit=1)
    assert "| FUND | FUND | $10,000.00 | 0.001 | $8.00 |" in portfolio
    assert "| FUND | FUND | $10,000.00 | 0.000 | $4.00 |" in accounts
    assert all(state.holdings["FUND"] == Decimal("0.0004") for state in states) and all(
        state.base_money == 4 for state in states
    )


def test_report_treats_non_etf_quote_types_as_equities(capsys) -> None:
    market = {
        "FUND": quote(100, "ETF", name="Fund Name", expense_ratio="0.0015", category="Large Growth"),
        "UNKNOWN": quote(200, None, name="Mystery | Corp", market_cap="1234567890000", year_change="0.1234"),
    }
    account = make_state(
        "roth_401k", "charles_schwab", market, money=Decimal(300), fixed_assets={"FUND": 1, "UNKNOWN": 1}
    )
    print_report([account], market)
    report = capsys.readouterr().out
    etf_sec, eq_sec = report.split("## Charles Schwab · Roth 401(k)\n", maxsplit=1)[1].split("### Equities")
    assert (
        report.startswith("# Portfolio Allocation")
        and "**Equity:** $300.00 · **Gross exposure:** 100.00% · **Cash:** $0.00" in report
    )
    assert "## Charles Schwab · Roth 401(k)" in report
    assert all(s in etf_sec for s in ("### ETFs", "FUND", "Fund Name", "0.15%", "Large Growth"))
    assert all(s in eq_sec for s in ("UNKNOWN", "Mystery \\| Corp", "$1.23T", "12.34%"))


def test_report_includes_cash_in_final_values_and_percentages(capsys) -> None:
    market = {"FUND": quote(3, "ETF")}
    print_report([make_state(market=market, money=Decimal("1.5"), fixed_assets={"FUND": Decimal("0.333333")})], market)
    report = capsys.readouterr().out
    assert report.count("**Equity:** $1.50") == 2 and "**Cash:** $0.50" in report
    assert (
        "| FUND | FUND | $3.00 | 0.333 | $0.99 |" in report
        and "**Section value:** $0.99" in report
        and "66.67%" in report
    )


def test_report_marks_account_percentages_undefined_for_zero_equity(capsys) -> None:
    market = {"FUND": quote(10, "ETF")}
    leveraged = make_state("leveraged", "broker", market, money=0, leverage_rate=10)
    other = make_state("other", "broker", market, money=100)
    apply_portfolio_leverage([leveraged, other])
    distribute_shares({"FUND": 1}, [leveraged, other], market)
    print_report([leveraged, other], market)
    lev_report = capsys.readouterr().out.split("## Broker · Other", maxsplit=1)[0]
    assert "**Equity:** $0.00" in lev_report
    assert "**Section value:** $10.00 · **Account:** — · **Portfolio:** 10.00%" in lev_report
    assert "| FUND | FUND | $10.00 | 1 | $10.00 | — | — | — | — | 10.00% |" in lev_report


def test_full_report_displays_disabled_purchases_summary(capsys) -> None:
    market = {"CORE": quote(100, "ETF")}
    print_report(
        [make_state("locked", "broker", market, allow_purchases=False, fixed_assets={"CORE": 5, "CASH": Decimal(200)})],
        market,
    )
    out = capsys.readouterr().out
    assert (
        "**Equity:** $700.00 · **Cash:** $200.00 · **Purchases:** disabled" in out
        and "### Planned Purchases" not in out
    )


def test_report_aggregates_positions_across_accounts_and_preserves_account_details(capsys) -> None:
    market = {"FUND": quote(10, "ETF"), "STOCK": quote(20), "OLD": quote(25, "ETF"), "NEW": quote(50, "ETF")}
    accounts = make_states(
        {
            "first": {"money": 500, "fixed_assets": {"FUND": Decimal("1.12567"), "STOCK": 3, "OLD": 2}},
            "second": {"money": 500, "fixed_assets": {"FUND": Decimal("2.5"), "STOCK": 4, "NEW": 1}},
        },
        market,
    )
    print_report(accounts, market, substitutions={"OLD": "NEW"})
    portfolio, acct_reports = capsys.readouterr().out.split("## Broker · First\n", maxsplit=1)
    first, second = acct_reports.split("## Broker · Second\n", maxsplit=1)
    assert (
        "## Portfolio\n" in portfolio
        and "**Equity:** $1,000.00 · **Gross exposure:** 27.63% · **Cash:** $723.74" in portfolio
    )
    assert "| FUND | FUND | $10.00 | 3.626 | $36.25 | — | — | — | 3.63% |" in portfolio
    assert "| STOCK | STOCK | $20.00 | 7 | $140.00 | — | — | 14.00% |" in portfolio
    assert "| OLD | OLD | $25.00 | 2 | $50.00 | — | — | NEW | 5.00% |" in portfolio
    assert "| NEW | NEW | $50.00 | 1 | $50.00 | — | — | — | 5.00% |" in portfolio
    assert portfolio.count("| FUND |") == 1 and "| Account |" not in portfolio and "**Account:**" not in portfolio
    assert "| FUND | FUND | $10.00 | 1.126 | $11.25 | — | — | — | 2.25% | 1.13% |" in first
    assert "| FUND | FUND | $10.00 | 2.500 | $25.00 | — | — | — | 5.00% | 2.50% |" in second


def test_portfolio_summary_accounts_for_borrowing_without_double_counting(capsys) -> None:
    market = {"FUND": quote(5, "ETF")}
    single = make_state("leveraged", "broker", market, money=100, fixed_assets={"FUND": 20}, leverage_rate=10)
    apply_portfolio_leverage([single])
    distribute_shares({"FUND": 1}, [single], market)
    print_report([single], market)
    portfolio = capsys.readouterr().out.split("## Broker · Leveraged\n", maxsplit=1)[0]
    assert "**Equity:** $100.00 · **Gross exposure:** 105.00% · **Cash:** -$5.00" in portfolio
    assert "| FUND | FUND | $5.00 | 21 | $105.00 | — | — | — | 105.00% |" in portfolio


def test_report_explains_portfolio_based_leverage(capsys) -> None:
    market = {"FUND": quote(5, "ETF")}
    accounts = make_states(
        {"leveraged": {"money": 100, "fixed_assets": {"FUND": 20}, "leverage_rate": 1}, "other": {"money": 900}}, market
    )
    apply_portfolio_leverage(accounts)
    distribute_shares({"FUND": 1}, accounts, market)
    print_report(accounts, market)
    report = capsys.readouterr().out
    assert (
        "**Leverage maximum:** 1% ($10.00)" in report
        and "**Borrowed:** $5.00" in report
        and "**Cash:** -$5.00" in report
    )
    assert "**Equity:** $1,000.00 · **Gross exposure:** 10.50% · **Cash:** $895.00" in report


def test_reports_show_which_target_a_substitute_counts_toward(capsys) -> None:
    market = {"NEW": quote(100, "ETF"), "OLD": quote(100, "ETF")}
    account = make_state(market=market, fixed_assets={"OLD": 1})
    print_report([account], market, substitutions={"OLD": "NEW"})
    full_report = capsys.readouterr().out
    print_report([account], market, substitutions={"OLD": "NEW"}, core_tickers=["NEW"], shareable=True)
    snap = json.loads(capsys.readouterr().out)
    assert "| OLD | OLD | $100.00 | 1 | $100.00 | — | — | NEW |" in full_report
    assert (
        snap["holdings"][0]["countsToward"] == "NEW"
        and snap["holdings"][0]["bucket"] == "Core"
        and snap["holdings"][0]["weightPct"] == 100.0
    )
    assert snap["exposureTargets"] == [
        {"target": "NEW", "bucket": "Core", "securitiesPct": 100.0, "futuresPct": 0.0, "totalPct": 100.0}
    ]


def test_reports_preserve_existing_debt_without_new_borrowing_settings(capsys) -> None:
    market = {"CORE": quote(10, "ETF")}
    acct = make_state(market=market, money=100, fixed_assets={"CORE": 12})
    print_report([acct], market)
    full = capsys.readouterr().out
    assert "**Equity:** $100.00" in full and "**Borrowed:** $20.00" in full
    print_report([acct], market, shareable=True)
    public = json.loads(capsys.readouterr().out)
    assert (
        public["summary"]["borrowingPct"] == 20.0
        and public["summary"]["netCashPct"] == -20.0
        and public["summary"]["grossExposurePct"] == 120.0
    )


def test_reports_include_derivatives_equity_and_hide_dollars_when_shareable(capsys) -> None:
    market = {"CORE": quote(50, "ETF")}
    account = make_state(
        "private_account",
        "private_broker",
        market,
        fixed_assets={"CORE": 10, "CASH": Decimal(-200)},
        derivatives_equity=Decimal(80),
        leverage_amount=Decimal(500),
        leverage_mode="min",
    )
    apply_portfolio_leverage([account])
    allocate_core([account], {"CORE": 100}, market)
    print_report([account], market)
    full = capsys.readouterr().out
    assert (
        "**Equity:** $380.00" in full
        and "**Cash:** -$500.00 · **Derivatives equity:** $80.00" in full
        and "**Borrowed:** $500.00" in full
    )
    print_report([account], market, core_tickers=["CORE"], shareable=True)
    public_raw = capsys.readouterr().out
    public = json.loads(public_raw)
    assert_no_forbidden_keys(public)
    assert (
        public["summary"]["grossExposurePct"] == 210.53
        and public["summary"]["netCashPct"] == -110.53
        and public["summary"]["borrowingPct"] == 131.58
    )
    assert all(p not in public_raw.lower() for p in ("derivatives", "$80.00", "380"))


def test_reports_render_crypto_sections_and_hide_quantities_when_shareable(capsys) -> None:
    market = {
        "CORE": quote(100, "ETF"),
        "BTC-USD": quote(50000, "CRYPTOCURRENCY", name="Bitcoin USD", all_time_high=100000, ytd_high=80000),
    }
    acct = make_state(
        "private_account",
        "private_broker",
        market,
        fixed_assets={"CORE": 1, "CASH": Decimal(500)},
        crypto={"BTC": Decimal("0.02")},
    )
    print_report([acct], market)
    full = capsys.readouterr().out
    assert "**Equity:** $1,600.00 · **Gross exposure:** 68.75% · **Cash:** $500.00" in full
    assert "| BTC | Bitcoin USD | $50,000.00 | 0.02 | $1,000.00 | 62.50% | $100,000.00 | -50.00% | -37.50% |" in full
    print_report([acct], market, core_tickers=["CORE"], shareable=True)
    raw = capsys.readouterr().out
    pub = json.loads(raw)
    assert_no_forbidden_keys(pub)
    btc = next(row for row in pub["holdings"] if row["ticker"] == "BTC")
    assert btc == {
        "ticker": "BTC",
        "name": "Bitcoin USD",
        "assetClass": "Crypto",
        "bucket": "Satellite",
        "weightPct": 62.5,
        "exposurePct": 62.5,
        "price": 50000.0,
        "expenseRatioPct": None,
        "oneYearChangePct": None,
        "athDrawdownPct": -50.0,
        "ytdDrawdownPct": -37.5,
        "countsToward": None,
    }
    assert all(p not in raw for p in ("0.02", "1000.0", "1600", "Private"))


def test_full_report_prints_planned_purchases_delta_table_and_shareable_omits_it(capsys) -> None:
    market = {"FUND": quote(50, "ETF", name="Core ETF"), "STOCK": quote(20, "EQUITY", name="Alpha Corp")}
    first = make_state("first", "broker", market, fixed_assets={"FUND": 1, "CASH": Decimal(200)})
    second = make_state("second", "broker", market, fixed_assets={"STOCK": 2, "CASH": Decimal(40)})
    distribute_shares({"FUND": 3, "STOCK": 2}, [first, second], market)
    print_report([first, second], market)
    full = capsys.readouterr().out
    assert "### Planned Purchases" in full and "**Total planned purchases:** $190.00" in full
    assert "| Broker · First | FUND | Core ETF | $50.00 | 3 | $150.00 |" in full
    assert "| Broker · Second | STOCK | Alpha Corp | $20.00 | 2 | $40.00 |" in full
    assert full.index("### Planned Purchases") < full.index("### ETFs")
    print_report([first, second], market, core_tickers=["FUND"], shareable=True)
    pub_raw = capsys.readouterr().out
    assert_no_forbidden_keys(json.loads(pub_raw))
    assert "Planned Purchases" not in pub_raw and "plannedPurchases" not in pub_raw
