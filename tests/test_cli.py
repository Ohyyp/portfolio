# Copyright Ohyyp 2026
# SPDX-License-Identifier: GPL-3.0-or-later

from dataclasses import replace
from decimal import Decimal

import pytest

import portfolio_allocator
from configuration import Config
from market_data import MarketQuote


def quote(price: str, quote_type: str = "EQUITY") -> MarketQuote:
    return MarketQuote(price=Decimal(price), quote_type=quote_type)


def test_peak_metadata_does_not_change_allocation(monkeypatch) -> None:
    config = Config(
        strategy={"core": {"CORE": 100}, "satellite": {"STOCK": 25}},
        accounts={"broker": {"account": {"money": 1000, "fixed_assets": {"STOCK": 1}}}},
    )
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
    market = {
        ticker: replace(value, all_time_high=Decimal(1000), ytd_high=Decimal(500)) for ticker, value in market.items()
    }

    portfolio_allocator.run(config)

    assert snapshots[0] == snapshots[1]


def test_run_executes_the_complete_offline_allocation(monkeypatch, capsys) -> None:
    config = Config(
        strategy={"core": {"CORE_A": 40, "CORE_B": 60}, "satellite": {"TARGET": 50}},
        accounts={
            "test_broker": {
                "test_account": {
                    "money": 1000,
                }
            }
        },
    )
    market = {
        "TARGET": quote("100"),
        "CORE_A": quote("100", "ETF"),
        "CORE_B": quote("50", "ETF"),
    }
    monkeypatch.setattr(
        portfolio_allocator,
        "fetch_market_data",
        lambda tickers: market,
    )

    portfolio_allocator.run(config)

    report = capsys.readouterr().out
    assert "| TARGET | TARGET | $100.00 | 5 |" in report
    assert "| CORE_A | CORE_A | $100.00 | 2 |" in report
    assert "| CORE_B | CORE_B | $50.00 | 6 |" in report


def test_main_returns_failure_for_invalid_config(tmp_path, capsys) -> None:
    config_path = tmp_path / "invalid.toml"
    config_path.write_text("satellite = {}", encoding="utf-8")

    exit_code = portfolio_allocator.main([str(config_path)])

    assert exit_code == 1
    assert "Error: Invalid config" in capsys.readouterr().err


@pytest.mark.parametrize("shareable", [False, True])
def test_main_loads_namespaced_config_end_to_end(tmp_path, monkeypatch, capsys, shareable) -> None:
    path = tmp_path / "config.toml"
    path.write_text(
        """
[strategy.core]
CORE = 100
[strategy.satellite]
STOCK = 3
[accounts.private_broker.private_account]
money = 1000
[accounts.private_broker.private_account.fixed_assets]
OLD = 1
[accounts.private_broker.private_account.futures]
MINI = 1
[instruments.substitutions]
OLD = "CORE"
[instruments.futures.MINI]
quote = "MINI=F"
multiplier = 2
target = "CORE"
""",
        encoding="utf-8",
    )
    market = {
        "CORE": quote("100", "ETF"),
        "STOCK": quote("40"),
        "OLD": quote("100", "ETF"),
        "MINI=F": quote("100", "FUTURE"),
    }

    def fetch(tickers):
        assert tickers == set(market)
        return market

    monkeypatch.setattr(portfolio_allocator, "fetch_market_data", fetch)

    assert portfolio_allocator.main([str(path), *(["--shareable"] if shareable else [])]) == 0

    captured = capsys.readouterr()
    assert captured.err == ""
    assert "MINI=F" in captured.out
    assert "STOCK" in captured.out
    if shareable:
        for private in ("Private Broker", "Private Account", "| Shares |", "$1,000.00"):
            assert private not in captured.out
    else:
        assert "| CORE | CORE | $100.00 | 8 |" in captured.out
        assert "| STOCK | STOCK | $40.00 | 1 |" in captured.out
        assert "**Cash:** $60.00" in captured.out


