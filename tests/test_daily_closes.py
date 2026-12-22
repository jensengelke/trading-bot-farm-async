"""Unit tests for framework.daily_closes."""

import unittest
from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from framework.daily_closes import DailyCloseSeries, closed_daily_series, fetch_daily_closes


def bar(d, close):
    return SimpleNamespace(date=d, close=close)


class TestClosedDailySeries(unittest.TestCase):
    def test_drops_bar_of_today(self):
        bars = [bar(date(2026, 12, 18), 10.0), bar(date(2026, 12, 21), 11.0), bar(date(2026, 12, 22), 12.0)]
        series = closed_daily_series(bars, date(2026, 12, 22))
        self.assertEqual(series.closes, [10.0, 11.0])
        self.assertEqual(series.last_close, 11.0)
        self.assertEqual(series.previous_close, 10.0)

    def test_without_bar_of_today_keeps_all(self):
        bars = [bar(date(2026, 12, 18), 10.0), bar(date(2026, 12, 21), 11.0)]
        series = closed_daily_series(bars, date(2026, 12, 22))
        self.assertEqual(len(series), 2)

    def test_datetime_bar_dates(self):
        bars = [bar(datetime(2026, 12, 21, 0, 0), 11.0), bar(datetime(2026, 12, 22, 0, 0), 12.0)]
        series = closed_daily_series(bars, date(2026, 12, 22))
        self.assertEqual(series.dates, [date(2026, 12, 21)])

    def test_empty_and_short_series(self):
        empty = closed_daily_series([], date(2026, 12, 22))
        self.assertIsNone(empty.last_close)
        self.assertIsNone(empty.previous_close)
        one = DailyCloseSeries([date(2026, 12, 21)], [11.0])
        self.assertEqual(one.last_close, 11.0)
        self.assertIsNone(one.previous_close)


class TestFetchDailyCloses(unittest.IsolatedAsyncioTestCase):
    async def test_requests_daily_bars_and_filters(self):
        ib = MagicMock()
        ib.reqHistoricalDataAsync = AsyncMock(
            return_value=[bar(date(2026, 12, 21), 11.0), bar(date(2026, 12, 22), 12.0)]
        )
        contract = object()
        series = await fetch_daily_closes(ib, contract, date(2026, 12, 22))
        self.assertEqual(series.closes, [11.0])
        kwargs = ib.reqHistoricalDataAsync.await_args.kwargs
        self.assertEqual(kwargs["barSizeSetting"], "1 day")
        self.assertEqual(kwargs["durationStr"], "3 Y")
        self.assertEqual(ib.reqHistoricalDataAsync.await_args.args[0], contract)

    async def test_no_data_gives_empty_series(self):
        ib = MagicMock()
        ib.reqHistoricalDataAsync = AsyncMock(return_value=None)
        series = await fetch_daily_closes(ib, object(), date(2026, 12, 22))
        self.assertEqual(len(series), 0)


if __name__ == "__main__":
    unittest.main()
