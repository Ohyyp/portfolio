# Copyright Ohyyp 2026
# SPDX-License-Identifier: GPL-3.0-or-later

from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace

import pandas as pd
import pytest

import market_data
from market_data import MarketDataError, MarketQuote, fetch_market_data, fetch_price_highs


def quote(price: str, quote_type: str | None = "EQUITY") -> MarketQuote:
    return MarketQuote(price=Decimal(price), quote_type=quote_type)


def test_futures_skip_stock_and_fund_metadata(monkeypatch):
    class FastInfo:
        def get(self, key):
            assert key in {"lastPrice", "quoteType"}
            return {"lastPrice": 6000, "quoteType": "FUTURE"}[key]

    history_calls = []
    instrument = SimpleNamespace(
        fast_info=FastInfo(),
        history_metadata={"shortName": "Micro Future"},
        history=lambda **kwargs: history_calls.append(kwargs),
    )
    monkeypatch.setattr(market_data.yf, "Ticker", lambda ticker: instrument)
    result = fetch_market_data({"MICRO=F"})["MICRO=F"]
    assert result.price == 6000
    assert result.quote_type == "FUTURE"
    assert result.market_cap is None
    assert result.year_change is None
    assert result.all_time_high is None
    assert result.ytd_high is None
    assert history_calls == []


def test_price_highs_use_one_adjusted_max_history_daily_high_not_close():
    history = pd.DataFrame(
        {"High": [180, 200, 150, 160], "Close": [100, 100, 100, 100]},
        index=pd.to_datetime(["2024-06-01", "2025-06-01", "2026-01-02", "2026-03-10"]).tz_localize("America/New_York"),
    )
    calls = []

    def fetch(**kwargs):
        calls.append(kwargs)
        return history

    highs = fetch_price_highs(SimpleNamespace(history=fetch), Decimal(120), as_of=datetime(2026, 3, 15, tzinfo=UTC))

    assert highs == (Decimal(200), Decimal(160))
    assert calls == [
        {
            "period": "max",
            "interval": "1d",
            "auto_adjust": True,
            "back_adjust": False,
            "actions": False,
            "prepost": False,
        }
    ]


@pytest.mark.parametrize(
    "close, adjusted_close, price, peak",
    [([100, 95], [95, 95], "95", "95"), ([50, 50], [50, 50], "50", "50")],
    ids=["cash-dividend", "already-split-adjusted"],
)
def test_adjusted_highs_do_not_create_drawdowns_from_distributions_or_double_adjust_splits(
    close, adjusted_close, price, peak
):
    raw = pd.DataFrame(
        {"Open": close, "High": close, "Low": close, "Close": close, "Adj Close": adjusted_close},
        index=pd.to_datetime(["2026-01-02", "2026-02-02"]).tz_localize("UTC"),
    )

    def history(**kwargs):
        assert kwargs["auto_adjust"] is True
        assert kwargs["back_adjust"] is False
        return market_data.yf.utils.auto_adjust(raw)

    highs = fetch_price_highs(SimpleNamespace(history=history), Decimal(price), as_of=datetime(2026, 3, 1, tzinfo=UTC))

    assert highs == (Decimal(peak), Decimal(peak))


def test_latest_quote_does_not_rebase_the_whole_adjusted_history():
    adjusted = pd.DataFrame(
        {"High": [100, 95], "Close": [99, 95]},
        index=pd.to_datetime(["2026-01-02", "2026-02-02"]).tz_localize("UTC"),
    )
    highs = fetch_price_highs(
        SimpleNamespace(history=lambda **kwargs: adjusted), Decimal(97), as_of=datetime(2026, 3, 1, tzinfo=UTC)
    )
    assert highs == (Decimal(100), Decimal(100))


def test_current_price_above_recorded_high_updates_both_peaks():
    history = pd.DataFrame({"High": [100]}, index=pd.to_datetime(["2026-01-02"]).tz_localize("UTC"))
    highs = fetch_price_highs(
        SimpleNamespace(history=lambda **kwargs: history), Decimal(110), as_of=datetime(2026, 3, 1, tzinfo=UTC)
    )
    assert highs == (Decimal(110), Decimal(110))


