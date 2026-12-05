# Copyright Ohyyp 2026
# SPDX-License-Identifier: GPL-3.0-or-later

import json
from dataclasses import replace
from decimal import Decimal

import pytest
from helpers import assert_no_forbidden_keys, make_config, quote, run_allocator

import portfolio_allocator


def test_peak_metadata_does_not_change_allocation(monkeypatch) -> None:
    config = make_config({"account": {"money": 1000, "fixed_assets": {"STOCK": 1}}}, satellite={"STOCK": 25})
    market = {"CORE": quote("50", "ETF"), "STOCK": quote("100")}
    snapshots = []
    monkeypatch.setattr(portfolio_allocator, "fetch_market_data", lambda tickers: market.copy())
    monkeypatch.setattr(
        portfolio_allocator,
        "print_report",
        lambda states, *args, **kwargs: snapshots.append(
            [(s.holdings.copy(), s.free_cash, s.base_money) for s in states]
        ),
    )
    portfolio_allocator.run(config)
    market = {t: replace(v, all_time_high=Decimal(1000), ytd_high=Decimal(500)) for t, v in market.items()}
    portfolio_allocator.run(config)
    assert snapshots[0] == snapshots[1]


def test_run_executes_the_complete_offline_allocation(monkeypatch, capsys) -> None:
    config = make_config(
        {"test_account": {"money": 1000}},
        brokers={"test_broker": {"test_account": {"money": 1000}}},
        core={"CORE_A": 40, "CORE_B": 60},
        satellite={"TARGET": 50},
        equity_lot_size=1,
    )
    market = {"TARGET": quote(100), "CORE_A": quote(100, "ETF"), "CORE_B": quote(50, "ETF")}
    report, _ = run_allocator(monkeypatch, capsys, config, market)
    assert "| TARGET | TARGET | $100.00 | 5 |" in report
    assert "| CORE_A | CORE_A | $100.00 | 2 |" in report
    assert "| CORE_B | CORE_B | $50.00 | 6 |" in report


def test_main_returns_failure_for_invalid_config(tmp_path, capsys) -> None:
    config_path = tmp_path / "invalid.toml"
    config_path.write_text("satellite = {}", encoding="utf-8")
    assert portfolio_allocator.main([str(config_path)]) == 1
    assert "Error: Invalid config" in capsys.readouterr().err


def test_parser_supports_shareable_report() -> None:
    args = portfolio_allocator.build_parser().parse_args(["--shareable", "config.toml"])
    assert args.shareable is True and args.config.name == "config.toml"


def test_main_passes_shareable_to_report(monkeypatch) -> None:
    sentinel = object()
    received: list[tuple[object, bool, bool]] = []
    monkeypatch.setattr(portfolio_allocator, "load_config", lambda path: sentinel)
    monkeypatch.setattr(
        portfolio_allocator, "run", lambda v, *, shareable, current: received.append((v, shareable, current))
    )
    assert portfolio_allocator.main(["--shareable", "config.toml"]) == 0
    assert portfolio_allocator.main(["--shareable", "--current", "config.toml"]) == 0
    assert received == [(sentinel, True, False), (sentinel, True, True)]


@pytest.mark.parametrize("shareable", [False, True])
def test_main_loads_namespaced_config_end_to_end(tmp_path, monkeypatch, capsys, shareable) -> None:
    path = tmp_path / "config.toml"
    path.write_text(
        "[strategy]\nequity_lot_size = 1\n[strategy.core]\nCORE = 100\n[strategy.satellite]\nSTOCK = 3\n"
        "[accounts.private_broker.private_account]\nmoney = 1000\n"
        "[accounts.private_broker.private_account.fixed_assets]\nOLD = 1\n"
        "[accounts.private_broker.private_account.futures]\nMINI = 1\n"
        '[instruments.substitutions]\nOLD = "CORE"\n'
        '[instruments.futures.MINI]\nquote = "MINI=F"\nmultiplier = 2\ntarget = "CORE"\n',
        encoding="utf-8",
    )
    market = {"CORE": quote(100, "ETF"), "STOCK": quote(40), "OLD": quote(100, "ETF"), "MINI=F": quote(100, "FUTURE")}
    monkeypatch.setattr(portfolio_allocator, "fetch_market_data", lambda t: market if t == set(market) else None)
    assert portfolio_allocator.main([str(path), *(["--shareable"] if shareable else [])]) == 0
    captured = capsys.readouterr()
    out = captured.out
    assert captured.err == "" and "STOCK" in out
    if shareable:
        snapshot = json.loads(out)
        assert_no_forbidden_keys(snapshot)
        assert snapshot["schemaVersion"] == "1.0"
        assert all(p not in out for p in ("Private Broker", "Private Account", "$1,000.00"))
        assert [row["target"] for row in snapshot["exposureTargets"]] == ["CORE", "STOCK"]
    else:
        assert "MINI=F" in out and "| CORE | CORE | $100.00 | 8 |" in out
        assert "| STOCK | STOCK | $40.00 | 1 |" in out and "**Cash:** $60.00" in out


