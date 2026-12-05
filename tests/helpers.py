# Copyright Ohyyp 2026
# SPDX-License-Identifier: GPL-3.0-or-later

import json
from decimal import Decimal
from pathlib import Path

import portfolio_allocator
from allocation import AccountState
from configuration import AccountConfig, Config
from market_data import MarketQuote

FORBIDDEN_SHAREABLE_KEYS = frozenset(
    {"shares", "quantity", "contracts", "accountvalue", "notional", "equity", "broker", "account"}
)


def quote(price: object, quote_type: str | None = "EQUITY", **kwargs: object) -> MarketQuote:
    for key in ("expense_ratio", "market_cap", "year_change", "all_time_high", "ytd_high"):
        if key in kwargs and kwargs[key] is not None:
            kwargs[key] = Decimal(str(kwargs[key]))
    return MarketQuote(price=Decimal(str(price)), quote_type=quote_type, **kwargs)


def make_state(
    name: str = "account",
    broker: str = "broker",
    market: dict[str, MarketQuote] | None = None,
    futures=None,
    **kwargs: object,
) -> AccountState:
    return AccountState(name, broker, AccountConfig(**kwargs), market or {}, futures)


def make_states(
    accounts: dict[str, dict[str, object]],
    market: dict[str, MarketQuote] | None = None,
    *,
    broker: str = "broker",
    futures=None,
) -> list[AccountState]:
    return [make_state(name, broker, market, futures, **cfg) for name, cfg in accounts.items()]


def make_config(
    accounts: dict[str, dict[str, object]] | None = None,
    *,
    brokers: dict[str, dict[str, dict[str, object]]] | None = None,
    core: dict[str, int] | None = None,
    satellite: dict[str, int] | None = None,
    equity_lot_size: int | None = None,
    substitutions: dict[str, str] | None = None,
    futures: dict[str, dict[str, object]] | None = None,
) -> Config:
    strategy: dict[str, object] = {"core": core or {"CORE": 100}, "satellite": satellite or {"STOCK": 0}}
    if equity_lot_size is not None:
        strategy["equity_lot_size"] = equity_lot_size
    instruments: dict[str, object] = {}
    if substitutions:
        instruments["substitutions"] = substitutions
    if futures:
        instruments["futures"] = futures
    return Config(
        strategy=strategy,
        accounts=brokers if brokers is not None else {"broker": accounts or {"account": {"money": 100}}},
        instruments=instruments,
    )


def states_from_config(config: Config, market: dict[str, MarketQuote]) -> list[AccountState]:
    return [
        AccountState(name, broker, acct, market, config.instruments.futures)
        for broker, name, acct in config.iter_accounts()
    ]


def run_allocator(
    monkeypatch,
    capsys,
    config: Config,
    market: dict[str, MarketQuote],
    *,
    shareable: bool = False,
    current: bool = False,
) -> tuple[str, str]:
    monkeypatch.setattr(portfolio_allocator, "fetch_market_data", lambda tickers: market.copy())
    portfolio_allocator.run(config, shareable=shareable, current=current)
    captured = capsys.readouterr()
    return captured.out, captured.err


def assert_no_forbidden_keys(node: object) -> None:
    if isinstance(node, dict):
        for key, value in node.items():
            assert key.lower() not in FORBIDDEN_SHAREABLE_KEYS
            assert_no_forbidden_keys(value)
    elif isinstance(node, list):
        for item in node:
            assert_no_forbidden_keys(item)


def har_entry(url: str, payload: object, *, headers: list[dict[str, str]] | None = None) -> dict[str, object]:
    return {
        "request": {"method": "GET", "url": url, "headers": headers or []},
        "response": {"status": 200, "content": {"mimeType": "application/json", "text": json.dumps(payload)}},
    }


def write_har(path: Path, entries: list[dict[str, object]], *, truncate_tail: bool = False) -> Path:
    text = json.dumps({"log": {"version": "1.2", "entries": entries}})
    if truncate_tail:
        text = text[:-2] + ', {"request": {"method": "GET", "url": "https://api.robinhood.com/unfinis'
    path.write_text(text, encoding="utf-8")
    return path
