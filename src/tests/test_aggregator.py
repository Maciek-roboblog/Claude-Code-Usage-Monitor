"""Tests for data aggregator module."""

from datetime import datetime, timezone
from pathlib import Path
from typing import List
from unittest.mock import Mock, patch

import pytest

from claude_monitor.core.models import UsageEntry
from claude_monitor.data.aggregator import (
    AggregatedPeriod,
    AggregatedStats,
    UsageAggregator,
)
from claude_monitor.data.warehouse import UsageWarehouse


class TestAggregatedStats:
    """Test cases for AggregatedStats dataclass."""

    def test_init_default_values(self) -> None:
        """Test default initialization of AggregatedStats."""
        stats = AggregatedStats()
        assert stats.input_tokens == 0
        assert stats.output_tokens == 0
        assert stats.cache_creation_tokens == 0
        assert stats.cache_read_tokens == 0
        assert stats.cost == 0.0
        assert stats.count == 0

    def test_add_entry_single(self, sample_usage_entry: UsageEntry) -> None:
        """Test adding a single entry to stats."""
        stats = AggregatedStats()
        stats.add_entry(sample_usage_entry)

        assert stats.input_tokens == 100
        assert stats.output_tokens == 50
        assert stats.cache_creation_tokens == 10
        assert stats.cache_read_tokens == 5
        assert stats.cost == 0.001
        assert stats.count == 1

    def test_add_entry_multiple(self) -> None:
        """Test adding multiple entries to stats."""
        stats = AggregatedStats()

        # Create multiple entries
        entry1 = UsageEntry(
            timestamp=datetime(2024, 1, 1, 12, 0, tzinfo=timezone.utc),
            input_tokens=100,
            output_tokens=50,
            cache_creation_tokens=10,
            cache_read_tokens=5,
            cost_usd=0.001,
            model="claude-3-haiku",
            message_id="msg_1",
            request_id="req_1",
        )

        entry2 = UsageEntry(
            timestamp=datetime(2024, 1, 1, 13, 0, tzinfo=timezone.utc),
            input_tokens=200,
            output_tokens=100,
            cache_creation_tokens=20,
            cache_read_tokens=10,
            cost_usd=0.002,
            model="claude-3-sonnet",
            message_id="msg_2",
            request_id="req_2",
        )

        stats.add_entry(entry1)
        stats.add_entry(entry2)

        assert stats.input_tokens == 300
        assert stats.output_tokens == 150
        assert stats.cache_creation_tokens == 30
        assert stats.cache_read_tokens == 15
        assert stats.cost == 0.003
        assert stats.count == 2

    def test_to_dict(self) -> None:
        """Test converting AggregatedStats to dictionary."""
        stats = AggregatedStats(
            input_tokens=1000,
            output_tokens=500,
            cache_creation_tokens=100,
            cache_read_tokens=50,
            cost=0.05,
            count=10,
        )

        result = stats.to_dict()

        assert result == {
            "input_tokens": 1000,
            "output_tokens": 500,
            "cache_creation_tokens": 100,
            "cache_read_tokens": 50,
            "cost": 0.05,
            "count": 10,
        }