@pytest.mark.parametrize(
    "as_of, expected_ytd",
    [(datetime(2027, 1, 1, 0, 30, tzinfo=UTC), Decimal(150)), (datetime(2027, 1, 1, 12, tzinfo=UTC), None)],
)
def test_ytd_uses_exchange_year_not_utc_year_and_never_reuses_last_year(as_of, expected_ytd):
    history = pd.DataFrame(
        {"High": [200, 150]},
        index=pd.to_datetime(["2025-12-31", "2026-12-31"]).tz_localize("America/New_York"),
    )
    highs = fetch_price_highs(SimpleNamespace(history=lambda **kwargs: history), Decimal(100), as_of=as_of)
    assert highs == (Decimal(200), expected_ytd)


def test_highs_ignore_invalid_prices_bad_dates_and_future_rows():
    history = pd.DataFrame(
        {"High": [200, float("nan"), float("inf"), 0, -50, 150, 999, 1000]},
        index=pd.to_datetime(
            ["2025-01-02", "2026-01-02", "2026-01-03", "2026-01-04", "2026-01-05", "2026-02-02", "2026-12-31", None]
        ).tz_localize("UTC"),
    )
    highs = fetch_price_highs(
        SimpleNamespace(history=lambda **kwargs: history), Decimal(100), as_of=datetime(2026, 3, 1, tzinfo=UTC)
    )
    assert highs == (Decimal(200), Decimal(150))


@pytest.mark.parametrize(
    "history",
    [
        pd.DataFrame(),
        pd.DataFrame({"Close": [100]}),
        pd.DataFrame({"High": [float("nan")]}, index=pd.to_datetime(["2026-01-02"])),
    ],
)
def test_unavailable_or_invalid_history_leaves_highs_missing(history):
    assert fetch_price_highs(SimpleNamespace(history=lambda **kwargs: history), Decimal(100)) == (None, None)


def test_history_failure_keeps_valid_price_and_other_optional_metadata(monkeypatch):
    def fail(**kwargs):
        raise RuntimeError("history unavailable")

    instrument = SimpleNamespace(
        fast_info={"lastPrice": 100, "quoteType": "EQUITY", "marketCap": 1000, "yearChange": 0.1},
        history=fail,
        history_metadata={"longName": "Example Stock"},
    )
    monkeypatch.setattr(market_data.yf, "Ticker", lambda ticker: instrument)

    result = fetch_market_data({"STOCK"})["STOCK"]

    assert result.price == 100
    assert result.name == "Example Stock"
    assert result.market_cap == 1000
    assert result.year_change == Decimal("0.1")
    assert result.all_time_high is None and result.ytd_high is None


def test_batch_reuses_fast_info_and_history_metadata_for_new_metrics(monkeypatch):
    as_of = datetime(2026, 3, 15, tzinfo=UTC)
    original_fetch = market_data.fetch_price_highs
    monkeypatch.setattr(
        market_data, "fetch_price_highs", lambda instrument, price: original_fetch(instrument, price, as_of=as_of)
    )

    class Instrument:
        def __init__(self):
            self.fast_info_reads = self.history_calls = 0
            self.history_metadata = {}

        @property
        def fast_info(self):
            self.fast_info_reads += 1
            return {"lastPrice": 100, "quoteType": "EQUITY"}

        def history(self, **kwargs):
            self.history_calls += 1
            self.history_metadata = {"longName": "Name From History"}
            return pd.DataFrame({"High": [150]}, index=pd.DatetimeIndex([as_of]))

    instrument = Instrument()
    monkeypatch.setattr(market_data.yf, "Ticker", lambda ticker: instrument)
    result = fetch_market_data({"STOCK"})["STOCK"]
    assert instrument.fast_info_reads == instrument.history_calls == 1
    assert result.name == "Name From History"
    assert result.all_time_high == result.ytd_high == 150


def test_naive_history_uses_utc_calendar_for_ytd():
    history = pd.DataFrame({"High": [200, 150]}, index=pd.to_datetime(["2025-12-31", "2026-01-02"]))
    assert fetch_price_highs(
        SimpleNamespace(history=lambda **kwargs: history), Decimal(100), as_of=datetime(2026, 3, 1, tzinfo=UTC)
    ) == (Decimal(200), Decimal(150))


def test_fetch_market_data_classifies_only_etfs(monkeypatch, capsys) -> None:
    responses = {
        "AAPL": {"lastPrice": 250.5, "quoteType": "EQUITY"},
        "MYSTERY": {"lastPrice": 10.0, "quoteType": None},
        "QQQM": {"lastPrice": 300.25, "quoteType": "etf"},
    }

    class FakeTicker:
        def __init__(self, ticker: str) -> None:
            self.fast_info = responses[ticker]

    monkeypatch.setattr(market_data.yf, "Ticker", FakeTicker)

    quotes = fetch_market_data(set(responses))

    assert quotes == {
        "AAPL": quote("250.5"),
        "MYSTERY": quote("10.0", quote_type=None),
        "QQQM": quote("300.25", quote_type="ETF"),
    }
    assert "MYSTERY has an unknown quote type" in capsys.readouterr().err


