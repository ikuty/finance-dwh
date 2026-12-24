"""reextract_ir_disclosure_forecast_revision_facts.py の単体テスト(一時ディレクトリ上の小さなlanding)。"""

from __future__ import annotations

from pathlib import Path

import duckdb
import ir_disclosure_forecast_revision_facts as facts_stage
import pyarrow as pa
from flows import reextract_ir_disclosure_forecast_revision_facts as m
from flows.load_ir_disclosure_forecast_revision import FACTS_DIR, TEXT_DIR
from flows.reextract_ir_disclosure_kessan_facts import _read_parquet

DATE = "2026-11-06"
TITLE = "2027年３月期配当予想の修正に関するお知らせ"
# 4623と同じ形: 修正前の読み取りは内訳の60.00を合計と読んでいた
TEXT = "2027年３月期の配当予想を修正いたします。" * 8 + """
１株当たり配当金
第２四半期末 期末 合計
前回配当予想
－ 30 円00 銭 60 円00 銭
（2026年５月13日発表）
40 円00 銭 70 円00 銭
今回配当予想 － （普通配当）30 円00 銭 （普通配当）60 円00 銭
（記念配当）10 円00 銭 （記念配当）10 円00 銭
当期実績 30 円00 銭 － －
前期実績
30 円00 銭 30 円00 銭 60 円00 銭
（2026年３月期）
"""


def _write(path: Path, cols: dict[str, list[str | None]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tbl = pa.table({c: pa.array(v, type=pa.string()) for c, v in cols.items()})
    con = duckdb.connect()
    con.execute(f"COPY (SELECT * FROM tbl) TO '{path.as_posix()}' (FORMAT PARQUET)")
    con.close()


def _setup(tmp_path: Path, value: str | None) -> Path:
    landing = tmp_path / "landing"
    row = facts_stage.run(TEXT, "doc1", {"jpx_title": TITLE, "sec_code": "46230", "tdnet_event_date": DATE})
    data: dict[str, list[str | None]] = {c: [getattr(row, c)] for c in facts_stage.FACT_COLUMNS}
    data["dividend_forecast_annual"] = [value]  # 取り込み時の(古い読み取りの)値
    data["file_date"] = [DATE]
    data["_loaded_at"] = ["2026-11-07T04:00:00+00:00"]
    _write(landing / FACTS_DIR / f"file_date={DATE}" / "part.parquet", data)
    _write(landing / TEXT_DIR / f"file_date={DATE}" / "part.parquet", {"file_date": [DATE], "docid": ["doc1"], "text": [TEXT]})
    return landing


def _read(landing: Path) -> list[dict[str, str | None]]:
    return _read_parquet(landing / FACTS_DIR / f"file_date={DATE}" / "part.parquet")


def test_reextract_replaces_only_parsed_columns(tmp_path: Path) -> None:
    landing = _setup(tmp_path, "60.00")
    before = _read(landing)[0]
    stats, changes = m.reextract_date(landing, DATE)
    after = _read(landing)[0]
    assert stats["changed_docs"] == 1 and stats["written_dates"] == 1
    assert "60.00" in changes[0] and "70.00" in changes[0]
    assert after["dividend_forecast_annual"] == "70.00"
    assert {k: v for k, v in after.items() if k != "dividend_forecast_annual"} == {
        k: v for k, v in before.items() if k != "dividend_forecast_annual"
    }


def test_reextract_is_idempotent_and_dry_run_does_not_write(tmp_path: Path) -> None:
    landing = _setup(tmp_path, "60.00")
    stats, _ = m.reextract_date(landing, DATE, dry_run=True)
    assert stats["changed_docs"] == 1 and stats["written_dates"] == 0
    assert _read(landing)[0]["dividend_forecast_annual"] == "60.00"
    m.reextract_date(landing, DATE)
    stats, changes = m.reextract_date(landing, DATE)
    assert (stats["changed_docs"], stats["written_dates"], changes) == (0, 0, [])


def test_main_lists_dates_and_skips_missing_text(tmp_path: Path) -> None:
    landing = _setup(tmp_path, "60.00")
    (landing / TEXT_DIR / f"file_date={DATE}" / "part.parquet").unlink()
    assert m.landing_dates(landing) == [DATE]
    stats, changes = m.reextract_date(landing, DATE)
    assert (stats["no_text_dates"], changes) == (1, [])