class TestAggregatedPeriod:
    """Test cases for AggregatedPeriod dataclass."""

    def test_init_default_values(self) -> None:
        """Test default initialization of AggregatedPeriod."""
        period = AggregatedPeriod(period_key="2024-01-01")

        assert period.period_key == "2024-01-01"
        assert isinstance(period.stats, AggregatedStats)
        assert period.stats.count == 0
        assert len(period.models_used) == 0
        assert len(period.model_breakdowns) == 0

    def test_add_entry_single(self, sample_usage_entry: UsageEntry) -> None:
        """Test adding a single entry to period."""
        period = AggregatedPeriod(period_key="2024-01-01")
        period.add_entry(sample_usage_entry)

        # Check overall stats
        assert period.stats.input_tokens == 100
        assert period.stats.output_tokens == 50
        assert period.stats.cost == 0.001
        assert period.stats.count == 1

        # Check models tracking
        assert "claude-3-haiku" in period.models_used
        assert len(period.models_used) == 1

        # Check model breakdown
        assert "claude-3-haiku" in period.model_breakdowns
        assert period.model_breakdowns["claude-3-haiku"].input_tokens == 100

    def test_add_entry_multiple_models(self) -> None:
        """Test adding entries with different models."""
        period = AggregatedPeriod(period_key="2024-01-01")

        # Add entries with different models
        entry1 = UsageEntry(
            timestamp=datetime(2024, 1, 1, 12, 0, tzinfo=timezone.utc),
            input_tokens=100,
            output_tokens=50,
            cache_creation_tokens=0,
            cache_read_tokens=0,
            cost_usd=0.001,
            model="claude-3-haiku",
            message_id="msg_1",
            request_id="req_1",
        )

        entry2 = UsageEntry(
            timestamp=datetime(2024, 1, 1, 13, 0, tzinfo=timezone.utc),
            input_tokens=200,
            output_tokens=100,
            cache_creation_tokens=0,
            cache_read_tokens=0,
            cost_usd=0.002,
            model="claude-3-sonnet",
            message_id="msg_2",
            request_id="req_2",
        )

        entry3 = UsageEntry(
            timestamp=datetime(2024, 1, 1, 14, 0, tzinfo=timezone.utc),
            input_tokens=150,
            output_tokens=75,
            cache_creation_tokens=0,
            cache_read_tokens=0,
            cost_usd=0.0015,
            model="claude-3-haiku",
            message_id="msg_3",
            request_id="req_3",
        )

        period.add_entry(entry1)
        period.add_entry(entry2)
        period.add_entry(entry3)

        # Check overall stats
        assert period.stats.input_tokens == 450
        assert period.stats.output_tokens == 225
        assert (
            abs(period.stats.cost - 0.0045) < 0.0000001
        )  # Handle floating point precision
        assert period.stats.count == 3

        # Check models
        assert len(period.models_used) == 2
        assert "claude-3-haiku" in period.models_used
        assert "claude-3-sonnet" in period.models_used

        # Check model breakdowns
        assert period.model_breakdowns["claude-3-haiku"].input_tokens == 250
        assert period.model_breakdowns["claude-3-haiku"].count == 2
        assert period.model_breakdowns["claude-3-sonnet"].input_tokens == 200
        assert period.model_breakdowns["claude-3-sonnet"].count == 1

    def test_add_entry_with_unknown_model(self) -> None:
        """Test adding entry with None or empty model."""
        period = AggregatedPeriod(period_key="2024-01-01")

        entry = UsageEntry(
            timestamp=datetime(2024, 1, 1, 12, 0, tzinfo=timezone.utc),
            input_tokens=100,
            output_tokens=50,
            cache_creation_tokens=0,
            cache_read_tokens=0,
            cost_usd=0.001,
            model=None,
            message_id="msg_1",
            request_id="req_1",
        )

        period.add_entry(entry)

        assert "unknown" in period.models_used
        assert "unknown" in period.model_breakdowns

    def test_to_dict_daily(self) -> None:
        """Test converting AggregatedPeriod to dictionary for daily view."""
        period = AggregatedPeriod(period_key="2024-01-01")
        period.stats = AggregatedStats(
            input_tokens=1000,
            output_tokens=500,
            cache_creation_tokens=100,
            cache_read_tokens=50,
            cost=0.05,
            count=10,
        )
        period.models_used = {"claude-3-haiku", "claude-3-sonnet"}
        period.model_breakdowns["claude-3-haiku"] = AggregatedStats(
            input_tokens=600,
            output_tokens=300,
            cache_creation_tokens=60,
            cache_read_tokens=30,
            cost=0.03,
            count=6,
        )
        period.model_breakdowns["claude-3-sonnet"] = AggregatedStats(
            input_tokens=400,
            output_tokens=200,
            cache_creation_tokens=40,
            cache_read_tokens=20,
            cost=0.02,
            count=4,
        )

        result = period.to_dict("date")

        assert result["date"] == "2024-01-01"
        assert result["input_tokens"] == 1000
        assert result["output_tokens"] == 500
        assert result["cache_creation_tokens"] == 100
        assert result["cache_read_tokens"] == 50
        assert result["total_cost"] == 0.05
        assert result["entries_count"] == 10
        assert set(result["models_used"]) == {"claude-3-haiku", "claude-3-sonnet"}
        assert "claude-3-haiku" in result["model_breakdowns"]
        assert result["model_breakdowns"]["claude-3-haiku"]["input_tokens"] == 600

    def test_to_dict_monthly(self) -> None:
        """Test converting AggregatedPeriod to dictionary for monthly view."""
        period = AggregatedPeriod(period_key="2024-01")
        period.stats = AggregatedStats(
            input_tokens=10000,
            output_tokens=5000,
            cache_creation_tokens=1000,
            cache_read_tokens=500,
            cost=0.5,
            count=100,
        )
        period.models_used = {"claude-3-haiku"}

        result = period.to_dict("month")

        assert result["month"] == "2024-01"
        assert result["input_tokens"] == 10000
        assert result["total_cost"] == 0.5