def test_quote_type_failure_keeps_price_and_falls_back_to_stock(monkeypatch, capsys) -> None:
    class FailingQuoteTypeInfo:
        def get(self, key: str):
            if key == "lastPrice":
                return 123.45
            raise RuntimeError("quote type unavailable")

    class FakeTicker:
        fast_info = FailingQuoteTypeInfo()

        def __init__(self, ticker: str) -> None:
            self.ticker = ticker

    monkeypatch.setattr(market_data.yf, "Ticker", FakeTicker)

    quotes = fetch_market_data({"TEST"})

    assert quotes == {"TEST": quote("123.45", quote_type=None)}
    assert "treating as stock" in capsys.readouterr().err


def test_fetch_market_data_includes_optional_stock_and_etf_details(monkeypatch) -> None:
    class FakeIndexer:
        def __getitem__(self, key):
            assert key == ("Annual Report Expense Ratio", "QQQM")
            return 0.0015

    class FakeOperations:
        at = FakeIndexer()

    class FakeFundData:
        def __init__(self) -> None:
            self.fund_overview = {"categoryName": "Large Growth"}
            self.fund_operations = FakeOperations()

    class FakeTicker:
        def __init__(self, ticker: str) -> None:
            self.ticker = ticker
            self.fast_info = {
                "lastPrice": 100,
                "marketCap": 1_250_000_000_000,
                "quoteType": "ETF" if ticker == "QQQM" else "EQUITY",
                "yearChange": 0.125,
            }
            self.history_metadata = {"longName": f"{ticker} Name"}
            self.funds_data = FakeFundData()

    monkeypatch.setattr(market_data.yf, "Ticker", FakeTicker)

    quotes = fetch_market_data({"AAPL", "QQQM"})

    assert quotes["AAPL"] == MarketQuote(
        price=Decimal("100"),
        quote_type="EQUITY",
        name="AAPL Name",
        market_cap=Decimal("1250000000000"),
        year_change=Decimal("0.125"),
    )
    assert quotes["QQQM"] == MarketQuote(
        price=Decimal("100"),
        quote_type="ETF",
        name="QQQM Name",
        expense_ratio=Decimal("0.0015"),
        category="Large Growth",
    )


def test_invalid_optional_name_metadata_does_not_discard_price(monkeypatch) -> None:
    class FakeTicker:
        def __init__(self, ticker: str) -> None:
            self.ticker = ticker
            self.fast_info = {"lastPrice": 100, "quoteType": "EQUITY"}
            self.history_metadata = None

    monkeypatch.setattr(market_data.yf, "Ticker", FakeTicker)

    assert fetch_market_data({"TEST"}) == {"TEST": quote("100")}


@pytest.mark.parametrize("price", [None, 0, -1, float("nan")])
def test_fetch_market_data_rejects_invalid_prices(monkeypatch, price) -> None:
    class FakeTicker:
        def __init__(self, ticker: str) -> None:
            self.fast_info = {"lastPrice": price, "quoteType": "EQUITY"}

    monkeypatch.setattr(market_data.yf, "Ticker", FakeTicker)

    with pytest.raises(MarketDataError, match="Unable to fetch required market prices"):
        fetch_market_data({"TEST"})


def test_fetch_market_data_does_not_hide_unexpected_errors(monkeypatch) -> None:
    def fail(ticker: str):
        raise RuntimeError("programming error")

    monkeypatch.setattr(market_data, "fetch_ticker_quote", fail)

    with pytest.raises(RuntimeError, match="programming error"):
        fetch_market_data({"TEST"})


def test_fetch_market_data_caps_explicit_worker_requests_at_eight(monkeypatch) -> None:
    executor_type = market_data.ThreadPoolExecutor
    worker_counts = []

    def create_executor(*, max_workers):
        worker_counts.append(max_workers)
        return executor_type(max_workers=max_workers)

    monkeypatch.setattr(market_data, "ThreadPoolExecutor", create_executor)
    monkeypatch.setattr(market_data, "fetch_ticker_result", lambda ticker: (quote("100"), None))
    tickers = {f"TEST{index}" for index in range(12)}

    quotes = fetch_market_data(tickers, max_workers=32)

    assert worker_counts == [8]
    assert set(quotes) == tickers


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
