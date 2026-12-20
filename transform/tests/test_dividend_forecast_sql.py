"""予想配当のdbtモデルを、小さなデータで実際に動かすテスト(#165)。

CIは構文しか確かめない(dbt_sql_syntax.py)ため、期中の分割の換算と、修正・決算短信の優先順位は
ここで確かめる。モデルのSQLのref()をテーブル名に置き換え、インメモリのDuckDBで実行する。
"""

from __future__ import annotations

import re
from pathlib import Path

import duckdb
import pytest

MODELS = Path(__file__).resolve().parents[2] / "dbt" / "models"
TTM = "intermediate__ir_disclosure__dividend_ttm"
REVISIONS = "intermediate__ir_disclosure__dividend_forecast_revisions"
DAILY = "mart__jpx_edinet__daily_valuation_indicators"


def model_sql(layer: str, name: str) -> str:
    sql = (MODELS / layer / f"{name}.sql").read_text(encoding="utf-8")
    sql = re.sub(r"\{\{\s*config\(.*?\)\s*\}\}", "", sql, flags=re.S)
    return re.sub(r"\{\{\s*ref\('(\w+)'\)\s*\}\}", r"\1", sql)


def forecast_events_sql() -> str:
    """日次マートのCTE forecast_events だけを取り出す。"""
    sql = model_sql("mart", DAILY)
    m = re.search(r"^forecast_events as \((.*?)^\),", sql, flags=re.S | re.M)
    assert m
    return m.group(1)


SLOTS = [f"dividend_{a}_{b}" for a in ("prior", "cur", "fcst") for b in ("q1", "q2", "q3", "q4", "total")]


@pytest.fixture
def con() -> duckdb.DuckDBPyConnection:
    c = duckdb.connect()
    c.execute(
        "create table cleansed__ir_disclosure__kessan_tanshin (docid varchar, edinet_code varchar, sec_code varchar,"
        " extraction_status varchar, period_type varchar, period_end date, forecast_period_end date, file_date date,"
        " consolidation varchar, " + ", ".join(f"{s} decimal(18,4)" for s in SLOTS) + ")"
    )
    for t in ("splits", "consolidations"):
        c.execute(
            f"create table cleansed__mufg__stock_{t}"
            " (code varchar, effective_date date, ratio_before decimal(18,4), ratio_after decimal(18,4))"
        )
    c.execute(
        "create table cleansed__ir_disclosure__forecast_revisions (docid varchar, edinet_code varchar,"
        " sec_code varchar, file_date date, disclosed_time time, status varchar, reason varchar,"
        " forecast_period_end date, dividend_forecast_annual decimal(18,4))"
    )
    c.execute(
        "create table intermediate__jpx__daily_prices_adjusted as"
        " select '1301' as code, date '2020-01-06' as file_date, 1.0::double as shares_cum_adjustment_factor"
    )
    return c


def tanshin(
    c: duckdb.DuckDBPyConnection, date: str, period_type: str, period_end: str, fpe: str, **slots: float | None
) -> None:
    row: list[object] = [date, "E1", "13010", "ok", period_type, period_end, fpe, date, "consolidated"]
    row += [slots.get(s.removeprefix("dividend_")) for s in SLOTS]
    c.execute(f"insert into cleansed__ir_disclosure__kessan_tanshin values ({', '.join('?' * len(row))})", row)


def revision(
    c: duckdb.DuckDBPyConnection, date: str, fpe: str | None, value: float | None, status: str = "ok", time: str = "15:00"
) -> None:
    c.execute(
        "insert into cleansed__ir_disclosure__forecast_revisions values (?, 'E1', '13010', ?, ?, ?, null, ?, ?)",
        [f"{date}{time}", date, time, status, fpe, value],
    )