class TestUsageAggregator:
    """Test cases for UsageAggregator class."""

    @pytest.fixture
    def aggregator(self, tmp_path) -> UsageAggregator:
        """Create a UsageAggregator instance."""
        return UsageAggregator(data_path=str(tmp_path))

    @pytest.fixture
    def sample_entries(self) -> List[UsageEntry]:
        """Create sample usage entries spanning multiple days and months."""
        entries = []

        # January 2024 entries
        for day in [1, 1, 2, 2, 15, 15, 31]:
            for hour in [10, 14]:
                entry = UsageEntry(
                    timestamp=datetime(2024, 1, day, hour, 0, tzinfo=timezone.utc),
                    input_tokens=100,
                    output_tokens=50,
                    cache_creation_tokens=10,
                    cache_read_tokens=5,
                    cost_usd=0.001,
                    model="claude-3-haiku" if hour == 10 else "claude-3-sonnet",
                    message_id=f"msg_{day}_{hour}",
                    request_id=f"req_{day}_{hour}",
                )
                entries.append(entry)

        # February 2024 entries
        for day in [1, 15, 29]:
            entry = UsageEntry(
                timestamp=datetime(2024, 2, day, 12, 0, tzinfo=timezone.utc),
                input_tokens=200,
                output_tokens=100,
                cache_creation_tokens=20,
                cache_read_tokens=10,
                cost_usd=0.002,
                model="claude-3-opus",
                message_id=f"msg_feb_{day}",
                request_id=f"req_feb_{day}",
            )
            entries.append(entry)

        return entries

    def test_aggregate_daily_basic(
        self, aggregator: UsageAggregator, sample_entries: List[UsageEntry]
    ) -> None:
        """Test basic daily aggregation."""
        result = aggregator.aggregate_daily(sample_entries)

        # Should have entries for each unique day
        assert len(result) == 7  # Days: Jan 1, 2, 15, 31, Feb 1, 15, 29

        # Check first day (Jan 1 - 4 entries: 2 at 10AM, 2 at 2PM)
        jan1 = result[0]
        assert jan1["date"] == "2024-01-01"
        assert jan1["input_tokens"] == 400  # 4 entries * 100
        assert jan1["output_tokens"] == 200  # 4 entries * 50
        assert jan1["total_cost"] == 0.004  # 4 entries * 0.001
        assert jan1["entries_count"] == 4
        assert set(jan1["models_used"]) == {"claude-3-haiku", "claude-3-sonnet"}

    def test_aggregate_daily_with_date_filter(
        self, aggregator: UsageAggregator, sample_entries: List[UsageEntry]
    ) -> None:
        """Test daily aggregation with date filters."""
        start_date = datetime(2024, 1, 15, tzinfo=timezone.utc)
        end_date = datetime(
            2024, 1, 31, 23, 59, 59, tzinfo=timezone.utc
        )  # Include the whole day

        result = aggregator.aggregate_daily(sample_entries, start_date, end_date)

        # Should have Jan 15 and Jan 31 (entries on those days are within the filter)
        assert len(result) == 2
        assert result[0]["date"] == "2024-01-15"
        assert result[1]["date"] == "2024-01-31"

    def test_aggregate_monthly_basic(
        self, aggregator: UsageAggregator, sample_entries: List[UsageEntry]
    ) -> None:
        """Test basic monthly aggregation."""
        result = aggregator.aggregate_monthly(sample_entries)

        # Should have 2 months
        assert len(result) == 2

        # Check January
        jan = result[0]
        assert jan["month"] == "2024-01"
        assert jan["input_tokens"] == 1400  # 14 entries * 100
        assert jan["output_tokens"] == 700  # 14 entries * 50
        assert (
            abs(jan["total_cost"] - 0.014) < 0.0000001
        )  # Handle floating point precision
        assert jan["entries_count"] == 14
        assert set(jan["models_used"]) == {"claude-3-haiku", "claude-3-sonnet"}

        # Check February
        feb = result[1]
        assert feb["month"] == "2024-02"
        assert feb["input_tokens"] == 600  # 3 entries * 200
        assert feb["output_tokens"] == 300  # 3 entries * 100
        assert feb["total_cost"] == 0.006  # 3 entries * 0.002
        assert feb["entries_count"] == 3
        assert feb["models_used"] == ["claude-3-opus"]

    def test_aggregate_monthly_with_date_filter(
        self, aggregator: UsageAggregator, sample_entries: List[UsageEntry]
    ) -> None:
        """Test monthly aggregation with date filters."""
        start_date = datetime(2024, 2, 1, tzinfo=timezone.utc)

        result = aggregator.aggregate_monthly(sample_entries, start_date)

        # Should only have February
        assert len(result) == 1
        assert result[0]["month"] == "2024-02"

    @pytest.mark.parametrize(
        ("mode", "lower", "upper", "expected"),
        [
            ("daily", "2024-01-15", "2024-01-31", ["2024-01-15", "2024-01-31"]),
            ("daily", None, "2024-01-01", ["2024-01-01"]),
            ("monthly", "2024-02", None, ["2024-02"]),
            ("monthly", "2024-02", "2024-02", ["2024-02"]),
        ],
    )
    def test_filter_inclusive_periods(
        self, sample_entries, mode, lower, upper, expected
    ):
        aggregator = UsageAggregator(".", mode, date_from=lower, date_to=upper)
        with patch(
            "claude_monitor.data.reader.load_usage_entries",
            return_value=(sample_entries, None),
        ):
            rows = aggregator.aggregate()
        key = "date" if mode == "daily" else "month"
        assert [row[key] for row in rows] == expected
        if mode == "monthly":
            assert rows[0]["entries_count"] == 3  # Includes leap day.

    @pytest.mark.parametrize(
        ("mode", "reset", "period"),
        [
            ("daily", None, "2026-07-01"),
            ("daily", 4, "2026-06-30"),
            ("monthly", 4, "2026-07"),
        ],
    )
    def test_filter_uses_display_period(self, sample_usage_entry, mode, reset, period):
        # 00:30 on July 1 in Warsaw, before the optional daily reset.
        sample_usage_entry.timestamp = datetime(
            2026, 6, 30, 22, 30, tzinfo=timezone.utc
        )
        aggregator = UsageAggregator(
            ".",
            mode,
            timezone="Europe/Warsaw",
            reset_hour=reset,
            date_from=period,
            date_to=period,
        )
        with patch(
            "claude_monitor.data.reader.load_usage_entries",
            return_value=([sample_usage_entry], None),
        ):
            rows = aggregator.aggregate()
        assert rows[0]["date" if mode == "daily" else "month"] == period

    def test_aggregate_from_blocks_daily(
        self, aggregator: UsageAggregator, sample_entries: List[UsageEntry]
    ) -> None:
        """Test aggregating from session blocks for daily view."""
        # Create mock session blocks
        from claude_monitor.core.models import SessionBlock

        block1 = SessionBlock(
            id="block1",
            start_time=datetime(2024, 1, 1, 10, 0, tzinfo=timezone.utc),
            end_time=datetime(2024, 1, 1, 15, 0, tzinfo=timezone.utc),
            entries=sample_entries[:5],
            is_gap=False,
        )

        block2 = SessionBlock(
            id="block2",
            start_time=datetime(2024, 1, 2, 10, 0, tzinfo=timezone.utc),
            end_time=datetime(2024, 1, 2, 15, 0, tzinfo=timezone.utc),
            entries=sample_entries[5:10],
            is_gap=False,
        )

        # Gap block should be ignored
        gap_block = SessionBlock(
            id="gap",
            start_time=datetime(2024, 1, 3, 10, 0, tzinfo=timezone.utc),
            end_time=datetime(2024, 1, 3, 15, 0, tzinfo=timezone.utc),
            entries=[],
            is_gap=True,
        )

        blocks = [block1, block2, gap_block]
        result = aggregator.aggregate_from_blocks(blocks, "daily")

        assert len(result) >= 2  # At least 2 days of data
        assert result[0]["date"] == "2024-01-01"

    def test_aggregate_from_blocks_monthly(
        self, aggregator: UsageAggregator, sample_entries: List[UsageEntry]
    ) -> None:
        """Test aggregating from session blocks for monthly view."""
        from claude_monitor.core.models import SessionBlock

        block = SessionBlock(
            id="block1",
            start_time=datetime(2024, 1, 1, 10, 0, tzinfo=timezone.utc),
            end_time=datetime(2024, 1, 1, 15, 0, tzinfo=timezone.utc),
            entries=sample_entries,
            is_gap=False,
        )

        result = aggregator.aggregate_from_blocks([block], "monthly")

        assert len(result) == 2  # Jan and Feb
        assert result[0]["month"] == "2024-01"
        assert result[1]["month"] == "2024-02"

    def test_aggregate_from_blocks_invalid_view_type(
        self, aggregator: UsageAggregator
    ) -> None:
        """Test aggregate_from_blocks with invalid view type."""
        from claude_monitor.core.models import SessionBlock

        block = SessionBlock(
            id="block1",
            start_time=datetime.now(timezone.utc),
            end_time=datetime.now(timezone.utc),
            entries=[],
            is_gap=False,
        )

        with pytest.raises(ValueError, match="Invalid view type"):
            aggregator.aggregate_from_blocks([block], "weekly")

    def test_calculate_totals_empty(self, aggregator: UsageAggregator) -> None:
        """Test calculating totals with empty data."""
        result = aggregator.calculate_totals([])

        assert result["input_tokens"] == 0
        assert result["output_tokens"] == 0
        assert result["cache_creation_tokens"] == 0
        assert result["cache_read_tokens"] == 0
        assert result["total_tokens"] == 0
        assert result["total_cost"] == 0.0
        assert result["entries_count"] == 0

    def test_calculate_totals_with_data(self, aggregator: UsageAggregator) -> None:
        """Test calculating totals with aggregated data."""
        aggregated_data = [
            {
                "date": "2024-01-01",
                "input_tokens": 1000,
                "output_tokens": 500,
                "cache_creation_tokens": 100,
                "cache_read_tokens": 50,
                "total_cost": 0.05,
                "entries_count": 10,
            },
            {
                "date": "2024-01-02",
                "input_tokens": 2000,
                "output_tokens": 1000,
                "cache_creation_tokens": 200,
                "cache_read_tokens": 100,
                "total_cost": 0.10,
                "entries_count": 20,
            },
        ]

        result = aggregator.calculate_totals(aggregated_data)

        assert result["input_tokens"] == 3000
        assert result["output_tokens"] == 1500
        assert result["cache_creation_tokens"] == 300
        assert result["cache_read_tokens"] == 150
        assert result["total_tokens"] == 4950
        assert (
            abs(result["total_cost"] - 0.15) < 0.0000001
        )  # Handle floating point precision
        assert result["entries_count"] == 30

    def test_aggregate_daily_empty_entries(self, aggregator: UsageAggregator) -> None:
        """Test daily aggregation with empty entries list."""
        result = aggregator.aggregate_daily([])
        assert result == []

    def test_aggregate_monthly_empty_entries(self, aggregator: UsageAggregator) -> None:
        """Test monthly aggregation with empty entries list."""
        result = aggregator.aggregate_monthly([])
        assert result == []

    def test_period_sorting(self, aggregator: UsageAggregator) -> None:
        """Test that periods are sorted correctly."""
        # Create entries in non-chronological order
        entries = [
            UsageEntry(
                timestamp=datetime(2024, 1, 15, 12, 0, tzinfo=timezone.utc),
                input_tokens=100,
                output_tokens=50,
                cache_creation_tokens=0,
                cache_read_tokens=0,
                cost_usd=0.001,
                model="claude-3-haiku",
                message_id="msg_3",
                request_id="req_3",
            ),
            UsageEntry(
                timestamp=datetime(2024, 1, 1, 12, 0, tzinfo=timezone.utc),
                input_tokens=100,
                output_tokens=50,
                cache_creation_tokens=0,
                cache_read_tokens=0,
                cost_usd=0.001,
                model="claude-3-haiku",
                message_id="msg_1",
                request_id="req_1",
            ),
            UsageEntry(
                timestamp=datetime(2024, 1, 10, 12, 0, tzinfo=timezone.utc),
                input_tokens=100,
                output_tokens=50,
                cache_creation_tokens=0,
                cache_read_tokens=0,
                cost_usd=0.001,
                model="claude-3-haiku",
                message_id="msg_2",
                request_id="req_2",
            ),
        ]

        # Test daily sorting
        daily_result = aggregator.aggregate_daily(entries)
        assert len(daily_result) == 3
        assert daily_result[0]["date"] == "2024-01-01"
        assert daily_result[1]["date"] == "2024-01-10"
        assert daily_result[2]["date"] == "2024-01-15"

        # Test monthly sorting
        monthly_entries = [
            UsageEntry(
                timestamp=datetime(2024, 3, 1, 12, 0, tzinfo=timezone.utc),
                input_tokens=100,
                output_tokens=50,
                cache_creation_tokens=0,
                cache_read_tokens=0,
                cost_usd=0.001,
                model="claude-3-haiku",
                message_id="msg_3",
                request_id="req_3",
            ),
            UsageEntry(
                timestamp=datetime(2024, 1, 1, 12, 0, tzinfo=timezone.utc),
                input_tokens=100,
                output_tokens=50,
                cache_creation_tokens=0,
                cache_read_tokens=0,
                cost_usd=0.001,
                model="claude-3-haiku",
                message_id="msg_1",
                request_id="req_1",
            ),
            UsageEntry(
                timestamp=datetime(2024, 2, 1, 12, 0, tzinfo=timezone.utc),
                input_tokens=100,
                output_tokens=50,
                cache_creation_tokens=0,
                cache_read_tokens=0,
                cost_usd=0.001,
                model="claude-3-haiku",
                message_id="msg_2",
                request_id="req_2",
            ),
        ]

        monthly_result = aggregator.aggregate_monthly(monthly_entries)
        assert len(monthly_result) == 3
        assert monthly_result[0]["month"] == "2024-01"
        assert monthly_result[1]["month"] == "2024-02"
        assert monthly_result[2]["month"] == "2024-03"


