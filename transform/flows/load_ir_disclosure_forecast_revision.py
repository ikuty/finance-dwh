"""landing への ir-disclosure-dl 業績予想修正PDF(disclosure_kind=forecast_revision)の日付単位取り込み。

load_ir_disclosure_kessan.pyと同じ設計(取り込み済みの判定・直近とバックログの分離・時間予算の
理由はそちらのdocstring参照)。1日ぶんにつき2つのlanding Parquetを書く:
    - landing/ir_disclosure_forecast_revision_text/file_date=X/part.parquet
        Stage1(決算短信と同じir_disclosure_kessan_pdf.extract_text)の出力(docid, text)。
    - landing/ir_disclosure_forecast_revision_facts/file_date=X/part.parquet
        Stage2(ir_disclosure_forecast_revision_facts.run)の出力(全列str|None)。
        「取り込み済み」の判定はこちらで行う。

決算短信との違い:
    - 開けないPDFがあっても日次の処理を止めない(テキスト無しとして状態'unknown'を残す)。
    - 取り込み対象が1日も無い環境でも、dbtのsource(read_parquetのglob)がファイル無しで失敗しない
      よう、空のパーティションを1つ書く。
"""

from __future__ import annotations

import datetime
import json
import logging
import os
import time
from collections.abc import Callable
from pathlib import Path

import pyarrow as pa
from prefect import get_run_logger, task

import ir_disclosure_forecast_revision_facts as facts_stage
import ir_disclosure_kessan_pdf as pdf_stage
from flows.ir_kind import is_reit_ixbrl_url
from flows.load_ir_disclosure_kessan import (
    JST,
    _atomic_write_parquet,
    _day_dir,
    _is_valid_part,
    landing_parquet_docids,
    recent_dates,
)

LAKE_ROOT = os.environ.get("LAKE_ROOT", "/lake")
LANDING_ROOT = os.environ.get("LANDING_ROOT", "/data/landing")
LOOKBACK_DAYS = int(os.environ.get("LANDING_LOOKBACK_DAYS", "7"))
# バックログ取り込みの時間予算(秒)。0以下なら無制限。
BACKLOG_TIME_BUDGET_SECONDS = float(os.environ.get("FORECAST_REVISION_BACKLOG_TIME_BUDGET_SECONDS", "0"))

TEXT_DIR = "ir_disclosure_forecast_revision_text"
FACTS_DIR = "ir_disclosure_forecast_revision_facts"

_Logger = logging.Logger | logging.LoggerAdapter[logging.Logger]


