"""load_ir_disclosure_forecast_revision.py の単体テスト(対象の判別・日付の選定・書き込み)。"""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pyarrow.parquet as pq
import pytest

import ir_disclosure_forecast_revision_facts as facts
import ir_disclosure_kessan_pdf
from flows import load_ir_disclosure_forecast_revision as m
from flows.lake_store import FsLake

LOGGER = logging.getLogger("test")


def put(lake: Path, date: str, docid: str, **meta: str | None) -> None:
    d = lake / "ir-disclosure-dl" / "raw" / Path(*date.split("-")) / "E00001"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{docid}.pdf").write_bytes(b"%PDF-fake")
    body = {
        "disclosure_kind": "forecast_revision", "edinet_code": "E00001", "sec_code": "13010",
        "company_name": "テスト", "tdnet_event_date": date, "tdnet_kj_time": "15:00:00",
        "jpx_title": "配当予想の修正に関するお知らせ", "ixbrl_url": None, **meta,
    }
    (d / f"{docid}.json").write_text(json.dumps(body, ensure_ascii=False), encoding="utf-8")


def read(landing: Path, date: str) -> list[dict[str, str | None]]:
    rows: list[dict[str, str | None]] = pq.ParquetFile(
        landing / m.FACTS_DIR / f"file_date={date}" / "part.parquet"
    ).read().to_pylist()
    return rows


def test_targets_exclude_other_kinds_and_reit(tmp_path: Path) -> None:
    put(tmp_path, "2026-11-10", "a")
    put(tmp_path, "2026-11-10", "b", disclosure_kind="kessan_tanshin")
    put(tmp_path, "2026-11-10", "c", company_name="テスト投資法人")
    assert [Path(k).stem for k, _ in m._targets(FsLake(tmp_path), "2026-11-10")] == ["a"]


def test_load_and_reload_when_lake_gains_documents(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    lake, landing = tmp_path / "lake", tmp_path / "landing"
    table = "2027年3月期\n第2四半期末 期末 合計\n今回修正予想 10.00 12.00 22.00\n配当" + "。" * 100
    monkeypatch.setattr(ir_disclosure_kessan_pdf, "extract_text", lambda _: table)
    put(lake, "2026-11-10", "a")
    days = {"2026-11-10", "2026-11-11"}
    assert m.dates_to_load(FsLake(lake), landing, days) == ["2026-11-10"]
    assert m._load_dates(["2026-11-10"], FsLake(lake), landing, LOGGER) == {"dates": 1, "rows": 1, "remaining": 0}
    [row] = read(landing, "2026-11-10")
    assert (row["status"], row["dividend_forecast_annual"], row["file_date"]) == ("ok", "22.00", "2026-11-10")
    assert m.dates_to_load(FsLake(lake), landing, days) == []
    put(lake, "2026-11-10", "b")
    assert m.dates_to_load(FsLake(lake), landing, days) == ["2026-11-10"]


def test_broken_pdf_does_not_stop_the_day(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(_: Path) -> str:
        raise RuntimeError("broken")

    monkeypatch.setattr(ir_disclosure_kessan_pdf, "extract_text", broken)
    put(tmp_path / "lake", "2026-11-10", "a")
    assert m.load_one(FsLake(tmp_path / "lake"), tmp_path / "landing", "2026-11-10", LOGGER) == 1
    assert read(tmp_path / "landing", "2026-11-10")[0]["status"] == "unknown"


def test_backfilled_document_without_tdnet_fields_uses_jpx_date(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # backfill_tanshin.py --kind forecast_revision の書類は tdnet_* を持たない(2026-12-23に変換が止まった形)
    table = "2027年3月期\n第2四半期末 期末 合計\n今回修正予想 10.00 12.00 22.00\n配当" + "。" * 100
    monkeypatch.setattr(ir_disclosure_kessan_pdf, "extract_text", lambda _: table)
    put(tmp_path / "lake", "2026-11-10", "a", tdnet_event_date=None, tdnet_kj_time=None,
        jpx_disclosure_date="2026/11/10")
    assert m.load_one(FsLake(tmp_path / "lake"), tmp_path / "landing", "2026-11-10", LOGGER) == 1
    [row] = read(tmp_path / "landing", "2026-11-10")
    assert (row["status"], row["dividend_forecast_annual"], row["disclosed_date"]) == ("ok", "22.00", "2026-11-10")


def test_exception_in_one_document_does_not_stop_the_day(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ir_disclosure_kessan_pdf, "extract_text", lambda _: "text")
    real_run = facts.run

    def flaky(text: str, docid: str, meta: dict[str, str], file_date: str | None = None) -> facts.RevisionRow:
        if docid == "bad":
            raise ValueError("boom")
        return real_run(text, docid, meta, file_date)

    monkeypatch.setattr(facts, "run", flaky)
    put(tmp_path / "lake", "2026-11-10", "bad")
    put(tmp_path / "lake", "2026-11-10", "good")
    assert m.load_one(FsLake(tmp_path / "lake"), tmp_path / "landing", "2026-11-10", LOGGER) == 2
    rows = {r["docid"]: r for r in read(tmp_path / "landing", "2026-11-10")}
    assert rows["bad"]["status"] == "unknown" and "ValueError" in (rows["bad"]["reason"] or "")
    assert not (rows["good"]["reason"] or "").startswith("読み取りで例外")


def test_empty_partition_only_when_nothing_is_loaded(tmp_path: Path) -> None:
    m.ensure_landing_exists(tmp_path, "2026-12-20")
    assert read(tmp_path, "2026-12-20") == []
    m.ensure_landing_exists(tmp_path, "2026-12-21")
    assert not (tmp_path / m.FACTS_DIR / "file_date=2026-12-21").exists()


def test_time_budget_stops_before_next_date(tmp_path: Path) -> None:
    ticks = iter([0.0, 0.0, 100.0])
    got = m._load_dates(
        ["2026-11-11", "2026-11-10"], FsLake(tmp_path / "lake"), tmp_path / "landing", LOGGER, 50.0, lambda: next(ticks)
    )
    assert (got["dates"], got["remaining"]) == (1, 1)
