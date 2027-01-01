"""同じ日時の開示が複数あるときに、dbtモデルの結果が行の順に左右されないことを確かめる。

モデルのSQLのref()をテーブル名に置き換え、インメモリのDuckDBで実行する。行を入れる順を
逆にしても同じ結果になることと、選ぶ行を確かめる。
"""

from __future__ import annotations

import re
from pathlib import Path

import duckdb
import pytest

MODELS = Path(__file__).resolve().parents[2] / "dbt" / "models"
DF = "mart__jpx_edinet__disclosed_fundamentals"
KESSAN = "cleansed__ir_disclosure__kessan_tanshin"
BPS = "intermediate__ir_disclosure__bps_estimates"


def model_sql(layer: str, name: str) -> str:
    sql = (MODELS / layer / f"{name}.sql").read_text(encoding="utf-8")
    sql = re.sub(r"\{\{\s*config\(.*?\)\s*\}\}", "", sql, flags=re.S)
    return re.sub(r"\{\{\s*ref\('(\w+)'\)\s*\}\}", r"\1", sql)


def create(c: duckdb.DuckDBPyConnection, table: str, columns: str, rows: list[dict[str, object]]) -> None:
    c.execute(f"create table {table} ({columns})")
    for row in rows:
        c.execute(f"insert into {table} ({', '.join(row)}) values ({', '.join('?' * len(row))})", list(row.values()))


def connect(*, reverse: bool, disclosed: list[dict[str, object]], kessan: list[dict[str, object]]) -> duckdb.DuckDBPyConnection:
    c = duckdb.connect()
    c.execute("set threads = 1")
    order = -1 if reverse else 1
    create(
        c, DF,
        "jpx_code varchar, doc_id varchar, submit_date_time timestamp, period_end date, period_type varchar,"
        " eps double, bps double, sales double, shares_outstanding double, dividend_per_share double,"
        " eps_ttm double, sales_ttm double, dividend_per_share_ttm double,"
        " period_end_cum_adj double, shares_period_end_cum_adj double",
        disclosed[::order],
    )
    create(
        c, KESSAN,
        "sec_code varchar, edinet_code varchar, extraction_status varchar, period_type varchar, period_end date,"
        " file_date date, eps_actual double, sales double, forecast_eps double, forecast_period_end date",
        kessan[::order],
    )
    create(
        c, BPS,
        "jpx_code varchar, disclosed_at date, period_end date, bps_estimated double, period_end_cum_adj double,"
        " estimate_status varchar",
        [],
    )
    create(
        c, "intermediate__ir_disclosure__dividend_ttm",
        "jpx_code varchar, disclosed_at date, period_end date, dividend_ttm double, shares_period_end_cum_adj double,"
        " dividend_ttm_status varchar, dividend_forecast_status varchar, forecast_period_end date,"
        " dividend_forecast_annual double, shares_disclosed_cum_adj double",
        [],
    )
    create(
        c, "intermediate__ir_disclosure__dividend_forecast_revisions",
        "jpx_code varchar, disclosed_at date, forecast_period_end date, dividend_forecast_annual double,"
        " shares_disclosed_cum_adj double, status varchar, is_superseded_period boolean",
        [],
    )
    create(
        c, "intermediate__jpx__daily_prices_adjusted",
        "code varchar, file_date date, am_close double, pm_close double, cum_adjustment_factor double",
        [{"code": "1301", "file_date": d, "pm_close": 1000.0, "cum_adjustment_factor": 1.0}
         for d in ("2026-11-26", "2026-11-27")],
    )
    return c


def doc(doc_id: str, period_end: str, value: float, submit: str = "2026-11-25 15:34:00") -> dict[str, object]:
    return {
        "jpx_code": "1301", "doc_id": doc_id, "submit_date_time": submit, "period_end": period_end,
        "period_type": "annual", "eps": value, "bps": value * 10, "sales": value * 100, "shares_outstanding": 100.0,
        "eps_ttm": value, "sales_ttm": value * 100, "dividend_per_share_ttm": value / 10,
        "period_end_cum_adj": 1.0, "shares_period_end_cum_adj": 1.0,
    }


@pytest.mark.parametrize("reverse", [False, True])
def test_daily_valuation_takes_the_newest_period_of_the_same_submit_time(reverse: bool) -> None:
    # 訂正の一括提出: 同じ日時に3期分。doc_idの大小ではなく期末で選ぶ
    docs = [doc("S3", "2024-09-30", 10.0), doc("S2", "2025-09-30", 20.0), doc("S1", "2026-03-31", 40.0)]
    c = connect(reverse=reverse, disclosed=docs, kessan=[])
    events = "intermediate__disclosure_events"
    c.execute(f"create table {events} as {model_sql('intermediate', events)}")

    rows = c.execute(
        "select doc_id, per, pbr, dividend_yield, pbr_bps_period_end::varchar, dividend_ttm_period_end::varchar,"
        f" disclosure_period_end::varchar from ({model_sql('mart', 'mart__jpx_edinet__daily_valuation_indicators')})"
        " order by file_date"
    ).fetchall()

    assert rows == [("S1", 25.0, 2.5, 0.004, "2026-03-31", "2026-03-31", "2026-03-31")] * 2


@pytest.mark.parametrize("reverse", [False, True])
def test_disclosure_event_takes_the_row_with_a_period_type(reverse: bool) -> None:
    base: dict[str, object] = {
        "sec_code": "13010", "extraction_status": "ok", "period_end": "2026-06-30", "file_date": "2026-08-01",
    }
    c = connect(reverse=reverse, disclosed=[], kessan=[{**base, "period_type": None}, {**base, "period_type": "q1"}])

    rows = c.execute(
        f"select period_type, fiscal_quarter from ({model_sql('intermediate', 'intermediate__disclosure_events')})"
    ).fetchall()

    assert rows == [("q1", "1Q")]


@pytest.mark.parametrize("reverse", [False, True])
def test_preferred_actuals_takes_the_row_with_values(reverse: bool) -> None:
    base: dict[str, object] = {
        "sec_code": "13010", "edinet_code": "E1", "extraction_status": "ok", "period_type": "q3",
        "period_end": "2026-09-30", "file_date": "2026-11-13",
    }
    c = connect(reverse=reverse, disclosed=[], kessan=[base, {**base, "eps_actual": 6.64, "sales": 4397.0}])
    c.execute(
        f"alter table {DF} add column edinet_code varchar; alter table {DF} add column sec_code varchar"
    )

    rows = c.execute(
        f"select eps::double from ({model_sql('mart', 'mart__jpx_edinet__quarterly_fundamentals')})"
        " where is_preferred_actuals"
    ).fetchall()

    assert rows == [(6.64,)]