def test_unfillable_satellite_still_generates_a_report(monkeypatch, capsys) -> None:
    config = Config(
        strategy={"core": {"CORE": 100}, "satellite": {"STOCK": 0}}, accounts={"broker": {"account": {"money": 99}}}
    )
    monkeypatch.setattr(portfolio_allocator, "load_config", lambda path: config)
    monkeypatch.setattr(
        portfolio_allocator, "fetch_market_data", lambda tickers: {"CORE": quote("10", "ETF"), "STOCK": quote("100")}
    )

    assert portfolio_allocator.main(["unused.toml"]) == 0

    captured = capsys.readouterr()
    assert captured.out.startswith("# Portfolio Allocation\n")
    assert "| STOCK |" not in captured.out
    assert "| CORE | CORE | $10.00 | 9 |" in captured.out
    assert "**Cash:** $9.00" in captured.out
    assert captured.err == ""


@pytest.mark.parametrize("ticker, quote_type, succeeds", [("OTHER", "EQUITY", False), ("CORE", "EQUITY", True)])
def test_duplicate_equities_fail_before_output_but_declared_etfs_can_span_accounts(
    monkeypatch, capsys, ticker, quote_type, succeeds
) -> None:
    config = Config(
        strategy={"core": {"CORE": 100}, "satellite": {"STOCK": 0}},
        accounts={
            "broker": {
                "first": {"money": 100, "fixed_assets": {ticker: 1}},
                "second": {"money": 100, "fixed_assets": {ticker: 1}},
            }
        },
    )
    market = {"CORE": quote("100", "ETF"), "STOCK": quote("10"), ticker: quote("100", quote_type)}
    monkeypatch.setattr(portfolio_allocator, "load_config", lambda path: config)
    monkeypatch.setattr(portfolio_allocator, "fetch_market_data", lambda tickers: market)

    assert portfolio_allocator.main(["unused.toml"]) == (0 if succeeds else 1)

    captured = capsys.readouterr()
    if succeeds:
        assert captured.out.startswith("# Portfolio Allocation\n")
        assert "configured ETF assets as ETFs: CORE" in captured.err
    else:
        assert captured.out == ""
        assert "Equity OTHER is held in multiple accounts" in captured.err
        assert "Traceback" not in captured.err


def test_run_buys_zero_percent_satellites_and_rounds_positive_minimums_up(monkeypatch, capsys) -> None:
    config = Config(
        strategy={"core": {"CORE": 100}, "satellite": {"STOCK": 3, "SMALL": 0}},
        accounts={"broker": {"account": {"money": 10000}}},
    )
    market = {"CORE": quote("100", "ETF"), "STOCK": quote("200"), "SMALL": quote("50")}

    def fetch(tickers):
        assert tickers == set(market)
        return market

    monkeypatch.setattr(portfolio_allocator, "fetch_market_data", fetch)

    portfolio_allocator.run(config)

    report = capsys.readouterr().out
    stock_row = next(line for line in report.splitlines() if line.startswith("| STOCK |"))
    small_row = next(line for line in report.splitlines() if line.startswith("| SMALL |"))
    assert stock_row.startswith("| STOCK | STOCK | $200.00 | 2 | $400.00 |")
    assert "| 4.00% |" in stock_row
    assert small_row.startswith("| SMALL | SMALL | $50.00 | 1 | $50.00 |")
    assert "| 0.50% |" in small_row
    assert "**Cash:** $50.00" in report


def test_parser_supports_shareable_report() -> None:
    args = portfolio_allocator.build_parser().parse_args(["--shareable", "config.toml"])

    assert args.shareable is True
    assert args.config.name == "config.toml"