class TestResetHourBucketing:
    """`--reset-hour` shifts the daily bucket boundary (issues #95, #96, #106)."""

    def _entry(self, ts: datetime) -> UsageEntry:
        return UsageEntry(
            timestamp=ts,
            input_tokens=10,
            output_tokens=5,
            cost_usd=0.001,
            model="claude-3-haiku",
            message_id=ts.isoformat(),
            request_id="r",
        )

    def test_reset_hour_moves_early_entry_to_previous_day(self) -> None:
        """With reset-hour 4, 02:00 belongs to the prior usage-day; 05:00 to today."""
        aggregator = UsageAggregator(data_path="/x", reset_hour=4)
        entries = [
            self._entry(datetime(2024, 1, 2, 2, 0, tzinfo=timezone.utc)),
            self._entry(datetime(2024, 1, 2, 5, 0, tzinfo=timezone.utc)),
        ]
        result = aggregator.aggregate_daily(entries)
        days = {row["date"] for row in result}
        assert days == {"2024-01-01", "2024-01-02"}

    def test_reset_hour_uses_display_timezone(self) -> None:
        """The rollover hour is applied in the configured timezone, not raw UTC."""
        aggregator = UsageAggregator(
            data_path="/x", timezone="America/New_York", reset_hour=4
        )
        # 06:00 UTC == 02:00 EDT, before the 04:00 local rollover -> previous day.
        result = aggregator.aggregate_daily(
            [self._entry(datetime(2024, 6, 27, 6, 0, tzinfo=timezone.utc))]
        )
        assert [row["date"] for row in result] == ["2024-06-26"]

    def test_no_reset_hour_keeps_calendar_day(self) -> None:
        """Without reset-hour the bucket is the plain calendar day (no regression)."""
        aggregator = UsageAggregator(data_path="/x")
        entries = [
            self._entry(datetime(2024, 1, 2, 2, 0, tzinfo=timezone.utc)),
            self._entry(datetime(2024, 1, 2, 5, 0, tzinfo=timezone.utc)),
        ]
        result = aggregator.aggregate_daily(entries)
        assert [row["date"] for row in result] == ["2024-01-02"]


