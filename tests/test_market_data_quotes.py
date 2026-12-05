# Copyright Ohyyp 2026
# SPDX-License-Identifier: GPL-3.0-or-later

from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace

import pandas as pd
import pytest
from helpers import quote

import market_data
from market_data import MarketDataError, MarketQuote, fetch_market_data


def test_futures_skip_stock_and_fund_metadata(monkeypatch):
    fut = SimpleNamespace(
        fast_info={"lastPrice": 6000, "quoteType": "FUTURE"},
        history_metadata={"shortName": "Micro"},
        history=lambda **kw: (_ for _ in ()).throw(AssertionError("no history")),
    )
    monkeypatch.setattr(market_data.yf, "Ticker", lambda ticker: fut)
    r_fut = fetch_market_data({"MICRO=F"})["MICRO=F"]
    assert r_fut.price == 6000 and r_fut.quote_type == "FUTURE"
    assert all(v is None for v in (r_fut.market_cap, r_fut.year_change, r_fut.all_time_high, r_fut.ytd_high))


def test_fetch_market_data_classifies_only_etfs(monkeypatch, capsys) -> None:
    responses = {
        "AAPL": {"lastPrice": 250.5, "quoteType": "EQUITY"},
        "MYSTERY": {"lastPrice": 10.0, "quoteType": None},
        "QQQM": {"lastPrice": 300.25, "quoteType": "etf"},
    }
    monkeypatch.setattr(market_data.yf, "Ticker", lambda t: SimpleNamespace(fast_info=responses[t]))
    assert fetch_market_data(set(responses)) == {
        "AAPL": quote("250.5"),
        "MYSTERY": quote("10.0", None),
        "QQQM": quote("300.25", "ETF"),
    }
    assert "MYSTERY has an unknown quote type" in capsys.readouterr().err


def test_quote_type_failure_keeps_price_and_falls_back_to_stock(monkeypatch, capsys) -> None:
    class FailingQuoteTypeInfo:
        def get(self, key: str):
            if key == "lastPrice":
                return 123.45
            raise RuntimeError("quote type unavailable")

    monkeypatch.setattr(market_data.yf, "Ticker", lambda t: SimpleNamespace(fast_info=FailingQuoteTypeInfo()))
    assert fetch_market_data({"TEST"}) == {"TEST": quote("123.45", None)}
    assert "treating as stock" in capsys.readouterr().err


def test_invalid_optional_name_metadata_does_not_discard_price(monkeypatch) -> None:
    monkeypatch.setattr(
        market_data.yf,
        "Ticker",
        lambda t: SimpleNamespace(fast_info={"lastPrice": 100, "quoteType": "EQUITY"}, history_metadata=None),
    )
    assert fetch_market_data({"TEST"}) == {"TEST": quote(100)}


def test_fetch_market_data_includes_optional_stock_and_etf_details(monkeypatch) -> None:
    fund_data = SimpleNamespace(
        fund_overview={"categoryName": "Large Growth"},
        fund_operations=SimpleNamespace(at={("Annual Report Expense Ratio", "QQQM"): 0.0015}),
    )
    monkeypatch.setattr(
        market_data.yf,
        "Ticker",
        lambda ticker: SimpleNamespace(
            fast_info={
                "lastPrice": 100,
                "marketCap": 1_250_000_000_000,
                "quoteType": "ETF" if ticker == "QQQM" else "EQUITY",
                "yearChange": 0.125,
            },
            history_metadata={"longName": f"{ticker} Name"},
            funds_data=fund_data,
        ),
    )
    quotes = fetch_market_data({"AAPL", "QQQM"})
    assert quotes["AAPL"] == MarketQuote(
        price=Decimal(100),
        quote_type="EQUITY",
        name="AAPL Name",
        market_cap=Decimal("1250000000000"),
        year_change=Decimal("0.125"),
    )
    assert quotes["QQQM"] == MarketQuote(
        price=Decimal(100),
        quote_type="ETF",
        name="QQQM Name",
        expense_ratio=Decimal("0.0015"),
        category="Large Growth",
        year_change=Decimal("0.125"),
    )


@pytest.mark.parametrize("price", [None, 0, -1, float("nan")])
def test_fetch_market_data_rejects_invalid_prices(monkeypatch, price) -> None:
    monkeypatch.setattr(
        market_data.yf, "Ticker", lambda t: SimpleNamespace(fast_info={"lastPrice": price, "quoteType": "EQUITY"})
    )
    with pytest.raises(MarketDataError, match="Unable to fetch required market prices"):
        fetch_market_data({"TEST"})