@pytest.mark.parametrize("shareable", [False, True])
def test_fixed_futures_account_needs_neither_money_nor_explicit_zero_cash(
    tmp_path, monkeypatch, capsys, shareable
) -> None:
    path = tmp_path / "config.toml"
    path.write_text(
        """
[strategy.core]
CORE = 100
[strategy.satellite]
STOCK = 0
[accounts.broker.account.fixed_assets]
CORE = 1
[accounts.broker.account.futures]
MINI = 1
[instruments.futures.MINI]
quote = "MINI=F"
multiplier = 2
target = "CORE"
""",
        encoding="utf-8",
    )
    market = {"CORE": quote("100", "ETF"), "STOCK": quote("10"), "MINI=F": quote("100", "FUTURE")}
    monkeypatch.setattr(portfolio_allocator, "fetch_market_data", lambda tickers: market.copy())

    assert portfolio_allocator.main([str(path), *(["--shareable"] if shareable else [])]) == 0

    captured = capsys.readouterr()
    assert captured.err == ""
    assert "MINI=F" in captured.out
    assert "| CASH |" not in captured.out
    if shareable:
        assert "**Cash:** 0.00%" in captured.out
        assert "| Exposure / equity | 300.00% |" in captured.out
    else:
        assert "**Equity:** $100.00" in captured.out
        assert "**Cash:** $0.00" in captured.out
        assert "| Exposure / equity | $300.00 | 300.00% |" in captured.out


@pytest.mark.parametrize("shareable", [False, True])
def test_fixed_cash_can_be_allocated_and_matches_an_explicit_equity_snapshot(monkeypatch, capsys, shareable) -> None:
    config = Config(
        strategy={"core": {"CORE": 100}, "satellite": {"STOCK": 50}},
        accounts={
            "broker": {
                "borrower": {
                    "money": 1000,
                    "fixed_assets": {"CORE": 2, "STOCK": Decimal("0.25")},
                    "leverage_amount": 200,
                    "leverage_mode": "min",
                    "futures": {"MICRO": 1},
                },
                "other": {"money": 300, "fixed_assets": {"CORE": 2}},
            }
        },
        instruments={"futures": {"MICRO": {"quote": "MICRO=F", "multiplier": 2, "target": "CORE"}}},
    )
    market = {"CORE": quote("100", "ETF"), "STOCK": quote("40"), "MICRO=F": quote("100", "FUTURE")}

    def fetch(tickers):
        assert tickers == set(market)
        return market.copy()

    monkeypatch.setattr(portfolio_allocator, "fetch_market_data", fetch)
    portfolio_allocator.run(config, shareable=shareable)
    original = capsys.readouterr().out
    data = config.model_dump()
    for account in data["accounts"]["broker"].values():
        value = sum((shares * market[ticker].price for ticker, shares in account["fixed_assets"].items()), Decimal(0))
        account["fixed_assets"]["CASH"] = account.pop("money") - value

    portfolio_allocator.run(Config.model_validate(data), shareable=shareable)

    assert capsys.readouterr().out == original
    assert "| CASH |" not in original
    if not shareable:
        assert "| STOCK | STOCK | $40.00 | 21.250 |" in original


@pytest.mark.parametrize("cash", ["0", "-20", "50.123456"])
def test_negative_or_positive_cash_preserves_existing_debt_and_equity_without_money(monkeypatch, capsys, cash) -> None:
    account = {"money": Decimal(120) + Decimal(cash), "fixed_assets": {"CORE": 12}, "leverage_amount": 50}
    config = Config(
        strategy={"core": {"CORE": 100}, "satellite": {"STOCK": 0}},
        accounts={"broker": {"account": account}},
    )
    market = {"CORE": quote("10", "ETF"), "STOCK": quote("10")}
    monkeypatch.setattr(portfolio_allocator, "fetch_market_data", lambda tickers: market.copy())
    portfolio_allocator.run(config)
    original = capsys.readouterr().out
    account.pop("money")
    account["fixed_assets"]["CASH"] = Decimal(cash)

    portfolio_allocator.run(
        Config(strategy=config.strategy, accounts={"broker": {"account": account}}, instruments=config.instruments)
    )

    assert capsys.readouterr().out == original


def test_main_passes_shareable_to_report(monkeypatch) -> None:
    config = object()
    received: list[tuple[object, bool]] = []
    monkeypatch.setattr(portfolio_allocator, "load_config", lambda path: config)
    monkeypatch.setattr(portfolio_allocator, "run", lambda value, *, shareable: received.append((value, shareable)))

    exit_code = portfolio_allocator.main(["--shareable", "config.toml"])

    assert exit_code == 0
    assert received == [(config, True)]