class TestLocalTimezoneBucketing:
    """Days and months follow --timezone even without --reset-hour."""

    def _entry(self, ts: datetime) -> UsageEntry:
        return UsageEntry(
            timestamp=ts,
            input_tokens=10,
            output_tokens=5,
            cost_usd=1.0,
            model="claude-3-haiku",
            message_id=ts.isoformat(),
            request_id="r",
        )

    def test_daily_buckets_in_timezone_without_reset_hour(self) -> None:
        aggregator = UsageAggregator(data_path="/x", timezone="Europe/Warsaw")
        # 23:30 UTC on Nov 24 is 00:30 on Nov 25 in Warsaw (CET, UTC+1).
        result = aggregator.aggregate_daily(
            [
                self._entry(datetime(2026, 11, 24, 22, 30, tzinfo=timezone.utc)),
                self._entry(datetime(2026, 11, 24, 23, 30, tzinfo=timezone.utc)),
            ]
        )
        assert [(r["date"], r["entries_count"]) for r in result] == [
            ("2026-11-24", 1),
            ("2026-11-25", 1),
        ]

    def test_daily_utc_timezone_unchanged(self) -> None:
        aggregator = UsageAggregator(data_path="/x", timezone="UTC")
        result = aggregator.aggregate_daily(
            [self._entry(datetime(2026, 11, 24, 23, 30, tzinfo=timezone.utc))]
        )
        assert [r["date"] for r in result] == ["2026-11-24"]

    def test_monthly_buckets_in_timezone(self) -> None:
        aggregator = UsageAggregator(data_path="/x", timezone="Europe/Warsaw")
        # 23:30 UTC on Nov 30 is already December in Warsaw.
        result = aggregator.aggregate_monthly(
            [self._entry(datetime(2026, 11, 30, 23, 30, tzinfo=timezone.utc))]
        )
        assert [r["month"] for r in result] == ["2026-12"]

    def test_reset_hour_still_applies_on_top_of_timezone(self) -> None:
        aggregator = UsageAggregator(
            data_path="/x", timezone="Europe/Warsaw", reset_hour=4
        )
        # 02:30 UTC == 03:30 Warsaw, before the 04:00 rollover -> previous day.
        result = aggregator.aggregate_daily(
            [self._entry(datetime(2026, 11, 25, 2, 30, tzinfo=timezone.utc))]
        )
        assert [r["date"] for r in result] == ["2026-11-24"]


