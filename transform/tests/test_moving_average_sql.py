"""日次マートの移動平均を、モデルのSQLをインメモリのDuckDBで実行して確かめる。"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, timedelta

import duckdb
import pytest
from test_tie_break_sql import connect, model_sql

MART = "mart__jpx_edinet__daily_valuation_indicators"
PRICES = "intermediate__jpx__daily_prices_adjusted"


def run(prices: Sequence[tuple[float | None, float]]) -> list[dict[str, object]]:
    """prices: 1日ごとの(終値, 累積調整係数)。古い順。"""
    c: duckdb.DuckDBPyConnection = connect(reverse=False, disclosed=[], kessan=[])
    c.execute(f"delete from {PRICES}")
    for i, (close, factor) in enumerate(prices):
        c.execute(
            f"insert into {PRICES} (code, file_date, pm_close, cum_adjustment_factor) values ('1301', ?, ?, ?)",
            [date(2026, 1, 1) + timedelta(days=i), close, factor],
        )
    events = "intermediate__disclosure_events"
    c.execute(f"create table {events} as {model_sql('intermediate', events)}")
    cursor = c.execute(model_sql("mart", MART))
    names = [d[0] for d in cursor.description or []]
    rows = [dict(zip(names, r, strict=True)) for r in cursor.fetchall()]
    return sorted(rows, key=lambda r: str(r["file_date"]))


def test_moving_average_needs_the_full_number_of_days() -> None:
    rows = run([(float(i), 1.0) for i in range(1, 81)])

    assert [r["ma_5"] for r in rows[:5]] == [None, None, None, None, 3.0]
    assert (rows[23]["ma_25"], rows[24]["ma_25"]) == (None, 13.0)
    assert (rows[73]["ma_75"], rows[74]["ma_75"], rows[79]["ma_75"]) == (None, 38.0, 43.0)


def test_moving_average_counts_only_days_with_a_close() -> None:
    rows = run([(1.0, 1.0), (2.0, 1.0), (None, 1.0), (3.0, 1.0), (4.0, 1.0), (5.0, 1.0)])

    assert (rows[2]["close_split_adjusted"], rows[2]["ma_5"]) == (None, None)
    assert rows[5]["ma_5"] == pytest.approx(3.0)


def test_moving_average_has_no_step_over_a_split() -> None:
    # 1:2の分割。分割前の行は係数0.5
    rows = run([(200.0, 0.5)] * 3 + [(100.0, 1.0)] * 3)

    assert [r["close"] for r in rows] == [200.0] * 3 + [100.0] * 3
    assert [r["close_split_adjusted"] for r in rows] == [100.0] * 6
    assert rows[5]["ma_5"] == 100.0


def test_a_split_still_to_come_does_not_change_the_latest_close() -> None:
    # 公表済みで権利落ち日がまだ来ていない分割は、全部の日の係数に掛かっている
    rows = run([(1000.0, 0.5)] * 5)

    assert rows[4]["close_split_adjusted"] == rows[4]["close"] == 1000.0
    assert rows[4]["ma_5"] == 1000.0
