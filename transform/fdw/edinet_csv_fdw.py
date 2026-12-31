#!/usr/bin/env python3
"""レイクの EDINET CSV（type=5、UTF-16LE・タブ区切り）を走査し、全書類の明細行を
取り出す。DuckDB 自身の CSV パーサーは EDINET の長大なテキストブロック（引用符付き
フィールドが数万文字に及ぶ）で解析エラーになることを実機で確認したため、この
stdlib（csv モジュール）実装で明細をパースしてから DuckDB に渡す
（`transform/flows/load_edinet.py` が `run()` を import して使う。詳細は
docs/raw_landing_design.md）。

レイク上のキー（バケット edinet。fs では {LAKE_ROOT}/edinet-dl/raw/ の下）:
    {yyyy}/{mm}/{dd}/{edinetCode}/csv/{docID}/{name}.csv.gz   （Mac Mini）
    {yyyy}/{mm}/{dd}/{edinetCode}/csv/{docID}.zip             （ikutylake）

CSV は EDINET の仕様どおり「BOM 付き UTF-16LE・CRLF・タブ区切り・全フィールドを
ダブルクォートで囲む・固定 9 列」。値にはテキストブロック（改行を含む長文）が入りうるため、
行単位のテキスト処理ではなく csv モジュールでパースする。

単体スクリプトとしても実行できる（手動確認・デバッグ用。stdout は 12 列の CSV、
全フィールドをクォート、行終端 LF）:
    file_date, edinet_code, doc_id,
    element_id, item_name, context_id, relative_year, consolidated_individual,
    period_instant, unit_id, unit, value

使い方:
    python3 edinet_csv_fdw.py [LAKE_ROOT]                      # 全期間
    python3 edinet_csv_fdw.py [LAKE_ROOT] --date 2026-09-10    # その日だけ

`--date` を付けると走査をその日の配下だけに絞る（load_edinet.py は
常にこの形で日付単位に呼ぶ）。

破損ファイル（gzip・zip でない、途中で切れている等）は stderr に警告を出して読み飛ばし、
走査全体は止めない（1 ファイルの不整合で全体が読めなくなるのを避ける）。
"""

from __future__ import annotations

import argparse
import csv
import gzip
import io
import re
import signal
import sys
import zipfile
import zlib
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Protocol, cast

DEFAULT_LAKE_ROOT = "/lake"
BUCKET = "edinet"
# zip の中の CSV はこのディレクトリにある(edinet-dl は展開するときに外していた)。
ZIP_PREFIX = "XBRL_TO_CSV/"

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# EDINET CSV の明細列数（要素ID/項目名/コンテキストID/相対年度/連結・個別/期間・時点/
# ユニットID/単位/値）。
N_DATA_COLS = 9

# 出力の全列（provenance 3 列 + 明細 9 列）。load_edinet.py の Parquet 書き出しと
# 列順を一致させること。
OUTPUT_HEADER = [
    "file_date",
    "edinet_code",
    "doc_id",
    "element_id",
    "item_name",
    "context_id",
    "relative_year",
    "consolidated_individual",
    "period_instant",
    "unit_id",
    "unit",
    "value",
]


class RowWriter(Protocol):
    """csv.writer 互換の最小インターフェース（テストから差し替え可能にするため）。"""

    def writerow(self, row: list[str]) -> object: ...


class Source(Protocol):
    """レイクの読み口のうち、ここで使う操作(flows/lake_store.py の Lake)。"""

    def children(self, bucket: str, prefix: str = "") -> list[str]: ...

    def read(self, bucket: str, key: str) -> bytes: ...


@dataclass(frozen=True)
class CsvObject:
    """CSV が入った1オブジェクト。zip(1書類ぶん)か、csv.gz(1ファイル)。"""

    file_date: str
    edinet_code: str
    doc_id: str
    key: str


def _day_prefixes(source: Source, date: str | None) -> Iterator[tuple[str, str]]:
    """(YYYY-MM-DD, "yyyy/mm/dd/") を日付順に返す。date を渡すとその日だけ。"""
    if date is not None:
        yield date, date.replace("-", "/") + "/"
        return
    for year in source.children(BUCKET):
        if not (year.isdigit() and len(year) == 4):
            continue
        for month in source.children(BUCKET, f"{year}/"):
            for day in source.children(BUCKET, f"{year}/{month}/"):
                yield f"{year}-{month}-{day}", f"{year}/{month}/{day}/"


def iter_csv_objects(source: Source, date: str | None = None) -> Iterator[CsvObject]:
    """EDINET CSV のオブジェクトを (日付, edinetCode, docID, ファイル名) の順に列挙する。

    {yyyy}/{mm}/{dd}/{edinetCode}/csv/ の下は、次のどちらか。
    - {docID}/{name}.csv.gz : 今の Mac Mini の形(移行で zip に作り直せなかった書類も)
    - {docID}.zip           : ikutylake の形(届いた zip、移行で作り直した zip)
    """
    for file_date, day in _day_prefixes(source, date):
        for code in source.children(BUCKET, day):
            base = f"{day}{code}/csv/"
            for entry in source.children(BUCKET, base):
                if entry.endswith(".zip"):
                    yield CsvObject(file_date, code, entry.removesuffix(".zip"), base + entry)
                    continue
                for name in source.children(BUCKET, f"{base}{entry}/"):
                    if name.endswith(".csv.gz"):
                        yield CsvObject(file_date, code, entry, f"{base}{entry}/{name}")