class TestAggregatorWarehouse:
    """aggregate() persists loaded entries when a warehouse is configured."""

    def _entry(self, ts: datetime, message_id: str) -> UsageEntry:
        return UsageEntry(
            timestamp=ts,
            input_tokens=100,
            output_tokens=50,
            cache_creation_tokens=10,
            cache_read_tokens=5,
            cost_usd=0.001,
            model="claude-3-haiku",
            message_id=message_id,
            request_id="req-1",
        )

    @patch("claude_monitor.data.reader.load_usage_entries")
    def test_aggregate_writes_entries_to_warehouse(
        self, mock_load: Mock, tmp_path: Path
    ) -> None:
        """Entries loaded by aggregate() are upserted into the warehouse."""
        entry = self._entry(datetime(2026, 8, 27, 12, 0, tzinfo=timezone.utc), "msg-1")
        mock_load.return_value = ([entry], None)
        warehouse = UsageWarehouse(tmp_path / "usage.json")
        aggregator = UsageAggregator(
            data_path=str(tmp_path), aggregation_mode="daily", warehouse=warehouse
        )

        result = aggregator.aggregate()

        assert [row["date"] for row in result] == ["2026-08-27"]
        assert aggregator.warehouse_error is None
        records = warehouse.load()["records"]
        assert [record["message_id"] for record in records] == ["msg-1"]

    @patch("claude_monitor.data.analyzer.SessionAnalyzer")
    @patch("claude_monitor.data.reader.load_usage_entries")
    def test_aggregate_persists_detected_limit_events(
        self, mock_load: Mock, mock_analyzer: Mock, tmp_path: Path
    ) -> None:
        """Raw entries are scanned for limit events and stored alongside usage."""
        entry = self._entry(datetime(2026, 8, 27, 12, 0, tzinfo=timezone.utc), "msg-1")
        raw_entries = [{"type": "system", "subtype": "limit reached"}]
        mock_load.return_value = ([entry], raw_entries)
        limit_event = {
            "type": "system_limit",
            "timestamp": datetime(2026, 8, 27, 13, 0, tzinfo=timezone.utc),
            "reset_time": None,
            "content": "limit reached",
            "source": {"kind": "claude_code_jsonl", "account": None},
        }
        mock_analyzer.return_value.detect_limits.return_value = [limit_event]
        warehouse = UsageWarehouse(tmp_path / "usage.json")
        aggregator = UsageAggregator(
            data_path=str(tmp_path), aggregation_mode="monthly", warehouse=warehouse
        )

        aggregator.aggregate()

        mock_analyzer.assert_called_once_with(session_duration_hours=5)
        mock_analyzer.return_value.detect_limits.assert_called_once_with(raw_entries)
        events = warehouse.load()["limit_events"]
        assert [event["content"] for event in events] == ["limit reached"]

    @patch("claude_monitor.data.reader.load_usage_entries")
    def test_aggregate_without_warehouse_skips_raw_and_writes_nothing(
        self, mock_load: Mock, tmp_path: Path
    ) -> None:
        """Without a warehouse, raw data is not loaded and nothing is written."""
        entry = self._entry(datetime(2026, 8, 27, 12, 0, tzinfo=timezone.utc), "msg-1")
        mock_load.return_value = ([entry], None)
        aggregator = UsageAggregator(data_path=str(tmp_path))

        result = aggregator.aggregate()

        assert mock_load.call_args.kwargs["include_raw"] is False
        assert [row["date"] for row in result] == ["2026-08-27"]
        assert aggregator.warehouse_error is None
        assert not (tmp_path / "usage.json").exists()

    @patch("claude_monitor.data.reader.load_usage_entries")
    def test_aggregate_survives_warehouse_oserror(
        self, mock_load: Mock, tmp_path: Path
    ) -> None:
        """A failing warehouse write surfaces an error but never aborts aggregation."""
        entry = self._entry(datetime(2026, 8, 27, 12, 0, tzinfo=timezone.utc), "msg-1")
        mock_load.return_value = ([entry], None)
        warehouse = UsageWarehouse(tmp_path / "usage.json")
        aggregator = UsageAggregator(
            data_path=str(tmp_path), aggregation_mode="daily", warehouse=warehouse
        )

        with patch.object(
            warehouse, "upsert_entries", side_effect=OSError("disk full")
        ):
            result = aggregator.aggregate()

        assert [row["entries_count"] for row in result] == [1]
        assert aggregator.warehouse_error == "disk full"
