"""Table views for daily and monthly statistics display.

This module provides UI components for displaying aggregated usage data
in table format using Rich library.
"""

import logging
from datetime import datetime
from typing import Any, Dict, List, Optional, Union

from rich.align import Align
from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

# Removed theme import - using direct styles
from claude_monitor.utils.formatting import (
    format_currency,
    format_number,
    format_number_abbreviated,
    render_sparkline,
)

logger = logging.getLogger(__name__)


class TableViewsController:
    """Controller for table-based views (daily, monthly)."""

    def __init__(self, console: Optional[Console] = None):
        """Initialize the table views controller.

        Args:
            console: Optional Console instance for rich output
        """
        self.console = console
        # Define simple styles
        self.key_style = "cyan"
        self.value_style = "white"
        self.accent_style = "yellow"
        self.success_style = "green"
        self.warning_style = "yellow"
        self.header_style = "bold cyan"
        self.table_header_style = "bold"
        self.border_style = "bright_blue"

    def _create_base_table(
        self,
        title: str,
        period_column_name: str,
        period_column_width: int,
        sparklines: bool = False,
    ) -> Table:
        """Create a base table with common structure.

        Args:
            title: Table title
            period_column_name: Name for the period column ('Date' or 'Month')
            period_column_width: Width for the period column

        Returns:
            Rich Table object with columns added
        """
        table = Table(
            title=title,
            title_style="bold cyan",
            show_header=True,
            header_style="bold",
            border_style="bright_blue",
            expand=True,
            show_lines=True,
        )

        # Add columns
        table.add_column(
            period_column_name, style=self.key_style, width=period_column_width
        )
        table.add_column("Models", style=self.value_style, width=20)
        table.add_column("Input", style=self.value_style, justify="right", width=12)
        table.add_column("Output", style=self.value_style, justify="right", width=12)
        table.add_column(
            "Cache Create", style=self.value_style, justify="right", width=12
        )
        table.add_column(
            "Cache Read", style=self.value_style, justify="right", width=12
        )
        table.add_column(
            "Total Tokens", style=self.accent_style, justify="right", width=12
        )
        table.add_column(
            "Cost (USD)", style=self.success_style, justify="right", width=10
        )
        if sparklines:
            table.add_column(
                "Trend", style=self.accent_style, justify="right", width=12
            )

        return table

    def _add_data_rows(
        self,
        table: Table,
        data_list: List[Dict[str, Any]],
        period_key: str,
        date_format: Optional[str] = None,
        abbreviate_tokens: bool = False,
        sparklines: bool = False,
    ) -> None:
        """Add data rows to the table.

        Args:
            table: Table to add rows to
            data_list: List of data dictionaries
            period_key: Key to use for period column ('date' or 'month')
        """
        totals = [self._total_tokens(data) for data in data_list]
        for index, data in enumerate(data_list):
            models_text = self._format_models(data["models_used"])
            total_tokens = totals[index]
            row = [
                self._format_period(data[period_key], period_key, date_format),
                models_text,
                self._format_token_count(data["input_tokens"], abbreviate_tokens),
                self._format_token_count(data["output_tokens"], abbreviate_tokens),
                self._format_token_count(
                    data["cache_creation_tokens"], abbreviate_tokens
                ),
                self._format_token_count(data["cache_read_tokens"], abbreviate_tokens),
                self._format_token_count(total_tokens, abbreviate_tokens),
                ("~" if data.get("cost_estimated") else "")
                + format_currency(data["total_cost"]),
            ]
            if sparklines:
                row.append(render_sparkline(totals[: index + 1]))
            table.add_row(*row)

    def _add_totals_row(
        self,
        table: Table,
        totals: Dict[str, Any],
        abbreviate_tokens: bool = False,
        sparklines: bool = False,
    ) -> None:
        """Add totals row to the table.

        Args:
            table: Table to add totals to
            totals: Dictionary with total statistics
        """
        # Add separator
        table.add_row(*([""] * (9 if sparklines else 8)))

        # Add totals row
        row = [
            Text("Total", style=self.accent_style),
            "",
            Text(
                self._format_token_count(totals["input_tokens"], abbreviate_tokens),
                style=self.accent_style,
            ),
            Text(
                self._format_token_count(totals["output_tokens"], abbreviate_tokens),
                style=self.accent_style,
            ),
            Text(
                self._format_token_count(
                    totals["cache_creation_tokens"], abbreviate_tokens
                ),
                style=self.accent_style,
            ),
            Text(
                self._format_token_count(
                    totals["cache_read_tokens"], abbreviate_tokens
                ),
                style=self.accent_style,
            ),
            Text(
                self._format_token_count(totals["total_tokens"], abbreviate_tokens),
                style=self.accent_style,
            ),
            Text(
                ("~" if totals.get("cost_estimated") else "")
                + format_currency(totals["total_cost"]),
                style=self.success_style,
            ),
        ]
        if sparklines:
            row.append("")
        table.add_row(*row)

    @staticmethod
    def _total_tokens(data: Dict[str, Any]) -> int:
        return (
            int(data["input_tokens"])
            + int(data["output_tokens"])
            + int(data["cache_creation_tokens"])
            + int(data["cache_read_tokens"])
        )

    @staticmethod
    def _format_token_count(value: Union[int, float], abbreviate_tokens: bool) -> str:
        if abbreviate_tokens:
            return format_number_abbreviated(value)
        return format_number(value)

    @staticmethod
    def _format_period(
        value: str, period_key: str, date_format: Optional[str] = None
    ) -> str:
        if not date_format:
            return value
        try:
            if period_key == "date":
                return datetime.strptime(value, "%Y-%m-%d").strftime(date_format)
            if period_key == "month":
                return datetime.strptime(value, "%Y-%m").strftime(date_format)
        except ValueError:
            return value
        return value

    def create_daily_table(
        self,
        daily_data: List[Dict[str, Any]],
        totals: Dict[str, Any],
        timezone: str = "UTC",
        date_format: Optional[str] = None,
        abbreviate_tokens: bool = False,
        sparklines: bool = False,
    ) -> Table:
        """Create a daily statistics table.

        Args:
            daily_data: List of daily aggregated data
            totals: Total statistics
            timezone: Timezone for display

        Returns:
            Rich Table object
        """
        # Create base table
        table = self._create_base_table(
            title=f"Claude Code Token Usage Report - Daily ({timezone})",
            period_column_name="Date",
            period_column_width=12,
            sparklines=sparklines,
        )

        # Add data rows
        self._add_data_rows(
            table,
            daily_data,
            "date",
            date_format=date_format,
            abbreviate_tokens=abbreviate_tokens,
            sparklines=sparklines,
        )

        # Add totals
        self._add_totals_row(
            table, totals, abbreviate_tokens=abbreviate_tokens, sparklines=sparklines
        )

        return table

    def create_monthly_table(
        self,
        monthly_data: List[Dict[str, Any]],
        totals: Dict[str, Any],
        timezone: str = "UTC",
        date_format: Optional[str] = None,
        abbreviate_tokens: bool = False,
        sparklines: bool = False,
    ) -> Table:
        """Create a monthly statistics table.

        Args:
            monthly_data: List of monthly aggregated data
            totals: Total statistics
            timezone: Timezone for display

        Returns:
            Rich Table object
        """
        # Create base table
        table = self._create_base_table(
            title=f"Claude Code Token Usage Report - Monthly ({timezone})",
            period_column_name="Month",
            period_column_width=10,
            sparklines=sparklines,
        )

        # Add data rows
        self._add_data_rows(
            table,
            monthly_data,
            "month",
            date_format=date_format,
            abbreviate_tokens=abbreviate_tokens,
            sparklines=sparklines,
        )

        # Add totals
        self._add_totals_row(
            table, totals, abbreviate_tokens=abbreviate_tokens, sparklines=sparklines
        )

        return table

    def create_summary_panel(
        self, view_type: str, totals: Dict[str, Any], period: str
    ) -> Panel:
        """Create a summary panel for the table view.

        Args:
            view_type: Type of view ('daily' or 'monthly')
            totals: Total statistics
            period: Period description

        Returns:
            Rich Panel object
        """
        # Create summary text
        summary_lines = [
            f"📊 {view_type.capitalize()} Usage Summary - {period}",
            "",
            f"Total Tokens: {format_number(totals['total_tokens'])}",
            f"Total Cost: {format_currency(totals['total_cost'])}",
            f"Entries: {format_number(totals['entries_count'])}",
        ]

        summary_text = Text("\n".join(summary_lines), style=self.value_style)

        # Create panel
        panel = Panel(
            Align.center(summary_text),
            title="Summary",
            title_align="center",
            border_style=self.border_style,
            expand=False,
            padding=(1, 2),
        )

        return panel

    def _format_models(self, models: List[str]) -> str:
        """Format model names for display.

        Args:
            models: List of model names

        Returns:
            Formatted string of model names
        """
        if not models:
            return "No models"

        # Create bullet list
        if len(models) == 1:
            return models[0]
        elif len(models) <= 3:
            return "\n".join([f"• {model}" for model in models])
        else:
            # Truncate long lists
            first_two = models[:2]
            remaining_count = len(models) - 2
            formatted = "\n".join([f"• {model}" for model in first_two])
            formatted += f"\n• ...and {remaining_count} more"
            return formatted

    def create_no_data_display(self, view_type: str) -> Panel:
        """Create a display for when no data is available.

        Args:
            view_type: Type of view ('daily' or 'monthly')

        Returns:
            Rich Panel object
        """
        message = Text(
            f"No {view_type} data found.\n\nTry using Claude Code to generate some usage data.",
            style=self.warning_style,
            justify="center",
        )

        panel = Panel(
            Align.center(message, vertical="middle"),
            title=f"No {view_type.capitalize()} Data",
            title_align="center",
            border_style=self.warning_style,
            expand=True,
            height=10,
        )

        return panel

    @staticmethod
    def _estimate_note(models: List[str]) -> Text:
        return Text(
            "~ estimated cost: no known price for "
            + ", ".join(models)
            + "; billed at a guessed family rate"
        )

    def create_aggregate_table(
        self,
        aggregate_data: Union[List[Dict[str, Any]], List[Dict[str, Any]]],
        totals: Dict[str, Any],
        view_type: str,
        timezone: str = "UTC",
        date_format: Optional[str] = None,
        abbreviate_tokens: bool = False,
        sparklines: bool = False,
    ) -> Table:
        """Create a table for either daily or monthly aggregated data.

        Args:
            aggregate_data: List of aggregated data (daily or monthly)
            totals: Total statistics
            view_type: Type of view ('daily' or 'monthly')
            timezone: Timezone for display

        Returns:
            Rich Table object

        Raises:
            ValueError: If view_type is not 'daily' or 'monthly'
        """
        if view_type == "daily":
            return self.create_daily_table(
                aggregate_data,
                totals,
                timezone,
                date_format=date_format,
                abbreviate_tokens=abbreviate_tokens,
                sparklines=sparklines,
            )
        elif view_type == "monthly":
            return self.create_monthly_table(
                aggregate_data,
                totals,
                timezone,
                date_format=date_format,
                abbreviate_tokens=abbreviate_tokens,
                sparklines=sparklines,
            )
        else:
            raise ValueError(f"Invalid view type: {view_type}")

    def display_aggregated_view(
        self,
        data: List[Dict[str, Any]],
        view_mode: str,
        timezone: str,
        plan: str,
        token_limit: int,
        console: Optional[Console] = None,
        date_format: Optional[str] = None,
        abbreviate_tokens: bool = False,
        sparklines: bool = False,
    ) -> None:
        """Display aggregated view with table and summary.

        Args:
            data: Aggregated data
            view_mode: View type ('daily' or 'monthly')
            timezone: Timezone string
            plan: Plan type
            token_limit: Token limit for the plan
            console: Optional Console instance
            date_format: Optional strftime-compatible date format
            abbreviate_tokens: Whether to abbreviate token counts
            sparklines: Whether to show opt-in trend sparklines
        """
        if not data:
            no_data_display = self.create_no_data_display(view_mode)
            if console:
                console.print(no_data_display)
            else:
                print(no_data_display)
            return

        # Calculate totals
        totals = {
            "input_tokens": sum(d["input_tokens"] for d in data),
            "output_tokens": sum(d["output_tokens"] for d in data),
            "cache_creation_tokens": sum(d["cache_creation_tokens"] for d in data),
            "cache_read_tokens": sum(d["cache_read_tokens"] for d in data),
            "total_tokens": sum(
                d["input_tokens"]
                + d["output_tokens"]
                + d["cache_creation_tokens"]
                + d["cache_read_tokens"]
                for d in data
            ),
            "total_cost": sum(d["total_cost"] for d in data),
            "entries_count": sum(d.get("entries_count", 0) for d in data),
            "cost_estimated": any(d.get("cost_estimated") for d in data),
        }
        estimated_models = sorted(
            {m for d in data for m in d.get("estimated_models", [])}
        )

        # Determine period for summary
        if view_mode == "daily":
            period = f"{data[0]['date']} to {data[-1]['date']}" if data else "No data"
        else:  # monthly
            period = f"{data[0]['month']} to {data[-1]['month']}" if data else "No data"

        # Create and display summary panel
        summary_panel = self.create_summary_panel(view_mode, totals, period)

        # Create and display table
        table = self.create_aggregate_table(
            data,
            totals,
            view_mode,
            timezone,
            date_format=date_format,
            abbreviate_tokens=abbreviate_tokens,
            sparklines=sparklines,
        )

        # Display using console if provided
        if console:
            console.print(summary_panel)
            console.print()
            console.print(table)
            if estimated_models:
                console.print(self._estimate_note(estimated_models))
        else:
            from rich import print as rprint

            rprint(summary_panel)
            rprint()
            rprint(table)
            if estimated_models:
                rprint(self._estimate_note(estimated_models))