def test_unfillable_satellite_still_generates_a_report(monkeypatch, capsys) -> None:
    config = make_config({"account": {"money": 99}})
    monkeypatch.setattr(portfolio_allocator, "load_config", lambda path: config)
    monkeypatch.setattr(
        portfolio_allocator, "fetch_market_data", lambda t: {"CORE": quote(10, "ETF"), "STOCK": quote(100)}
    )
    assert portfolio_allocator.main(["unused.toml"]) == 0
    captured = capsys.readouterr()
    assert captured.out.startswith("# Portfolio Allocation\n") and "| STOCK |" not in captured.out
    assert "| CORE | CORE | $10.00 | 9 |" in captured.out and "**Cash:** $9.00" in captured.out and captured.err == ""


@pytest.mark.parametrize("ticker, quote_type, succeeds", [("OTHER", "EQUITY", False), ("CORE", "EQUITY", True)])
def test_duplicate_equities_fail_before_output_but_declared_etfs_can_span_accounts(
    monkeypatch, capsys, ticker, quote_type, succeeds
) -> None:
    config = make_config(
        {"first": {"money": 100, "fixed_assets": {ticker: 1}}, "second": {"money": 100, "fixed_assets": {ticker: 1}}}
    )
    market = {"CORE": quote(100, "ETF"), "STOCK": quote(10), ticker: quote(100, quote_type)}
    monkeypatch.setattr(portfolio_allocator, "load_config", lambda path: config)
    monkeypatch.setattr(portfolio_allocator, "fetch_market_data", lambda tickers: market)
    assert portfolio_allocator.main(["unused.toml"]) == (0 if succeeds else 1)
    captured = capsys.readouterr()
    if succeeds:
        assert (
            captured.out.startswith("# Portfolio Allocation\n")
            and "configured ETF assets as ETFs: CORE" in captured.err
        )
    else:
        assert (
            captured.out == ""
            and "Equity OTHER is held in multiple accounts" in captured.err
            and "Traceback" not in captured.err
        )


def test_run_buys_zero_percent_satellites_and_rounds_positive_minimums_up(monkeypatch, capsys) -> None:
    config = make_config({"account": {"money": 10000}}, satellite={"STOCK": 3, "SMALL": 0}, equity_lot_size=1)
    market = {"CORE": quote(100, "ETF"), "STOCK": quote(200), "SMALL": quote(50)}
    report, _ = run_allocator(monkeypatch, capsys, config, market)
    stock_row = next(line for line in report.splitlines() if line.startswith("| STOCK |"))
    small_row = next(line for line in report.splitlines() if line.startswith("| SMALL |"))
    assert stock_row.startswith("| STOCK | STOCK | $200.00 | 2 | $400.00 |") and "| 4.00% |" in stock_row
    assert small_row.startswith("| SMALL | SMALL | $50.00 | 1 | $50.00 |") and "| 0.50% |" in small_row
    assert "**Cash:** $50.00" in report


