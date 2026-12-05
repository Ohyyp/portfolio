# Copyright Ohyyp 2026
# SPDX-License-Identifier: GPL-3.0-or-later

import sys
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation

import yfinance as yf

from configuration import ZERO

MAX_FETCH_WORKERS = 8


class MarketDataError(Exception):
    pass


@dataclass(frozen=True, slots=True)
class MarketQuote:
    price: Decimal
    quote_type: str | None
    name: str | None = None
    expense_ratio: Decimal | None = None
    category: str | None = None
    market_cap: Decimal | None = None
    year_change: Decimal | None = None
    all_time_high: Decimal | None = None
    ytd_high: Decimal | None = None

    @property
    def is_etf(self) -> bool:
        return self.quote_type == "ETF"


def _safe[T](fn: Callable[[], T]) -> T | None:
    try:
        return fn()
    except Exception:
        return None


def parse_optional_decimal(value: object) -> Decimal | None:
    try:
        result = Decimal(str(value))
    except InvalidOperation, ValueError:
        return None
    return result if result.is_finite() else None


def parse_price(ticker: str, value: object) -> Decimal:
    price = parse_optional_decimal(value)
    if price is None:
        raise MarketDataError(f"{ticker} returned an invalid price: {value!r}")
    if price <= ZERO:
        raise MarketDataError(f"{ticker} returned a non-positive price: {value!r}")
    return price


def parse_text(value: object) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def resolve_realtime_price(instrument: yf.Ticker, regular_price: Decimal) -> Decimal:
    info = _safe(lambda: instrument.info)
    if not isinstance(info, Mapping):
        return regular_price
    best_ts = parse_optional_decimal(info.get("regularMarketTime"))
    if best_ts is None:
        return regular_price
    best_price = regular_price
    for price_key, time_key in (("preMarketPrice", "preMarketTime"), ("postMarketPrice", "postMarketTime")):
        ext_price = parse_optional_decimal(info.get(price_key))
        ext_ts = parse_optional_decimal(info.get(time_key))
        if ext_price is not None and ext_price > ZERO and ext_ts is not None and ext_ts > best_ts:
            best_ts = ext_ts
            best_price = ext_price
    return best_price


def fetch_price_highs(
    instrument: yf.Ticker, price: Decimal, *, as_of: datetime | None = None
) -> tuple[Decimal | None, Decimal | None]:
    try:
        history = instrument.history(
            period="max", interval="1d", auto_adjust=True, back_adjust=False, actions=False, prepost=False
        )
        today = (as_of or datetime.now(UTC)).astimezone(history.index.tz or UTC).date()
        all_time_high = ytd_high = ZERO
        for timestamp, raw_high in history["High"].items():
            high = parse_optional_decimal(raw_high)
            if high is None or high <= ZERO or not isinstance(timestamp, datetime) or timestamp != timestamp:
                continue
            day = timestamp.date()
            if day > today:
                continue
            all_time_high = max(all_time_high, high)
            if day.year == today.year:
                ytd_high = max(ytd_high, high)
        return (
            max(all_time_high, price) if all_time_high > ZERO else None,
            max(ytd_high, price) if ytd_high > ZERO else None,
        )
    except Exception:
        return None, None


def fetch_etf_details(instrument: yf.Ticker, ticker: str) -> tuple[Decimal | None, str | None]:
    fund_data = _safe(lambda: instrument.funds_data)
    if fund_data is None:
        return None, None
    category = _safe(lambda: parse_text(fund_data.fund_overview.get("categoryName")))
    expense_ratio = _safe(
        lambda: parse_optional_decimal(fund_data.fund_operations.at["Annual Report Expense Ratio", ticker])
    )
    return (None if expense_ratio is not None and expense_ratio < ZERO else expense_ratio), category


def fetch_ticker_quote(ticker: str) -> tuple[MarketQuote, str | None]:
    try:
        instrument = yf.Ticker(ticker)
        fast_info = instrument.fast_info
        price = parse_price(ticker, fast_info.get("lastPrice"))
    except MarketDataError:
        raise
    except Exception as error:
        raise MarketDataError(f"{ticker} price request failed: {error}") from error

    warning = None
    try:
        raw_quote_type = fast_info.get("quoteType")
        quote_type = parse_text(raw_quote_type.upper()) if isinstance(raw_quote_type, str) else None
    except Exception as error:
        quote_type = None
        warning = f"{ticker} quote type request failed: {error}; treating as stock."

    if quote_type in {None, "UNKNOWN"} and warning is None:
        warning = f"{ticker} has an unknown quote type; treating as stock."

    if quote_type not in {"FUTURE", "CRYPTOCURRENCY"}:
        price = resolve_realtime_price(instrument, price)
    all_time_high, ytd_high = (None, None) if quote_type == "FUTURE" else fetch_price_highs(instrument, price)
    name = _safe(
        lambda: (
            parse_text(instrument.history_metadata.get("longName"))
            or parse_text(instrument.history_metadata.get("shortName"))
        )
    )
    expense_ratio = category = market_cap = year_change = None
    if quote_type == "ETF":
        expense_ratio, category = fetch_etf_details(instrument, ticker)
    elif quote_type not in {"FUTURE", "CRYPTOCURRENCY"}:
        market_cap = _safe(lambda: parse_optional_decimal(fast_info.get("marketCap")))
        if market_cap is not None and market_cap <= ZERO:
            market_cap = None
    if quote_type != "FUTURE":
        year_change = _safe(lambda: parse_optional_decimal(fast_info.get("yearChange")))

    return (
        MarketQuote(
            price=price,
            quote_type=quote_type,
            name=name,
            expense_ratio=expense_ratio,
            category=category,
            market_cap=market_cap,
            year_change=year_change,
            all_time_high=all_time_high,
            ytd_high=ytd_high,
        ),
        warning,
    )


def fetch_ticker_result(ticker: str) -> tuple[MarketQuote | None, str | None]:
    try:
        return fetch_ticker_quote(ticker)
    except MarketDataError as error:
        return None, str(error)


def fetch_market_data(tickers: set[str], max_workers: int = MAX_FETCH_WORKERS) -> dict[str, MarketQuote]:
    symbols = sorted(tickers)
    if not symbols:
        return {}
    if max_workers < 1:
        raise ValueError("max_workers must be positive")

    print(f"Fetching market data for: {', '.join(symbols)}...", file=sys.stderr)
    results: dict[str, MarketQuote] = {}
    errors: list[str] = []
    with ThreadPoolExecutor(max_workers=min(max_workers, MAX_FETCH_WORKERS, len(symbols))) as executor:
        for ticker, (quote, message) in zip(symbols, executor.map(fetch_ticker_result, symbols), strict=True):
            if quote is None:
                errors.append(message or f"{ticker} market data request failed")
                continue
            results[ticker] = quote
            if message is not None:
                print(f"Warning: {message}", file=sys.stderr)

    if errors:
        raise MarketDataError(f"Unable to fetch required market prices: {'; '.join(errors)}")
    return results