def test_run_treats_configured_core_assets_as_etfs_when_yahoo_disagrees(monkeypatch, capsys) -> None:
    config = Config(
        strategy={"core": {"UNKNOWN": 100}, "satellite": {"TARGET": 50}},
        accounts={"broker": {"account": {"money": 1000}}},
    )
    market = {
        "TARGET": quote("100"),
        "UNKNOWN": quote("50", quote_type="UNKNOWN"),
    }
    monkeypatch.setattr(portfolio_allocator, "fetch_market_data", lambda tickers: market)

    portfolio_allocator.run(config)

    captured = capsys.readouterr()
    assert "Yahoo did not classify configured ETF assets as ETFs: UNKNOWN" in captured.err
    account_report = captured.out.split("## Broker · Account\n", maxsplit=1)[1]
    etf_section, equity_section = account_report.split("### Equities", maxsplit=1)
    assert "UNKNOWN" in etf_section
    assert "UNKNOWN" not in equity_section


def test_run_uses_config_account_order_for_risk_priority(monkeypatch, capsys) -> None:
    config = Config(
        strategy={"core": {"CORE": 100}, "satellite": {"STOCK": 50}},
        accounts={
            "broker": {
                "preferred": {"money": 100},
                "later": {"money": 100},
            }
        },
    )
    market = {
        "CORE": quote("100", "ETF"),
        "STOCK": quote("100"),
    }
    monkeypatch.setattr(portfolio_allocator, "fetch_market_data", lambda tickers: market)

    portfolio_allocator.run(config)

    report = capsys.readouterr().out
    account_reports = report.split("## Broker · Preferred\n", maxsplit=1)[1]
    preferred, later = account_reports.split("## Broker · Later\n", maxsplit=1)
    assert "STOCK" in preferred
    assert "CORE" not in preferred
    assert "CORE" in later
    assert "STOCK" not in later


def test_run_calculates_account_leverage_from_total_portfolio_equity(monkeypatch, capsys) -> None:
    config = Config(
        strategy={"core": {"CORE": 100}, "satellite": {"STOCK": 10}},
        accounts={
            "broker": {
                "leveraged": {"money": 100, "leverage_rate": 10},
                "other": {"money": 900},
            }
        },
    )
    market = {
        "CORE": quote("100", "ETF"),
        "STOCK": quote("10"),
    }
    monkeypatch.setattr(portfolio_allocator, "fetch_market_data", lambda tickers: market)

    portfolio_allocator.run(config)

    report = capsys.readouterr().out
    assert "| STOCK | STOCK | $10.00 | 11 |" in report
    assert "**Leverage maximum:** 10% ($100.00)" in report
    assert "**Borrowed:** $10.00" in report
    assert "**Cash:** -$10.00" in report
    assert "**Equity:** $1,000.00" in report


def test_run_counts_existing_substitutes_but_only_buys_the_target(monkeypatch, capsys) -> None:
    config = Config(
        strategy={"core": {"NEW": 50, "OTHER": 50}, "satellite": {"STOCK": 0}},
        accounts={
            "broker": {
                "account": {
                    "money": 1001,
                    "fixed_assets": {"OLD": 4, "STOCK": 1},
                }
            }
        },
        instruments={"substitutions": {"OLD": "NEW"}},
    )
    market = {
        "NEW": quote("100", "ETF"),
        "OLD": quote("100", "ETF"),
        "OTHER": quote("100", "ETF"),
        "STOCK": quote("1"),
    }
    monkeypatch.setattr(portfolio_allocator, "fetch_market_data", lambda tickers: market)

    portfolio_allocator.run(config)

    report = capsys.readouterr().out
    assert "| OLD | OLD | $100.00 | 4 |" in report
    assert "| NEW | NEW | $100.00 | 1 |" in report
    assert "| OTHER | OTHER | $100.00 | 5 |" in report


