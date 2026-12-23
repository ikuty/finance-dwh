"""landing/ir_disclosure_forecast_revision_facts を、保存済みのテキストから読み直して更新する(#165)。

業績予想修正の取り込み(load_ir_disclosure_forecast_revision)は書類ごとに一度しか読まないため、
読み取り(ir_disclosure_forecast_revision_facts.parse)を直しても、取り込み済みの書類には効かない。
PDFを再度テキスト化せず、landing/ir_disclosure_forecast_revision_text のテキストを読み直し、
status・reason・forecast_period_end・dividend_forecast_annual だけを置き換える。

- 題名と開示日は既存の行のもの(取り込み時にメタデータから入れた値)を使うので、レイクは読まない。
- 結果が変わらない日付は書き込まない(何度実行しても同じ)。--dry-runなら書かずに報告だけ行う。
- 変わった書類は、docidと前後の値を表示する(読み取りの修正で狙っていない書類が変わっていないかの確認用)。
- 書き込みは load_ir_disclosure_forecast_revision と同じ、一時ファイル→renameの原子的置換。

実行例(Mac Mini、finance-dwh-transformコンテナ内。landingを書き換えるのでユーザーのOKを得てから):
    python -m flows.reextract_ir_disclosure_forecast_revision_facts --dry-run
    python -m flows.reextract_ir_disclosure_forecast_revision_facts
"""

from __future__ import annotations

import argparse
import os
from collections import Counter
from pathlib import Path

import ir_disclosure_forecast_revision_facts as facts_stage
import pyarrow as pa

from flows.load_ir_disclosure_forecast_revision import FACTS_DIR, TEXT_DIR
from flows.reextract_ir_disclosure_kessan_facts import _atomic_write_parquet, _read_parquet

LANDING_ROOT = os.environ.get("LANDING_ROOT", "/data/landing")

PARSED_COLUMNS = ["status", "reason", "forecast_period_end", "dividend_forecast_annual"]


def reextract_date(landing_root: Path, date: str, dry_run: bool = False) -> tuple[Counter[str], list[str]]:
    """1日ぶんを読み直す。(統計, 変わった書類の説明)を返す。"""
    stats: Counter[str] = Counter()
    facts_dir = landing_root / FACTS_DIR / f"file_date={date}"
    text_path = landing_root / TEXT_DIR / f"file_date={date}" / "part.parquet"
    if not text_path.exists():
        stats["no_text_dates"] += 1
        return stats, []
    rows = _read_parquet(facts_dir / "part.parquet")
    texts = {str(r["docid"]): r["text"] or "" for r in _read_parquet(text_path)}
    changes: list[str] = []
    new_rows: list[dict[str, str | None]] = []
    for old in rows:
        docid = str(old["docid"])
        if docid not in texts:
            stats["no_text_docs"] += 1
            new_rows.append(old)
            continue
        disclosed = facts_stage.disclosed_date_of({"tdnet_event_date": old.get("disclosed_date") or ""}, date)
        parsed = dict(zip(PARSED_COLUMNS, facts_stage.parse(texts[docid], old.get("title") or "", disclosed)))
        row = {**old, **parsed}
        stats["docs"] += 1
        if any(row[c] != old.get(c) for c in PARSED_COLUMNS):
            stats["changed_docs"] += 1
            stats[f"changed:{old.get('status')}->{row['status']}"] += 1
            changes.append(
                f"{date} {docid} {old.get('sec_code')}: "
                + " / ".join(f"{old.get(c)}" for c in PARSED_COLUMNS)
                + "  ->  "
                + " / ".join(f"{row[c]}" for c in PARSED_COLUMNS)
            )
        new_rows.append(row)
    if changes and not dry_run:
        cols = [*facts_stage.FACT_COLUMNS, "file_date", "_loaded_at"]
        tbl = pa.table({c: pa.array([r.get(c) for r in new_rows], type=pa.string()) for c in cols})
        _atomic_write_parquet(tbl, facts_dir)
        stats["written_dates"] += 1
    return stats, changes


def landing_dates(landing_root: Path) -> list[str]:
    base = landing_root / FACTS_DIR
    if not base.exists():
        return []
    return sorted(
        d.name.removeprefix("file_date=")
        for d in base.iterdir()
        if d.is_dir() and d.name.startswith("file_date=") and (d / "part.parquet").exists()
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    ap.add_argument("--dry-run", action="store_true", help="書き込まず、変わる書類と統計だけ報告する")
    ap.add_argument("--from-date", help="この日付以降だけ処理する(YYYY-MM-DD)")
    ap.add_argument("--to-date", help="この日付以前だけ処理する(YYYY-MM-DD)")
    args = ap.parse_args(argv)

    landing_root = Path(LANDING_ROOT)
    dates = [
        d for d in landing_dates(landing_root)
        if (not args.from_date or d >= args.from_date) and (not args.to_date or d <= args.to_date)
    ]
    total: Counter[str] = Counter()
    for date in dates:
        stats, changes = reextract_date(landing_root, date, dry_run=args.dry_run)
        total += stats
        for line in changes:
            print(f"  {line}", flush=True)
    print(f"対象 {len(dates)} 日 dry_run={args.dry_run}")
    for k in sorted(total):
        print(f"  {k}: {total[k]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