def build(c: duckdb.DuckDBPyConnection) -> list[tuple[str, float | None, str]]:
    """モデルを順に作り、予想の事象を(見え始める日, 値, 出所)で返す。"""
    c.execute(f"create or replace table {TTM} as {model_sql('intermediate', TTM)}")
    c.execute(f"create or replace table {REVISIONS} as {model_sql('intermediate', REVISIONS)}")
    return c.execute(
        "select visible_from::date::varchar, fc_value::double, fc_basis"
        f" from ({forecast_events_sql()}) order by 1"
    ).fetchall()


HALF = {"cur_q1": 0.0, "cur_q2": 110.0, "fcst_q3": 0.0, "fcst_q4": 22.0, "fcst_total": None}


@pytest.mark.parametrize(
    ("effective", "expected"),
    [
        ("2026-10-01", 44.0),  # 開示より前に効力発生: 110÷5 + 22(分割後の基準)
        ("2027-01-01", 220.0),  # 開示より後: 110 + 22×5(分割前の基準)
    ],
)
def test_dash_total_across_split(con: duckdb.DuckDBPyConnection, effective: str, expected: float) -> None:
    con.execute("insert into cleansed__mufg__stock_splits values ('1301', ?, 1, 5)", [effective])
    tanshin(con, "2026-11-05", "q2_half", "2026-09-30", "2027-03-31", **HALF)
    [(visible_from, value, basis)] = build(con)
    assert (visible_from, basis) == ("2026-11-06", "tanshin")
    assert value == pytest.approx(expected)
    assert con.execute(f"select dividend_forecast_status from {TTM}").fetchall() == [("ok_split_adjusted",)]


def test_dash_total_without_split_or_year_end_is_undetermined(con: duckdb.DuckDBPyConnection) -> None:
    tanshin(con, "2026-11-05", "q2_half", "2026-09-30", "2027-03-31", **HALF)
    assert build(con) == []
    con.execute("insert into cleansed__mufg__stock_splits values ('1301', '2026-10-01', 1, 5)")
    con.execute("update cleansed__ir_disclosure__kessan_tanshin set dividend_fcst_q4 = 0")
    assert build(con) == []
    assert con.execute(f"select dividend_forecast_status from {TTM}").fetchall() == [("total_undetermined",)]


OK_HALF = {"cur_q1": 0.0, "cur_q2": 10.0, "fcst_q3": 0.0, "fcst_q4": 10.0, "fcst_total": 20.0}


def test_revision_is_used_until_next_disclosure(con: duckdb.DuckDBPyConnection) -> None:
    tanshin(con, "2026-11-05", "q2_half", "2026-09-30", "2027-03-31", **OK_HALF)
    revision(con, "2026-11-05", "2027-03-31", 99.0)  # 同じ日は決算短信
    revision(con, "2026-12-01", "2027-03-31", 25.0, time="15:00")
    revision(con, "2026-12-01", "2027-03-31", 24.0, time="11:00")  # 同じ日は遅い時刻
    revision(con, "2026-12-10", None, None, status="unknown")
    assert build(con) == [
        ("2026-11-06", 20.0, "tanshin"),
        ("2026-12-02", 25.0, "revision"),
        ("2026-12-11", None, "revision_unknown"),
    ]


def test_revision_of_old_period_does_not_override_new_period(con: duckdb.DuckDBPyConnection) -> None:
    annual = {"fcst_q1": 0.0, "fcst_q2": 15.0, "fcst_q3": 0.0, "fcst_q4": 15.0, "fcst_total": 30.0}
    revision(con, "2026-04-20", "2026-03-31", 22.0)  # 決算短信の前: 終わった期でも最新の予想
    tanshin(con, "2026-05-10", "annual", "2026-03-31", "2027-03-31", **annual)
    revision(con, "2026-05-20", "2026-03-31", 23.0)  # 次期の予想が出た後の、古い期の修正
    revision(con, "2026-06-20", "2027-03-31", 33.0)
    revision(con, "2026-06-25", "2026-03-31", None, status="undetermined")
    assert build(con) == [
        ("2026-04-21", 22.0, "revision"),
        ("2026-05-11", 30.0, "tanshin"),
        ("2026-06-21", 33.0, "revision"),
    ]
