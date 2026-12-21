"""landing への ir-disclosure-dl 決算短信PDFの日付単位取り込み。

load_jpx_stq.pyと同じ設計(docs/raw_landing_design.md参照)。1日ぶんにつき2つの
landing Parquetを書く:
    - landing/ir_disclosure_kessan_text/file_date=X/part.parquet
        Stage1(ir_disclosure_kessan_pdf.extract_text)の出力そのまま
        (docid, text)。PDF→テキストへの機械的な変換のみ。
    - landing/ir_disclosure_kessan_facts/file_date=X/part.parquet
        Stage2(ir_disclosure_kessan_facts.run)の出力(全列str|None)。
        「取り込み済み」の判定はこちらのpart.parquetの存在で行う。

jpx_stqと異なり、1日のうちに複数(0〜N)件のPDFが存在する(1社1PDFがN社ぶん)。
file_dateはir-disclosure-dl側のディレクトリ構造({yyyy}/{mm}/{dd}/{edinet_code}/
{docid}.pdf)のうち日付部分に対応する。

対象PDFの判別はメタデータJSON(ir-disclosure-dlが着地させる{docid}.json、
disclosure_kind=kessan_tanshinのもの)をglobするだけで行う(edinet-dlの
document_list.jsonと同じ発想、ir-disclosure-dl自身のSQLite進捗DBは読まない)。

「取り込み済み」の判定は、パーティションの存在ではなく「レイクのその日の決算短信のdocidが
landingに全て揃っているか」で行う(complete_dates)。ir-disclosure-dlのバックフィルを後から
昇格すると、取り込み済みの日付にレイク側の文書が増えるため(finance-dwh Issue #113)。
レイクの書類一覧とlandingのdocidは flows/lake_ir_index.py から得る(レイクの目録を使い、
メタデータJSONを毎回全件開かない。HDDで判定1回に約21分かかっていたため、2026-12-21)。
jpx_stqと同じ理由(docs/deployment_design.md参照)で「直近LANDING_LOOKBACK_DAYS日
(保証枠)」と「それより前の未取り込み日(バックログ)」を分離している。
"""

from __future__ import annotations

import datetime
import json
import logging
import os
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq
from prefect import get_run_logger, task

import ir_disclosure_kessan_facts as facts_stage
import ir_disclosure_kessan_pdf as pdf_stage
from flows.ir_kind import is_reit_ixbrl_url
from flows.lake_ir_index import IrDocs, landing_docid_index, load_ir_docs

LAKE_ROOT = os.environ.get("LAKE_ROOT", "/lake")
LANDING_ROOT = os.environ.get("LANDING_ROOT", "/data/landing")
LOOKBACK_DAYS = int(os.environ.get("LANDING_LOOKBACK_DAYS", "7"))
# バックログ取り込みの時間予算(秒)。0以下なら無制限(従来どおり)。
# 決算短信の大量バックフィル(finance-dwh Issue #94)では、電源枠を超えないよう設定する。
BACKLOG_TIME_BUDGET_SECONDS = float(os.environ.get("KESSAN_BACKLOG_TIME_BUDGET_SECONDS", "0"))

JST = datetime.timezone(datetime.timedelta(hours=9))


def _is_kessan_tanshin_meta(meta: dict[str, Any]) -> bool:
    """このモジュールは事業会社向け決算短信PDFの正規表現パーサー(ir_disclosure_kessan_
    facts.py)専用。REIT(投資法人)の決算短信もdisclosure_kind='kessan_tanshin'だが、
    メタデータJSONの'ixbrl_url'がREITのiXBRL(ファイル名のタクソノミが`re`)になる
    (ir-disclosure-dl側のbuild_pdf_metadata、2026-10-11追加)。事業会社の決算短信も
    'ixbrl_url'を持つため、有無ではなくflows/ir_kind.pyのタクソノミ判定で見分ける。REITはPDFではなくiXBRL(tse-re-t:タクソノミ)から取得する専用パイプライン
    (load_ir_disclosure_reit.py)で扱うため、ここでは除外する。除外しないと、企業向けの
    「１株当たり」「売上高」等の見出しを前提にしたこのモジュールの正規表現が、REITの
    「１口当たり」「営業収益」といった異なる見出しに対して意味のない結果（ほぼ全列
    NULL）を出し、cleansed__ir_disclosure__kessan_tanshinを無駄に汚染してしまう。"""
    return meta.get("disclosure_kind") == "kessan_tanshin" and not is_reit_ixbrl_url(meta.get("ixbrl_url"))