def test_fetch_market_data_does_not_hide_unexpected_errors(monkeypatch) -> None:
    monkeypatch.setattr(
        market_data, "fetch_ticker_quote", lambda t: (_ for _ in ()).throw(RuntimeError("programming error"))
    )
    with pytest.raises(RuntimeError, match="programming error"):
        fetch_market_data({"TEST"})


def test_fetch_market_data_caps_explicit_worker_requests_at_eight(monkeypatch) -> None:
    executor_type, worker_counts = market_data.ThreadPoolExecutor, []
    monkeypatch.setattr(
        market_data,
        "ThreadPoolExecutor",
        lambda *, max_workers: (worker_counts.append(max_workers), executor_type(max_workers=max_workers))[1],
    )
    monkeypatch.setattr(market_data, "fetch_ticker_result", lambda t: (quote(100), None))
    tickers = {f"TEST{i}" for i in range(12)}
    assert set(fetch_market_data(tickers, max_workers=32)) == tickers and worker_counts == [8]


@pytest.mark.parametrize("failed_field", ["category", "expense_ratio"])
def test_optional_etf_fields_fail_independently(failed_field) -> None:
    class FundData:
        @property
        def fund_overview(self):
            if failed_field == "category":
                raise RuntimeError("category unavailable")
            return {"categoryName": "Large Growth"}

        @property
        def fund_operations(self):
            if failed_field == "expense_ratio":
                raise RuntimeError("expense ratio unavailable")
            return SimpleNamespace(at={("Annual Report Expense Ratio", "FUND"): Decimal("0.001")})

    expense_ratio, category = market_data.fetch_etf_details(SimpleNamespace(funds_data=FundData()), "FUND")
    assert expense_ratio == (None if failed_field == "expense_ratio" else Decimal("0.001"))
    assert category == (None if failed_field == "category" else "Large Growth")


@pytest.mark.parametrize(
    "info, expected",
    [
        ({"regularMarketTime": 1000, "postMarketTime": 2000, "postMarketPrice": 105.5}, Decimal("105.5")),
        (
            {
                "regularMarketTime": 1000,
                "postMarketTime": 2000,
                "postMarketPrice": 105.5,
                "preMarketTime": 3000,
                "preMarketPrice": 108.25,
            },
            Decimal("108.25"),
        ),
        ({"regularMarketTime": 3000, "postMarketTime": 2000, "postMarketPrice": 105.5}, Decimal(100)),
        (
            {
                "regularMarketTime": 1000,
                "preMarketTime": 2000,
                "preMarketPrice": 0,
                "postMarketTime": 2000,
                "postMarketPrice": float("nan"),
            },
            Decimal(100),
        ),
        ({"postMarketTime": 2000, "postMarketPrice": 105.5}, Decimal(100)),
    ],
)
def test_realtime_price_prefers_newest_valid_extended_hours_quote(info, expected, monkeypatch) -> None:
    as_of = datetime(2026, 12, 2, tzinfo=UTC)
    orig = market_data.fetch_price_highs
    monkeypatch.setattr(market_data, "fetch_price_highs", lambda inst, price: orig(inst, price, as_of=as_of))
    monkeypatch.setattr(
        market_data.yf,
        "Ticker",
        lambda t: SimpleNamespace(
            fast_info={"lastPrice": 100, "quoteType": "EQUITY"},
            info=info,
            history=lambda **kw: pd.DataFrame({"High": [102]}, index=pd.DatetimeIndex([as_of])),
        ),
    )
    result = fetch_market_data({"STOCK"})["STOCK"]
    assert (
        result.price == expected
        and result.all_time_high == max(Decimal(102), expected)
        and result.ytd_high == max(Decimal(102), expected)
    )


def test_realtime_price_falls_back_cleanly_and_skips_futures_and_crypto(monkeypatch) -> None:
    class Guarded:
        def __init__(self, quote_type: str | None) -> None:
            self.fast_info = {"lastPrice": 50 if quote_type == "ETF" else 200, "quoteType": quote_type}
            self.info_reads = 0

        @property
        def info(self):
            self.info_reads += 1
            if self.fast_info["quoteType"] == "ETF":
                raise RuntimeError("info unavailable")
            raise AssertionError("info should not be queried for futures or crypto")

    future_inst, crypto_inst = Guarded("FUTURE"), Guarded("CRYPTOCURRENCY")
    instruments = {"FUND": Guarded("ETF"), "MES=F": future_inst, "BTC-USD": crypto_inst}
    monkeypatch.setattr(market_data.yf, "Ticker", lambda ticker: instruments[ticker])
    results = fetch_market_data(set(instruments))
    assert results["FUND"].price == 50 and results["MES=F"].price == 200 and results["BTC-USD"].price == 200
    assert future_inst.info_reads == 0 and crypto_inst.info_reads == 0