def test_run_counts_a_substitute_toward_a_satellite_target(monkeypatch, capsys) -> None:
    config = Config(
        strategy={"core": {"CORE": 100}, "satellite": {"NEW": 50}},
        accounts={
            "broker": {
                "account": {
                    "money": 1000,
                    "fixed_assets": {"OLD": 4},
                }
            }
        },
        instruments={"substitutions": {"OLD": "NEW"}},
    )
    market = {
        "CORE": quote("100", "ETF"),
        "NEW": quote("100", "ETF"),
        "OLD": quote("100", "ETF"),
    }
    monkeypatch.setattr(portfolio_allocator, "fetch_market_data", lambda tickers: market)

    portfolio_allocator.run(config)

    report = capsys.readouterr().out
    assert "| OLD | OLD | $100.00 | 4 |" in report
    assert "| NEW | NEW | $100.00 | 1 |" in report
    assert "| CORE | CORE | $100.00 | 5 |" in report


def test_run_treats_substitution_sources_as_configured_etfs(monkeypatch, capsys) -> None:
    config = Config(
        strategy={"core": {"CORE": 100}, "satellite": {"STOCK": 0}},
        accounts={"broker": {"account": {"fixed_assets": {"OLD": 1, "STOCK": 1}}}},
        instruments={"substitutions": {"OLD": "CORE"}},
    )
    market = {
        "CORE": quote("100", "ETF"),
        "OLD": quote("100", "EQUITY"),
        "STOCK": quote("1", "ETF"),
    }
    monkeypatch.setattr(portfolio_allocator, "fetch_market_data", lambda tickers: market)

    portfolio_allocator.run(config)

    captured = capsys.readouterr()
    assert "configured ETF assets as ETFs: OLD" in captured.err
    assert "### ETFs" in captured.out
    assert "### Equities" not in captured.out


@pytest.mark.parametrize("leverage", [{"leverage_amount": 20}, {"leverage_rate": 20}])
def test_minimum_mode_runs_end_to_end_and_shareable_hides_amounts(monkeypatch, capsys, leverage) -> None:
    config = Config(
        strategy={"core": {"CORE": 100}, "satellite": {"UNUSED": 0}},
        accounts={
            "private_broker": {
                "private_account": {
                    "money": 100,
                    "leverage_mode": "min",
                    **leverage,
                }
            }
        },
    )
    market = {"CORE": quote("70", "ETF"), "UNUSED": quote("70")}
    monkeypatch.setattr(portfolio_allocator, "fetch_market_data", lambda tickers: market)
    portfolio_allocator.run(config)
    full = capsys.readouterr().out
    assert "**Leverage minimum:**" in full
    assert "**Borrowed:** $40.00" in full
    assert "| CORE | CORE | $70.00 | 1 | $70.00 |" in full
    assert "| UNUSED | UNUSED | $70.00 | 1 | $70.00 |" in full
    portfolio_allocator.run(config, shareable=True)
    shareable = capsys.readouterr().out
    assert "minimum / 40.00% used" in shareable
    for private in ("Private Broker", "Private Account", "$20.00", "$40.00", "| Shares |", "| Value |"):
        assert private not in shareable