def _is_kessan_tanshin_json(path: Path) -> bool:
    try:
        meta = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    return isinstance(meta, dict) and _is_kessan_tanshin_meta(meta)


def disk_dates(lake_root: Path, docs: IrDocs | None = None) -> set[str]:
    """レイクにir-disclosure-dlのkessan_tanshinメタデータJSONが存在する日
    (raw/{yyyy}/{mm}/{dd}/*/*.json のうちdisclosure_kind=kessan_tanshinを含む日)。
    docs(lake_ir_index.load_ir_docs)を渡せばレイクを読み直さない。"""
    docs = docs or load_ir_docs(lake_root)
    return {d.date for d in docs.docs if _is_kessan_tanshin_meta(d.meta)}


def _is_valid_part(path: Path) -> bool:
    """part.parquetが存在し、かつ空でないか(load_jpx_stq.pyと同じ理由:
    電源断でrenameだけ完了し中身が定着しなかった0バイトファイル対策)。"""
    return path.exists() and path.stat().st_size > 0


def landing_logged_dates(landing_root: Path) -> set[str]:
    return set(landing_docid_index(landing_root / "ir_disclosure_kessan_facts"))


def lake_docids_by_date(lake_root: Path, docs: IrDocs | None = None) -> dict[str, set[str]]:
    """レイクの事業会社の決算短信(メタデータJSONがkessan_tanshinで、対応するPDFがあるもの。
    load_oneが取り込む対象と同じ)のdocidを、日付ごとに返す。"""
    docs = docs or load_ir_docs(lake_root)
    out: dict[str, set[str]] = {}
    for d in docs.docs:
        if d.has_pdf and _is_kessan_tanshin_meta(d.meta):
            out.setdefault(d.date, set()).add(d.docid)
    return out


def landing_docids(landing_root: Path, date: str) -> set[str]:
    """landing/ir_disclosure_kessan_facts/file_date=<date> に取り込み済みのdocid。"""
    return landing_parquet_docids(landing_root / "ir_disclosure_kessan_facts", date)


def landing_parquet_docids(table_dir: Path, date: str) -> set[str]:
    """table_dir/file_date=<date> に取り込み済みのdocid。読めないParquet(破損)は空集合(=未取り込み扱い)。"""
    path = table_dir / f"file_date={date}" / "part.parquet"
    try:
        tbl = pq.read_table(path, columns=["docid"])
    except (OSError, pa.ArrowException, KeyError):
        return set()
    return {d for d in tbl.column("docid").to_pylist() if d}


def complete_dates(lake_root: Path, landing_root: Path, docs: IrDocs | None = None) -> set[str]:
    """landingに取り込み済みで、かつレイクのその日の決算短信がすべて含まれている日付。

    パーティションの存在だけで取り込み済みとみなすと、取り込み後にレイクへ追加された文書
    (決算短信バックフィルの昇格分、finance-dwh Issue #113)が再取り込みされない。そのため、
    レイクのdocidがlandingに全て揃っている日だけを完了とする。

    レイクの書類一覧はlake_ir_index.load_ir_docs(レイクの目録があれば目録)、landingのdocidは
    lake_ir_index.landing_docid_index(変わったパーティションだけ読み直す控え)から得る。"""
    landed = landing_docid_index(landing_root / "ir_disclosure_kessan_facts")
    lake = lake_docids_by_date(lake_root, docs)
    return {d for d, ids in landed.items() if lake.get(d, set()) <= ids}


