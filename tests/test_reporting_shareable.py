# Copyright Ohyyp 2026
# SPDX-License-Identifier: GPL-3.0-or-later

import json
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from helpers import assert_no_forbidden_keys, make_state, quote

from allocation import apply_portfolio_leverage, distribute_shares
from reporting import build_shareable_snapshot, print_report


@pytest.mark.parametrize("kind", ["ETF", "EQUITY"])
@pytest.mark.parametrize("shareable", [False, True])
def test_peak_prices_and_current_drawdowns_appear_in_both_report_modes(capsys, kind, shareable) -> None:
    market = {"ASSET": quote(80, kind, all_time_high=200, ytd_high=100)}
    state = make_state("private_account", "private_broker", market, fixed_assets={"ASSET": 1})
    print_report([state], market, shareable=shareable)
    output = capsys.readouterr().out
    if shareable:
        snapshot = json.loads(output)
        assert_no_forbidden_keys(snapshot)
        assert snapshot["holdings"][0]["athDrawdownPct"] == -60.0
        assert snapshot["holdings"][0]["ytdDrawdownPct"] == -20.0
        assert "Private Account" not in output
    else:
        headers = [line for line in output.splitlines() if line.startswith("| Ticker |")]
        rows = [line for line in output.splitlines() if line.startswith("| ASSET |")]
        assert all("| ATH | ATH Drawdown | YTD High Drawdown |" in header for header in headers)
        assert len(rows) == 2
        for row, header in zip(rows, headers, strict=True):
            assert row.endswith("| $200.00 | -60.00% | -20.00% |")
            assert row.count("|") == header.count("|")
    assert state.holdings == {"ASSET": Decimal(1)} and state.base_money == 80


def test_reports_show_fixed_leverage_without_exposing_its_amount_when_shareable(capsys) -> None:
    market = {"FUND": quote(5, "ETF")}
    account = make_state(
        "private_account",
        "private_broker",
        market,
        money=1000,
        fixed_assets={"FUND": 200},
        leverage_amount=100,
        blocked_assets=["fund"],
    )
    apply_portfolio_leverage([account])
    print_report([account], market)
    full_report = capsys.readouterr().out
    print_report([account], market, core_tickers=["FUND"], shareable=True)
    shareable_raw = capsys.readouterr().out
    snapshot = json.loads(shareable_raw)
    assert "**Leverage maximum:** $100.00" in full_report and "**Blocked purchases:** FUND" in full_report
    assert snapshot["summary"]["grossExposurePct"] == 100.0 and snapshot["summary"]["borrowingPct"] == 0.0
    assert "$100.00" not in shareable_raw and "blocked" not in shareable_raw.lower()
    assert snapshot["holdings"][0]["ticker"] == "FUND"


def test_shareable_report_keeps_public_metadata_and_omits_private_positions(capsys) -> None:
    market = {
        "FUND": quote(100, "ETF", name="Fund Name", expense_ratio="0.0015", category="Large Growth", year_change="0.2"),
        "STOCK": quote(200, "EQUITY", name="Stock Name", market_cap="1000000000", year_change="0.1"),
    }
    account = make_state("private_account", "private_broker", market, money=1000, fixed_assets={"FUND": 2, "STOCK": 1})
    print_report([account], market, core_tickers=["FUND"], shareable=True)
    raw = capsys.readouterr().out
    snapshot = json.loads(raw)
    assert_no_forbidden_keys(snapshot)
    assert snapshot["schemaVersion"] == "1.0" and snapshot["navHistory"] == {"dimensions": ["date"], "source": []}
    assert snapshot["summary"]["grossExposurePct"] == 40.0 and snapshot["summary"]["netCashPct"] == 60.0
    assert snapshot["summary"]["borrowingPct"] == 0.0 and snapshot["summary"]["futuresExposurePct"] == 0.0
    assert snapshot["summary"]["totalExposurePct"] == 40.0 and snapshot["summary"]["holdingsCount"] == 2
    assert [node["name"] for node in snapshot["allocationTree"]] == ["Core", "Satellite", "Cash"]
    assert snapshot["allocationTree"][0]["value"] == [20.0, 20.0]
    assert snapshot["allocationTree"][1]["value"] == [20.0, 10.0]
    assert snapshot["allocationTree"][2]["value"] == [60.0, 0.0]
    by_ticker = {row["ticker"]: row for row in snapshot["holdings"]}
    assert by_ticker["FUND"] == {
        "ticker": "FUND",
        "name": "Fund Name",
        "assetClass": "ETF",
        "bucket": "Core",
        "weightPct": 20.0,
        "exposurePct": 20.0,
        "price": 100.0,
        "expenseRatioPct": 0.15,
        "oneYearChangePct": 20.0,
        "athDrawdownPct": None,
        "ytdDrawdownPct": None,
        "countsToward": None,
    }
    assert by_ticker["STOCK"] == {
        "ticker": "STOCK",
        "name": "Stock Name",
        "assetClass": "Equity",
        "bucket": "Satellite",
        "weightPct": 20.0,
        "exposurePct": 20.0,
        "price": 200.0,
        "expenseRatioPct": None,
        "oneYearChangePct": 10.0,
        "athDrawdownPct": None,
        "ytdDrawdownPct": None,
        "countsToward": None,
    }
    assert all(
        p not in raw for p in ("private_broker", "private_account", "Private Broker", "Private Account", "$1,000.00")
    )


