"""Small, cached facts about the database that the rules need as evidence.

Each rule asks simple questions such as "does this column contain NULLs?" or
"which values does this column hold?". Answers are cached per connection so a
rule can ask freely without re-running the same query.
"""

from __future__ import annotations

from datetime import date
from typing import Any

# Columns with more distinct values than this are treated as free text (names,
# addresses, ...) rather than as a short list of accepted values.
MAX_CATEGORY_VALUES = 300

DATE_NAME_HINTS = ("date", "year", "time")


class DatabaseFacts:
    """Read-only facts about one open DuckDB connection."""

    _cache: dict[int, "DatabaseFacts"] = {}

    def __init__(self, connection: Any) -> None:
        """Load table and column names once; other facts are loaded on demand."""
        self.connection = connection
        self.columns = self._load_columns()
        self._answers: dict[tuple, Any] = {}

    @classmethod
    def for_connection(cls, connection: Any) -> "DatabaseFacts":
        """Return the cached facts for this connection, creating them if needed."""
        cached = cls._cache.get(id(connection))
        if cached is None or cached.connection is not connection:
            cached = cls(connection)
            cls._cache[id(connection)] = cached
        return cached

    # ----- schema -------------------------------------------------------------

    def _load_columns(self) -> dict[str, dict[str, tuple[str, str, str]]]:
        """Map table -> column -> (real table name, real column name, data type)."""
        rows = self.connection.execute(
            """
            SELECT table_name, column_name, data_type
            FROM information_schema.columns
            WHERE table_schema = 'main'
            ORDER BY table_name, ordinal_position
            """
        ).fetchall()

        columns: dict[str, dict[str, tuple[str, str, str]]] = {}
        for table_name, column_name, data_type in rows:
            table_columns = columns.setdefault(table_name.lower(), {})
            table_columns[column_name.lower()] = (table_name, column_name, data_type)
        return columns

    def has_column(self, table: str, column: str) -> bool:
        """Return true when the table exists and has this column."""
        return column.lower() in self.columns.get(table.lower(), {})

    def is_text_column(self, table: str, column: str) -> bool:
        """Return true for VARCHAR-like columns."""
        info = self.columns.get(table.lower(), {}).get(column.lower())
        return info is not None and "CHAR" in info[2].upper()

    def is_date_like_column(self, table: str, column: str) -> bool:
        """Guess whether a column stores dates or years from its type or name."""
        info = self.columns.get(table.lower(), {}).get(column.lower())
        if info is None:
            return False
        data_type = info[2].upper()
        if "DATE" in data_type or "TIMESTAMP" in data_type:
            return True
        return any(hint in column.lower() for hint in DATE_NAME_HINTS)

    def date_like_columns(self, table: str) -> list[str]:
        """Return the date-like column names of one table."""
        return [
            info[1]
            for name, info in self.columns.get(table.lower(), {}).items()
            if self.is_date_like_column(table, name)
        ]

    # ----- data ---------------------------------------------------------------

    def run(self, sql: str, parameters: list[Any] | None = None) -> list[tuple] | None:
        """Run a read-only diagnostic query; return None instead of raising."""
        try:
            return self.connection.execute(sql, parameters or []).fetchall()
        except Exception:
            return None

    def null_count(self, table: str, column: str) -> int:
        """Return how many rows have NULL in this column (0 when unknown)."""
        key = ("nulls", table.lower(), column.lower())
        if key not in self._answers:
            sql = f"SELECT COUNT(*) FROM {quote(table)} WHERE {quote(column)} IS NULL"
            rows = self.run(sql)
            self._answers[key] = int(rows[0][0]) if rows else 0
        return self._answers[key]

    def value_exists(self, table: str, column: str, value: str) -> bool:
        """Return true when at least one row stores exactly this value."""
        sql = (
            f"SELECT 1 FROM {quote(table)} "
            f"WHERE CAST({quote(column)} AS VARCHAR) = ? LIMIT 1"
        )
        rows = self.run(sql, [value])
        return bool(rows)

    def distinct_values(self, table: str, column: str) -> list[str] | None:
        """Return the column's distinct text values, or None when there are too many."""
        key = ("distinct", table.lower(), column.lower())
        if key not in self._answers:
            sql = (
                f"SELECT DISTINCT CAST({quote(column)} AS VARCHAR) FROM {quote(table)} "
                f"WHERE {quote(column)} IS NOT NULL LIMIT {MAX_CATEGORY_VALUES + 1}"
            )
            rows = self.run(sql) or []
            values = [row[0] for row in rows]
            self._answers[key] = None if len(values) > MAX_CATEGORY_VALUES else values
        return self._answers[key]

    def category_values(self) -> list[tuple[str, str, str]]:
        """Return (value, table, column) for every short-list text column.

        These are the values a question may mention by name, such as a
        country, a genre, or a singer.
        """
        key = ("category_values",)
        if key not in self._answers:
            found = []
            for table, table_columns in self.columns.items():
                for column, info in table_columns.items():
                    if not self.is_text_column(table, column):
                        continue
                    for value in self.distinct_values(table, column) or []:
                        found.append((value, info[0], info[1]))
            self._answers[key] = found
        return self._answers[key]

    def latest_year(self, table: str, column: str) -> int | None:
        """Return the largest four-digit year stored in a date-like column."""
        sql = (
            f"SELECT MAX(TRY_CAST(SUBSTR(CAST({quote(column)} AS VARCHAR), 1, 4) AS INTEGER)) "
            f"FROM {quote(table)}"
        )
        rows = self.run(sql)
        if not rows or rows[0][0] is None:
            return None
        return int(rows[0][0])

    def latest_date(self, table: str, column: str) -> date | None:
        """Return the latest date in a date-like column (a bare year becomes Dec 31)."""
        sql = f"SELECT MAX(TRY_CAST({quote(column)} AS DATE)) FROM {quote(table)}"
        rows = self.run(sql)
        if rows and rows[0][0] is not None:
            return rows[0][0]

        year = self.latest_year(table, column)
        if year is None or not 1000 <= year <= 9999:
            return None
        return date(year, 12, 31)


def quote(name: str) -> str:
    """Quote a table or column name for a diagnostic query."""
    escaped = name.replace('"', '""')
    return f'"{escaped}"'