def recent_dates(today: datetime.date, days: int) -> set[str]:
    return {(today - datetime.timedelta(days=i)).isoformat() for i in range(days + 1)}


def _dates_to_load(lake_root: Path, landing_root: Path, docs: IrDocs | None) -> set[str]:
    docs = docs or load_ir_docs(lake_root)  # レイクの一覧は1回だけ作る
    return disk_dates(lake_root, docs) - complete_dates(lake_root, landing_root, docs)


def recent_dates_to_load(
    lake_root: Path, landing_root: Path, today: datetime.date, lookback: int, docs: IrDocs | None = None
) -> list[str]:
    return sorted(_dates_to_load(lake_root, landing_root, docs) & recent_dates(today, lookback))


def backlog_dates_to_load(
    lake_root: Path, landing_root: Path, today: datetime.date, lookback: int, docs: IrDocs | None = None
) -> list[str]:
    return sorted(_dates_to_load(lake_root, landing_root, docs) - recent_dates(today, lookback))


def _atomic_write_parquet(tbl: pa.Table, out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    tmp_path = out_dir / "part.parquet.tmp"
    final_path = out_dir / "part.parquet"
    con = duckdb.connect()
    try:
        con.execute(f"COPY (SELECT * FROM tbl) TO '{tmp_path.as_posix()}' (FORMAT PARQUET)")
    finally:
        con.close()
    with open(tmp_path, "rb") as f:
        os.fsync(f.fileno())
    tmp_path.replace(final_path)
    dir_fd = os.open(out_dir, os.O_RDONLY)
    try:
        os.fsync(dir_fd)
    finally:
        os.close(dir_fd)


def _day_dir(lake_root: Path, date: str) -> Path:
    yyyy, mm, dd = date.split("-")
    return lake_root / "ir-disclosure-dl" / "raw" / yyyy / mm / dd


def _kessan_pdf_paths(lake_root: Path, date: str) -> list[tuple[Path, dict[str, str]]]:
    """対象日のkessan_tanshin PDFパスと、対応するメタデータJSONの中身を返す。"""
    out: list[tuple[Path, dict[str, str]]] = []
    for json_path in sorted(_day_dir(lake_root, date).glob("*/*.json")):
        if not _is_kessan_tanshin_json(json_path):
            continue
        pdf_path = json_path.with_suffix(".pdf")
        if not pdf_path.exists():
            continue
        meta = json.loads(json_path.read_text(encoding="utf-8"))
        out.append((pdf_path, meta))
    return out


def load_one(lake_root: Path, landing_root: Path, date: str) -> int:
    """1日ぶんを処理し、landing.ir_disclosure_kessan_text /
    landing.ir_disclosure_kessan_facts へ書く。戻り値は処理したPDF件数。"""
    pdfs = _kessan_pdf_paths(lake_root, date)

    docids: list[str] = []
    texts: list[str] = []
    facts: list[facts_stage.FactRow] = []
    for pdf_path, meta in pdfs:
        docid = pdf_path.stem
        title = meta.get("jpx_title") or meta.get("tdnet_title") or ""
        edinet_code = meta.get("edinet_code")
        sec_code = meta.get("sec_code")
        text = pdf_stage.extract_text(pdf_path)
        docids.append(docid)
        texts.append(text)
        facts.append(facts_stage.run(text, docid, title, edinet_code=edinet_code, sec_code=sec_code))

    text_tbl = pa.table({
        "file_date": pa.array([date] * len(docids), type=pa.string()),
        "docid": pa.array(docids, type=pa.string()),
        "text": pa.array(texts, type=pa.string()),
    })
    _atomic_write_parquet(text_tbl, landing_root / "ir_disclosure_kessan_text" / f"file_date={date}")

    loaded_at = datetime.datetime.now(datetime.timezone.utc).isoformat()
    facts_data: dict[str, list[str | None]] = {
        col: [getattr(r, col) for r in facts] for col in facts_stage.FACT_COLUMNS
    }
    facts_data["file_date"] = [date] * len(facts)
    facts_data["_loaded_at"] = [loaded_at] * len(facts)
    facts_tbl = pa.table({col: pa.array(vals, type=pa.string()) for col, vals in facts_data.items()})
    _atomic_write_parquet(facts_tbl, landing_root / "ir_disclosure_kessan_facts" / f"file_date={date}")

    return len(pdfs)


_Logger = logging.Logger | logging.LoggerAdapter[logging.Logger]


def _load_dates(
    dates: list[str],
    lake_root: Path,
    landing_root: Path,
    logger: _Logger,
    time_budget_seconds: float = 0.0,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, int]:
    """datesを先頭から順に取り込む。time_budget_seconds>0なら、経過がそれに達した時点で
    打ち切り、残りの日数を"remaining"で返す(日付単位で再開できるため、次回に持ち越せる)。
    予算の判定は1日ぶんの取り込みの前に行うので、最大で1日ぶん超過しうる。"""
    total = 0
    done = 0
    started = clock()
    for date in dates:
        if time_budget_seconds > 0 and clock() - started >= time_budget_seconds:
            break
        rows = load_one(lake_root, landing_root, date)
        total += rows
        done += 1
        logger.info(f"  {date}: {rows} 件")
    remaining = len(dates) - done
    if remaining:
        logger.info(f"  時間予算({time_budget_seconds:.0f}秒)に達したため残り{remaining}日は次回以降に持ち越し")
    return {"dates": done, "rows": total, "remaining": remaining}


@task
def load_ir_disclosure_kessan_recent() -> dict[str, int]:
    """landing/ir_disclosure_kessan_text, landing/ir_disclosure_kessan_facts の
    うち、直近LOOKBACK_DAYS日分(保証枠)を最新化する。dbt buildより前に実行する。"""
    logger = get_run_logger()
    lake_root = Path(LAKE_ROOT)
    landing_root = Path(LANDING_ROOT)
    today = datetime.datetime.now(JST).date()
    started = time.monotonic()
    docs = load_ir_docs(lake_root)
    dates = recent_dates_to_load(lake_root, landing_root, today, LOOKBACK_DAYS, docs)
    head = ", ".join(dates[:3]) + (" ..." if len(dates) > 3 else "")
    logger.info(
        f"ir_disclosure_kessan 取り込み対象(直近{LOOKBACK_DAYS}日): {len(dates)} 日 [{head}] "
        f"(判定 {time.monotonic() - started:.1f}秒、レイクの一覧: {docs.source})"
    )
    return _load_dates(dates, lake_root, landing_root, logger)


@task
def load_ir_disclosure_kessan_backlog() -> dict[str, int]:
    """landing/ir_disclosure_kessan_text, landing/ir_disclosure_kessan_facts の
    うち、直近LOOKBACK_DAYS日より前のバックログを最新化する。dbt build/レポート/
    Slack通知より後に実行する。"""
    logger = get_run_logger()
    lake_root = Path(LAKE_ROOT)
    landing_root = Path(LANDING_ROOT)
    today = datetime.datetime.now(JST).date()
    started = time.monotonic()
    docs = load_ir_docs(lake_root)
    # 新しい日付から取り込む(時間予算で打ち切っても、直近の分が先に反映される)
    dates = sorted(backlog_dates_to_load(lake_root, landing_root, today, LOOKBACK_DAYS, docs), reverse=True)
    head = ", ".join(dates[:3]) + (" ..." if len(dates) > 3 else "")
    budget = BACKLOG_TIME_BUDGET_SECONDS
    logger.info(
        f"ir_disclosure_kessan 取り込み対象(バックログ): {len(dates)} 日 [{head}] "
        f"時間予算={'無制限' if budget <= 0 else f'{budget:.0f}秒'} "
        f"(判定 {time.monotonic() - started:.1f}秒、レイクの一覧: {docs.source})"
    )
    return _load_dates(dates, lake_root, landing_root, logger, budget)