def _read_target_meta(json_path: Path) -> dict[str, str] | None:
    """業績予想修正のメタデータJSONなら中身を返す。REIT(投資法人)は対象外。"""
    try:
        meta: dict[str, str] = json.loads(json_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if meta.get("disclosure_kind") != "forecast_revision":
        return None
    if is_reit_ixbrl_url(meta.get("ixbrl_url")) or "投資法人" in (meta.get("company_name") or ""):
        return None
    return meta


def _targets(lake_root: Path, date: str) -> list[tuple[Path, dict[str, str]]]:
    """対象日のPDFパスとメタデータ。"""
    out: list[tuple[Path, dict[str, str]]] = []
    for json_path in sorted(_day_dir(lake_root, date).glob("*/*.json")):
        pdf_path = json_path.with_suffix(".pdf")
        if not pdf_path.exists():
            continue
        meta = _read_target_meta(json_path)
        if meta is not None:
            out.append((pdf_path, meta))
    return out


def lake_dates(lake_root: Path) -> set[str]:
    base = lake_root / "ir-disclosure-dl" / "raw"
    return {
        "-".join(p.parts[-3:])
        for p in base.glob("*/*/*")
        if p.is_dir() and all(x.isdigit() for x in p.parts[-3:])
    }


def dates_to_load(lake_root: Path, landing_root: Path, dates: set[str]) -> list[str]:
    """datesのうち、レイクの業績予想修正のdocidがlandingにそろっていない日。"""
    out: list[str] = []
    for date in sorted(dates & lake_dates(lake_root)):
        lake = {pdf.stem for pdf, _ in _targets(lake_root, date)}
        if lake and not lake <= landing_parquet_docids(landing_root / FACTS_DIR, date):
            out.append(date)
    return out


def _write(landing_root: Path, date: str, texts: dict[str, str], rows: list[facts_stage.RevisionRow]) -> None:
    text_tbl = pa.table({
        "file_date": pa.array([date] * len(texts), type=pa.string()),
        "docid": pa.array(list(texts), type=pa.string()),
        "text": pa.array(list(texts.values()), type=pa.string()),
    })
    _atomic_write_parquet(text_tbl, landing_root / TEXT_DIR / f"file_date={date}")
    loaded_at = datetime.datetime.now(datetime.timezone.utc).isoformat()
    data: dict[str, list[str | None]] = {c: [getattr(r, c) for r in rows] for c in facts_stage.FACT_COLUMNS}
    data["file_date"] = [date] * len(rows)
    data["_loaded_at"] = [loaded_at] * len(rows)
    facts_tbl = pa.table({c: pa.array(v, type=pa.string()) for c, v in data.items()})
    _atomic_write_parquet(facts_tbl, landing_root / FACTS_DIR / f"file_date={date}")


def load_one(lake_root: Path, landing_root: Path, date: str, logger: _Logger) -> int:
    """1日ぶんを処理してlandingへ書く。戻り値はPDF件数。"""
    texts: dict[str, str] = {}
    rows: list[facts_stage.RevisionRow] = []
    for pdf_path, meta in _targets(lake_root, date):
        docid = pdf_path.stem
        try:
            text = pdf_stage.extract_text(pdf_path)
        except Exception as e:  # noqa: BLE001  壊れたPDF1件で日次の処理全体を止めない
            logger.warning(f"  {docid}: PDFを読めませんでした({e})")
            text = ""
        texts[docid] = text
        rows.append(facts_stage.run(text, docid, meta))
    _write(landing_root, date, texts, rows)
    return len(rows)


def ensure_landing_exists(landing_root: Path, date: str) -> None:
    """パーティションが1つも無ければ、0行のものを1つ書く。"""
    base = landing_root / FACTS_DIR
    if base.is_dir() and any(_is_valid_part(p) for p in base.glob("*/part.parquet")):
        return
    _write(landing_root, date, {}, [])


def _load_dates(
    dates: list[str],
    lake_root: Path,
    landing_root: Path,
    logger: _Logger,
    time_budget_seconds: float = 0.0,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, int]:
    total = 0
    done = 0
    started = clock()
    for date in dates:
        if time_budget_seconds > 0 and clock() - started >= time_budget_seconds:
            break
        n = load_one(lake_root, landing_root, date, logger)
        total += n
        done += 1
        logger.info(f"  {date}: {n} 件")
    return {"dates": done, "rows": total, "remaining": len(dates) - done}


@task
def load_ir_disclosure_forecast_revision_recent() -> dict[str, int]:
    """直近LOOKBACK_DAYS日ぶん(保証枠)。dbt buildより前に実行する。"""
    logger = get_run_logger()
    lake_root, landing_root = Path(LAKE_ROOT), Path(LANDING_ROOT)
    today = datetime.datetime.now(JST).date()
    dates = dates_to_load(lake_root, landing_root, recent_dates(today, LOOKBACK_DAYS))
    logger.info(f"ir_disclosure_forecast_revision 取り込み対象(直近{LOOKBACK_DAYS}日): {len(dates)} 日")
    result = _load_dates(dates, lake_root, landing_root, logger)
    ensure_landing_exists(landing_root, today.isoformat())
    return result


@task
def load_ir_disclosure_forecast_revision_backlog() -> dict[str, int]:
    """それより前の未取り込み日。dbt build・レポート・Slack通知より後に、新しい日付から実行する。"""
    logger = get_run_logger()
    lake_root, landing_root = Path(LAKE_ROOT), Path(LANDING_ROOT)
    today = datetime.datetime.now(JST).date()
    older = lake_dates(lake_root) - recent_dates(today, LOOKBACK_DAYS)
    dates = dates_to_load(lake_root, landing_root, older)[::-1]
    logger.info(f"ir_disclosure_forecast_revision 取り込み対象(バックログ): {len(dates)} 日")
    return _load_dates(dates, lake_root, landing_root, logger, BACKLOG_TIME_BUDGET_SECONDS)