@pytest.mark.parametrize("shareable", [False, True])
def test_fixed_futures_account_needs_neither_money_nor_explicit_zero_cash(
    tmp_path, monkeypatch, capsys, shareable
) -> None:
    path = tmp_path / "config.toml"
    path.write_text(
        "[strategy.core]\nCORE = 100\n[strategy.satellite]\nSTOCK = 0\n"
        "[accounts.broker.account.fixed_assets]\nCORE = 1\n"
        "[accounts.broker.account.futures]\nMINI = 1\n"
        '[instruments.futures.MINI]\nquote = "MINI=F"\nmultiplier = 2\ntarget = "CORE"\n',
        encoding="utf-8",
    )
    market = {"CORE": quote(100, "ETF"), "STOCK": quote(10), "MINI=F": quote(100, "FUTURE")}
    monkeypatch.setattr(portfolio_allocator, "fetch_market_data", lambda tickers: market.copy())
    assert portfolio_allocator.main([str(path), *(["--shareable"] if shareable else [])]) == 0
    captured = capsys.readouterr()
    assert captured.err == "" and "| CASH |" not in captured.out
    if shareable:
        s = json.loads(captured.out)["summary"]
        assert s["netCashPct"] == 0.0 and s["futuresExposurePct"] == 200.0 and s["totalExposurePct"] == 300.0
    else:
        assert "MINI=F" in captured.out and "**Equity:** $100.00" in captured.out and "**Cash:** $0.00" in captured.out
        assert "| Exposure / equity | $300.00 | 300.00% |" in captured.out


def test_current_mode_reports_actual_holdings_without_planned_purchases(monkeypatch, capsys) -> None:
    config = make_config(
        {
            "account": {
                "leverage_amount": 500,
                "leverage_mode": "min",
                "fixed_assets": {"HELD": 4, "CASH": Decimal(200)},
            }
        },
        core={"HELD": 50, "UNHELD_CORE": 50},
        satellite={"UNHELD_SAT": 10},
        equity_lot_size=1,
    )
    fetched: list[set[str]] = []
    monkeypatch.setattr(
        portfolio_allocator, "fetch_market_data", lambda t: fetched.append(set(t)) or {"HELD": quote(100, "ETF")}
    )
    portfolio_allocator.run(config, current=True)
    full = capsys.readouterr().out
    assert fetched[-1] == {"HELD"} and "### Planned Purchases" not in full
    assert "**Equity:** $600.00 · **Gross exposure:** 66.67% · **Cash:** $200.00" in full
    assert "| HELD | HELD | $100.00 | 4 | $400.00 |" in full

    portfolio_allocator.run(config, shareable=True, current=True)
    public = json.loads(capsys.readouterr().out)
    assert_no_forbidden_keys(public)
    assert fetched[-1] == {"HELD"} and [r["ticker"] for r in public["holdings"]] == ["HELD"]
    assert (
        public["summary"]["grossExposurePct"] == 66.67
        and public["summary"]["netCashPct"] == 33.33
        and public["summary"]["borrowingPct"] == 0.0
    )


def test_run_treats_configured_core_assets_as_etfs_when_yahoo_disagrees(monkeypatch, capsys) -> None:
    cfg = make_config({"account": {"money": 1000}}, core={"UNKNOWN": 100}, satellite={"TARGET": 50}, equity_lot_size=1)
    out, err = run_allocator(monkeypatch, capsys, cfg, {"TARGET": quote(100), "UNKNOWN": quote(50, "UNKNOWN")})
    assert "Yahoo did not classify configured ETF assets as ETFs: UNKNOWN" in err
    etf_sec, eq_sec = out.split("## Broker · Account\n", maxsplit=1)[1].split("### Equities", maxsplit=1)
    assert "UNKNOWN" in etf_sec and "UNKNOWN" not in eq_sec


def test_run_uses_config_account_order_for_risk_priority(monkeypatch, capsys) -> None:
    cfg = make_config(
        {"preferred": {"money": 100}, "later": {"money": 100}}, satellite={"STOCK": 50}, equity_lot_size=1
    )
    rep, _ = run_allocator(monkeypatch, capsys, cfg, {"CORE": quote(100, "ETF"), "STOCK": quote(100)})
    preferred, later = rep.split("## Broker · Preferred\n", maxsplit=1)[1].split("## Broker · Later\n", maxsplit=1)
    assert "STOCK" in preferred and "CORE" not in preferred and "CORE" in later and "STOCK" not in later