def test_shareable_report_apportions_rounding_to_exactly_one_hundred(capsys) -> None:
    market = {t: quote(1) for t in ("A", "B", "C")}
    print_report([make_state(market=market, fixed_assets={"A": 1, "B": 1, "C": 1})], market, shareable=True)
    snapshot = json.loads(capsys.readouterr().out)
    assert {r["ticker"]: r["weightPct"] for r in snapshot["holdings"]} == {"A": 33.34, "B": 33.33, "C": 33.33}
    assert snapshot["summary"]["netCashPct"] == 0.0
    assert [n["name"] for n in snapshot["allocationTree"]] == ["Satellite"]


@pytest.mark.parametrize("shareable", [False, True])
def test_fixed_cash_is_reported_as_cash_not_a_security_row(capsys, shareable) -> None:
    market = {"STOCK": quote(25)}
    print_report([make_state(market=market, fixed_assets={"STOCK": 1, "CASH": 75})], market, shareable=shareable)
    output = capsys.readouterr().out
    if shareable:
        snapshot = json.loads(output)
        assert [row["ticker"] for row in snapshot["holdings"]] == ["STOCK"] and snapshot["summary"][
            "netCashPct"
        ] == 75.0
    else:
        assert "| CASH |" not in output and "| STOCK |" in output and "**Cash:** $75.00" in output


def test_shareable_report_supports_negative_cash_and_hides_borrowing_amount(capsys) -> None:
    market = {"FUND": quote(5, "ETF")}
    account = make_state(
        "private_account", "private_broker", market, money=100, fixed_assets={"FUND": 20}, leverage_rate=10
    )
    apply_portfolio_leverage([account])
    distribute_shares({"FUND": 1}, [account], market)
    print_report([account], market, shareable=True)
    raw = capsys.readouterr().out
    snapshot = json.loads(raw)
    assert (
        snapshot["summary"]["grossExposurePct"] == 105.0
        and snapshot["summary"]["netCashPct"] == -5.0
        and snapshot["summary"]["borrowingPct"] == 5.0
    )
    assert "Cash" not in [n["name"] for n in snapshot["allocationTree"]]
    assert "private_account" not in raw and "private_broker" not in raw


def test_build_shareable_snapshot_formats_deterministic_timestamps_and_weighted_buckets() -> None:
    market = {
        "CORE_A": quote(100, "ETF", name="Core A", year_change="0.10"),
        "CORE_B": quote(100, "ETF", name="Core B", year_change="0.30"),
        "STOCK": quote(100, "EQUITY", name="Stock"),
    }
    state = make_state("acct", "broker", market, fixed_assets={"CORE_A": 1, "CORE_B": 3, "STOCK": 1})
    snapshot = build_shareable_snapshot(
        [state], market, {}, core_tickers=["CORE_A", "CORE_B"], as_of=datetime(2026, 12, 2, 18, 30, tzinfo=UTC)
    )
    assert snapshot["summary"]["asOf"] == "2026-12-02" and snapshot["summary"]["updatedAt"] == "2026-12-02T18:30:00Z"
    assert snapshot["allocationTree"][0]["value"] == [80.0, 25.0] and snapshot["allocationTree"][1]["value"] == [
        20.0,
        0.0,
    ]
