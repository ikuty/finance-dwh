"""landing/ir_disclosure_reit_ixbrl_facts のうち、period_endが現在のタイトル解析と違う書類を
含む日付のパーティションを、レイクの保存済みiXBRL・メタデータJSONから作り直す一回限りの移行
スクリプト(finance-dwh Issue #170 項目4)。

背景: REIT決算短信のタイトル表記ゆれ(「平成29年８月期」「2025年2期」「2024年 2月期」等)に
対応する前に書いたパーティションは、期末日(period_end)がNULLの書類を含む。これらは
マートの元になる intermediate__edinet__reit_financial_facts で期末日が無く結合できず、
決算短信のiXBRLがあるのにマートの1口当たり指標が空になっていた。タイトル解析を直した
(load_ir_disclosure_reit.parse_reit_fiscal_year_end)ので、対象の日付だけ load_one で
作り直す。

- 保存済みのperiod_endが現在のタイトル解析の結果と同じ日付は何もしない(再実行しても安全)。
  対象は、NULLが埋まる書類と、中間決算短信の期末日が変わる書類(通期と同じ日付に誤って
  なっていた)を含む日付。
- --dry-run: 書かずに、作り直す日付数と、埋まる/変わる/取れないままの書類数を報告する。
- 書き込みは load_one と同じ(一時ファイル→renameの原子的置換)。

実行例(Mac Mini、finance-dwh-transformコンテナ内):
    python -m flows.reextract_ir_disclosure_reit_period_end --dry-run
    python -m flows.reextract_ir_disclosure_reit_period_end
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
from typing import Any

import duckdb

from flows import load_ir_disclosure_reit as loader
from flows.lake_ir_index import BUCKET
from flows.lake_store import Lake, open_lake, read_text

LAKE_ROOT = os.environ.get("LAKE_ROOT", "/lake")
LANDING_ROOT = os.environ.get("LANDING_ROOT", "/data/landing")


def _expected_period_end(lake: Lake, key: str, meta: dict[str, Any], date: str) -> str | None:
    html = read_text(lake, BUCKET, key, errors="ignore")
    return loader.resolve_period_end(html, meta.get("jpx_title") or "", date)


def dates_needing_update(lake: Lake, landing_root: Path) -> list[str]:
    """保存済みのperiod_endが現在のタイトル解析の結果と違う書類、またはlandingに無い書類を
    含む日付(YYYY-MM-DD)。(NULLが埋まる書類、中間決算短信・年の誤記の期末日が変わる書類、
    レイクのファイルを取り直して増えた書類)"""
    out: list[str] = []
    base = landing_root / "ir_disclosure_reit_ixbrl_facts"
    for part in sorted(base.glob("file_date=*/part.parquet")):
        date = part.parent.name.removeprefix("file_date=")
        con = duckdb.connect()
        try:
            stored = dict(
                con.execute(
                    "SELECT docid, any_value(period_end) FROM read_parquet(?, hive_partitioning=false) GROUP BY docid",
                    [str(part)],
                ).fetchall()
            )
        finally:
            con.close()
        for key, meta in loader._reit_ixbrls(lake, date):
            docid = Path(key).stem
            expected = _expected_period_end(lake, key, meta, date)
            # landingに無い書類（レイクのファイルを後から取り直した分）も作り直す対象
            if docid not in stored or stored[docid] != expected:
                out.append(date)
                break
    return out


def summarize(lake: Lake, landing_root: Path, dates: list[str]) -> tuple[int, int, int]:
    """作り直す日付内の書類について、(NULLが埋まる件数, 値が変わる件数, 取れないままの件数)。
    landingに無い書類は件数に含めない(新規追加分)。"""
    filled = changed = unresolved = 0
    for date in dates:
        con = duckdb.connect()
        try:
            stored = dict(
                con.execute(
                    "SELECT docid, any_value(period_end) FROM read_parquet(?, hive_partitioning=false) GROUP BY docid",
                    [str(landing_root / "ir_disclosure_reit_ixbrl_facts" / f"file_date={date}" / "part.parquet")],
                ).fetchall()
            )
        finally:
            con.close()
        for key, meta in loader._reit_ixbrls(lake, date):
            docid = Path(key).stem
            new = _expected_period_end(lake, key, meta, date)
            old = stored.get(docid)
            if new is None:
                unresolved += 1
            elif old is None and docid in stored:
                filled += 1
            elif old != new and docid in stored:
                changed += 1
    return filled, changed, unresolved


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    landing_root = Path(LANDING_ROOT)
    with open_lake(Path(LAKE_ROOT)) as lake:
        dates = dates_needing_update(lake, landing_root)
        filled, changed, unresolved = summarize(lake, landing_root, dates)
        print(
            f"対象日付 {len(dates)} 日: 期末日が埋まる書類 {filled} 件、期末日が変わる書類 {changed} 件、"
            f"取れないままの書類 {unresolved} 件"
        )
        if args.dry_run:
            return
        for date in dates:
            loader.load_one(lake, landing_root, date)
        print("完了")


if __name__ == "__main__":
    main()