def test_infeasible_minimum_returns_domain_failure_without_markdown(monkeypatch, capsys) -> None:
    config = Config(
        strategy={"core": {"CORE": 100}, "satellite": {"UNUSED": 0}},
        accounts={
            "broker": {
                "account": {
                    "money": 100,
                    "leverage_amount": 20,
                    "leverage_mode": "min",
                    "blocked_assets": ["CORE", "UNUSED"],
                    "fixed_assets": {"UNUSED": 1},
                }
            }
        },
    )
    monkeypatch.setattr(portfolio_allocator, "load_config", lambda path: config)
    monkeypatch.setattr(
        portfolio_allocator, "fetch_market_data", lambda tickers: {"CORE": quote("10", "ETF"), "UNUSED": quote("10")}
    )
    assert portfolio_allocator.main(["unused.toml"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "Cannot satisfy minimum borrowing" in captured.err


def test_borrowing_cannot_create_portfolio_equity(monkeypatch, capsys) -> None:
    config = Config(
        strategy={"core": {"CORE": 100}, "satellite": {"UNUSED": 0}},
        accounts={"broker": {"account": {"money": 0, "leverage_amount": 20, "leverage_mode": "min"}}},
    )
    monkeypatch.setattr(portfolio_allocator, "load_config", lambda path: config)
    monkeypatch.setattr(portfolio_allocator, "fetch_market_data", lambda tickers: {"CORE": quote("10", "ETF")})
    assert portfolio_allocator.main(["unused.toml"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "base equity must be greater than zero" in captured.err


@pytest.mark.parametrize("mode", ["max", "min"])
@pytest.mark.parametrize("leverage", [{"leverage_amount": 20}, {"leverage_rate": 10}])
@pytest.mark.parametrize("cash_input", [False, True])
def test_existing_debt_above_target_keeps_account_and_reports_actual_leverage(
    monkeypatch, capsys, mode, leverage, cash_input
) -> None:
    borrower = {"fixed_assets": {"CORE": 14, "STOCK": 1}, "leverage_mode": mode, **leverage}
    if cash_input:
        borrower["fixed_assets"]["CASH"] = -50
    else:
        borrower["money"] = 100
    config = Config(
        strategy={"core": {"CORE": 50, "OTHER": 50}, "satellite": {"STOCK": 50}},
        accounts={"private_broker": {"private_account": borrower, "funded_account": {"money": 100}}},
    )
    market = {"CORE": quote("10", "ETF"), "OTHER": quote("10", "ETF"), "STOCK": quote("10")}
    monkeypatch.setattr(portfolio_allocator, "fetch_market_data", lambda tickers: market.copy())
    snapshots = []
    original_print_report = portfolio_allocator.print_report

    def render(states, *args, **kwargs):
        snapshots.append([(state.holdings.copy(), state.free_cash, state.base_money) for state in states])
        original_print_report(states, *args, **kwargs)

    monkeypatch.setattr(portfolio_allocator, "print_report", render)
    portfolio_allocator.run(config)
    full = capsys.readouterr()

    assert full.err == ""
    assert snapshots[-1] == [({"CORE": 14, "STOCK": 1}, -50, 100), ({"OTHER": 10}, 0, 100)]
    assert "| Borrowing / equity | $50.00 | 25.00% |" in full.out
    assert "| Borrowing / equity | $50.00 | 50.00% |" in full.out
    assert "| Exposure / equity | $250.00 | 125.00% |" in full.out
    label = "minimum" if mode == "min" else "maximum"
    budget = "10% ($20.00)" if "leverage_rate" in leverage else "$20.00"
    assert f"**Leverage {label}:** {budget} · **Borrowed:** $50.00" in full.out

    portfolio_allocator.run(config, shareable=True)
    public = capsys.readouterr()

    assert public.err == ""
    assert snapshots[-1] == snapshots[0]
    assert f"{label} / 25.00% used" in public.out
    assert "| Borrowing / equity | 25.00% |" in public.out
    assert "| Exposure / equity | 125.00% |" in public.out
    for private in ("Private Broker", "Private Account", "Funded Account", "**Borrowed:**", "| Shares |", "| Value |"):
        assert private not in public.out


@pytest.mark.parametrize("threshold, expected_shares, expected_debt", [(50, 14, 50), (10, 11, 20)])
def test_existing_debt_is_not_added_to_equity_or_borrowed_twice(
    monkeypatch, capsys, threshold, expected_shares, expected_debt
) -> None:
    config = Config(
        strategy={"core": {"CORE": 100}, "satellite": {"UNUSED": 0}},
        accounts={
            "broker": {
                "account": {
                    "money": 100,
                    "fixed_assets": {"CORE": 11, "UNUSED": 1},
                    "leverage_amount": threshold,
                    "leverage_mode": "min",
                }
            }
        },
    )
    monkeypatch.setattr(
        portfolio_allocator, "fetch_market_data", lambda tickers: {"CORE": quote("10", "ETF"), "UNUSED": quote("10")}
    )
    portfolio_allocator.run(config)
    full = capsys.readouterr().out
    assert "**Equity:** $100.00" in full
    assert f"**Borrowed:** ${expected_debt}.00" in full
    assert f"| CORE | CORE | $10.00 | {expected_shares} |" in full
    portfolio_allocator.run(config, shareable=True)
    public = capsys.readouterr().out
    assert f"minimum / {expected_debt}.00% used" in public
    assert "**Borrowed:**" not in public