def _iter_rows(binary: IO[bytes]) -> Iterator[list[str]]:
    """EDINET CSV のバイト列を読み、ヘッダを除いた明細行(9列に正規化済み)を yield する。"""
    with io.TextIOWrapper(binary, encoding="utf-16", newline="") as fh:
        reader = csv.reader(fh, delimiter="\t", quotechar='"')
        next(reader, None)  # ヘッダ行を捨てる
        for row in reader:
            if not row:
                continue
            yield normalize_row(row)


def _zip_csv_names(archive: zipfile.ZipFile) -> list[str]:
    """zip の中の CSV を、展開して置いた場合(接頭辞を外して .gz)と同じ順で返す。"""
    names = [
        n
        for n in archive.namelist()
        if n.endswith(".csv") and "/" not in n.removeprefix(ZIP_PREFIX)
    ]
    return sorted(names, key=lambda n: n.removeprefix(ZIP_PREFIX) + ".gz")


def iter_object_rows(data: bytes, key: str) -> Iterator[list[str]]:
    """1オブジェクトの中身から明細行を yield する。"""
    if not key.endswith(".zip"):
        yield from _iter_rows(cast(IO[bytes], gzip.GzipFile(fileobj=io.BytesIO(data))))
        return
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        for name in _zip_csv_names(archive):
            yield from _iter_rows(archive.open(name))


def normalize_row(row: list[str]) -> list[str]:
    """明細行を必ず 9 列にそろえる。

    - 9 列ちょうど: そのまま
    - 不足: 空文字で右詰め（値の欠落を握りつぶさないため読み飛ばさない）
    - 超過: クォート外に漏れたタブが原因とみなし、余りを最終列へ連結して戻す
    """
    if len(row) == N_DATA_COLS:
        return row
    if len(row) < N_DATA_COLS:
        return row + [""] * (N_DATA_COLS - len(row))
    return row[: N_DATA_COLS - 1] + ["\t".join(row[N_DATA_COLS - 1 :])]


def iter_data_rows(path: Path) -> Iterator[list[str]]:
    """1 つの .csv.gz を開き、ヘッダを除いた明細行（9 列に正規化済み）を yield する。"""
    with gzip.open(path, mode="rt", encoding="utf-16", newline="") as fh:
        reader = csv.reader(fh, delimiter="\t", quotechar='"')
        next(reader, None)  # ヘッダ行を捨てる
        for row in reader:
            if not row:
                continue
            yield normalize_row(row)


def run(source: Source, out: RowWriter, date: str | None = None) -> int:
    """走査して out へ書き出す。戻り値は読み飛ばした破損オブジェクト・ファイル数。"""
    skipped = 0
    for obj in iter_csv_objects(source, date):
        try:
            data = source.read(BUCKET, obj.key)
            for row in iter_object_rows(data, obj.key):
                out.writerow([obj.file_date, obj.edinet_code, obj.doc_id, *row])
        except BrokenPipeError:
            raise  # 下流がパイプを閉じた。読み飛ばしとして数えず即座に抜ける。
        except (OSError, EOFError, UnicodeError, ValueError, csv.Error, zipfile.BadZipFile, zlib.error) as e:
            print(f"warning: skip {obj.key}: {e}", file=sys.stderr)
            skipped += 1
    return skipped


def _restore_default_sigpipe() -> None:
    """単体スクリプトとして実行したとき、下流（例: `| head`）が読み切らずにパイプを
    閉じても SIGPIPE で素直に終了させる。既定の Python 動作
    （BrokenPipeError → 終了コード 120）を避ける（load_edinet.py 経由の import では
    パイプを使わないため無関係。file_fdw 時代に実機で踏んだ不具合への対処を残置）。"""
    if hasattr(signal, "SIGPIPE"):
        signal.signal(signal.SIGPIPE, signal.SIG_DFL)


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="EDINET CSV をレイクから平坦化して stdout へ")
    parser.add_argument("lake_root", nargs="?", default=DEFAULT_LAKE_ROOT)
    parser.add_argument("--date", help="'YYYY-MM-DD'。指定日だけを走査する")
    args = parser.parse_args(argv[1:])
    if args.date is not None and not _DATE_RE.match(args.date):
        parser.error(f"--date は YYYY-MM-DD 形式で: {args.date!r}")
    return args


def main(argv: list[str]) -> int:
    _restore_default_sigpipe()
    args = _parse_args(argv)
    writer = csv.writer(sys.stdout, quoting=csv.QUOTE_ALL, lineterminator="\n")
    # 単体スクリプトとして実行すると sys.path は fdw/ だけになるので、flows の親を足す。
    sys.path.append(str(Path(__file__).resolve().parents[1]))
    from flows.lake_store import FsLake

    try:
        skipped = run(FsLake(Path(args.lake_root)), writer, args.date)
    except BrokenPipeError:
        # 下流（例: `| head`）がパイプを閉じた。SIGPIPE 相当として静かに終わる。
        return 0
    if skipped:
        print(f"warning: {skipped} 個の CSV を読み飛ばした", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
