"""ir-disclosure-dl(レイク)の書類一覧と、landingに取り込み済みのdocidの一覧を、HDDを
何万回もシークせずに得るための索引。

背景: 決算短信・業績予想修正・REITの3つの取り込みは、どの日付が取り込み済みかを判定するために、
レイクのメタデータJSON(raw/{yyyy}/{mm}/{dd}/{edinet_code}/{docid}.json)を毎回すべて開いていた
(#114の complete_dates 等)。バックフィルの昇格でJSONが約4.5万件になり、HDDでは小さなファイルを
1件ずつ開くシークが支配的になって、判定1回に約21分かかっていた(2026-12-21、日次変換の実測)。

1. レイクの書類一覧(load_ir_docs)
   - レイクの目録(finance-lake ir-disclosure-dl の manifest/raw-YYYY-MM.jsonl。書類を書いた時点で
     1書類1行を追記したもの)があれば、それを順に読むだけで一覧を作る。目録は manifest/_built.json
     (レイク側の全件走査での作り直しが済んだ印)があるときだけ信用する。
   - 目録に1件も無い日付ディレクトリが raw/ にあれば、その日だけ従来どおり走査して補う
     (年・月ディレクトリの一覧を取るだけなので、数百回の読み取りで済む)。既にある日付に後から
     書類が足された場合はここでは気づけないため、レイク側の `manifest.py verify` で検出する。
   - 目録が無い・壊れている場合は、従来どおり raw/ を全件走査する(遅いが正しい)。
   - 行の meta はメタデータJSONの中身そのもの。決算短信かREITか等の判定はこちら(各loader)で行う。

2. landingの取り込み済みdocid(landing_docid_index)
   - landing/<table>/file_date=X/part.parquet ごとのdocidを、part.parquet の(サイズ・更新時刻・
     inode)と一緒に landing/_docid_index/<table>.json へ控えておき、次回は変わったパーティション
     だけ読み直す。パーティションの一覧と stat は従来(_is_valid_part)から毎回行っていたもので、
     増えるのは控えのファイル1つの読み書きだけ。控えが無い・壊れていれば全部読み直す(従来と同じ)。
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

from flows.lake_store import FsLake, Lake, S3Lake

MANIFEST_BUILT_FILENAME = "_built.json"
DOCID_INDEX_DIRNAME = "_docid_index"
DOCID_INDEX_VERSION = 1
BUCKET = "ir-disclosure"


@dataclass(frozen=True)
class IrDoc:
    """レイクの1書類。files はその書類として raw/ に存在するファイル名(PDF・JSON・iXBRL)。"""

    date: str  # 日付ディレクトリ(YYYY-MM-DD)
    edinet_code: str
    docid: str  # メタデータJSONのファイル名(拡張子なし)。PDFと同じ
    meta: dict[str, Any]
    files: frozenset[str]

    @property
    def has_pdf(self) -> bool:
        return f"{self.docid}.pdf" in self.files


@dataclass(frozen=True)
class IrDocs:
    docs: list[IrDoc]
    source: str  # "manifest" / "manifest+scan(N日)" / "scan" / "records"(s3の実行記録)


def _raw_root(lake_root: Path) -> Path:
    return lake_root / "ir-disclosure-dl" / "raw"


def _manifest_dir(lake_root: Path) -> Path:
    return lake_root / "ir-disclosure-dl" / "manifest"


def _numeric_dirs(path: Path) -> list[Path]:
    try:
        return sorted(p for p in path.iterdir() if p.is_dir() and p.name.isdigit())
    except OSError:
        return []


def raw_day_dirs(lake_root: Path) -> dict[str, Path]:
    """raw/ の日付ディレクトリ(YYYY-MM-DD → パス)。年・月・日のディレクトリ一覧だけを読む。"""
    out: dict[str, Path] = {}
    for year in _numeric_dirs(_raw_root(lake_root)):
        if len(year.name) != 4:
            continue
        for month in _numeric_dirs(year):
            for day in _numeric_dirs(month):
                out[f"{year.name}-{month.name}-{day.name}"] = day
    return out


def scan_day(day_dir: Path, date: str) -> list[IrDoc]:
    """1日ぶんの書類を raw/ から読む(メタデータJSONを開く)。JSONが無い書類(書きかけ)は数えない。"""
    out: list[IrDoc] = []
    try:
        company_dirs = sorted(p for p in day_dir.iterdir() if p.is_dir())
    except OSError:
        return out
    for company_dir in company_dirs:
        try:
            names = frozenset(p.name for p in company_dir.iterdir())
        except OSError:
            continue
        for name in sorted(names):
            if not name.endswith(".json"):
                continue
            try:
                meta = json.loads((company_dir / name).read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if not isinstance(meta, dict):
                continue
            docid = name.removesuffix(".json")
            files = {name}
            if f"{docid}.pdf" in names:
                files.add(f"{docid}.pdf")
            ixbrl_url = meta.get("ixbrl_url")
            if isinstance(ixbrl_url, str) and ixbrl_url and ixbrl_url.rsplit("/", 1)[-1] in names:
                files.add(ixbrl_url.rsplit("/", 1)[-1])
            out.append(IrDoc(date, company_dir.name, docid, meta, frozenset(files)))
    return out


def _scan_days(days: Iterable[tuple[str, Path]]) -> list[IrDoc]:
    out: list[IrDoc] = []
    for date, day_dir in days:
        out.extend(scan_day(day_dir, date))
    return out


def read_manifest(lake_root: Path) -> list[IrDoc] | None:
    """レイクの目録を読む。_built.json が無い、または読めない行以外の理由で読めなければNone。
    同じ書類の行が複数あれば後の行が正。壊れた行(電源断で書きかけの最終行等)は飛ばす。"""
    mdir = _manifest_dir(lake_root)
    if not (mdir / MANIFEST_BUILT_FILENAME).is_file():
        return None
    latest: dict[tuple[str, str, str], IrDoc] = {}
    try:
        for path in sorted(mdir.glob("raw-*.jsonl")):
            with open(path, encoding="utf-8") as f:
                for line in f:
                    try:
                        e = json.loads(line)
                        doc = IrDoc(
                            str(e["date"]), str(e["edinet_code"]), str(e["docid"]),
                            dict(e["meta"]), frozenset(str(x) for x in e["files"]),
                        )
                    except (json.JSONDecodeError, KeyError, TypeError, ValueError):
                        continue
                    latest[(doc.date, doc.edinet_code, doc.docid)] = doc
    except OSError:
        return None
    return list(latest.values())


# --- s3(実行記録)から作る書類一覧 -----------------------------------------------------------


def key_prefix(doc: IrDoc) -> str:
    """その書類のファイルがあるディレクトリ(バケット内のキーの前半)。"""
    yyyy, mm, dd = doc.date.split("-")
    return f"{yyyy}/{mm}/{dd}/{doc.edinet_code}/"


def _docs_from_records(lake: S3Lake, prefix: str = "") -> list[IrDoc]:
    """実行記録から書類一覧を作る。メタデータは PDF の記録の writer_meta を使い、無ければ
    (移行した PDF の無い書類など)メタデータJSONを読む。JSON を置かなくなっても(移行計画D6)、
    writer_meta から書類が分かる。"""
    dirs: dict[str, dict[str, dict[str, Any] | None]] = {}
    for record in lake.records(BUCKET, prefix):
        directory, _, name = record.key.rpartition("/")
        dirs.setdefault(directory, {})[name] = record.writer_meta
    out: list[IrDoc] = []
    for directory, names in dirs.items():
        parts = directory.split("/")
        if len(parts) != 4:
            continue
        date, edinet_code = "-".join(parts[:3]), parts[3]
        docids = {n.removesuffix(".json") for n in names if n.endswith(".json")}
        docids |= {n.removesuffix(".pdf") for n, m in names.items() if n.endswith(".pdf") and m is not None}
        for docid in sorted(docids, key=lambda d: f"{d}.json"):
            meta: Any = names.get(f"{docid}.pdf")
            if meta is None:
                try:
                    meta = json.loads(lake.read(BUCKET, f"{directory}/{docid}.json"))
                except (json.JSONDecodeError, UnicodeDecodeError):
                    continue
            if not isinstance(meta, dict):
                continue
            files = {f"{docid}.json"} & names.keys()
            if f"{docid}.pdf" in names:
                files.add(f"{docid}.pdf")
            ixbrl_url = meta.get("ixbrl_url")
            if isinstance(ixbrl_url, str) and ixbrl_url and ixbrl_url.rsplit("/", 1)[-1] in names:
                files.add(ixbrl_url.rsplit("/", 1)[-1])
            out.append(IrDoc(date, edinet_code, docid, meta, frozenset(files)))
    return out


def day_docs(lake: Lake, date: str) -> list[IrDoc]:
    """1日ぶんの書類を (edinet_code, docid) の順で返す。fs では目録を使わず raw/ を読む。"""
    yyyy, mm, dd = date.split("-")
    if isinstance(lake, FsLake):
        return scan_day(_raw_root(lake.root) / yyyy / mm / dd, date)
    assert isinstance(lake, S3Lake)
    return _docs_from_records(lake, f"{yyyy}/{mm}/{dd}/")


# 日次フロー1回の間だけ使う書類一覧の控え(enable_run_cache)。決算短信・業績予想修正・REITの
# 直近分・バックログの計6回の判定で、レイクを読むのを1回にする(目録が無く全件走査になるときに効く)。
# レイクのジョブは変換より前に終わる(systemdのAfter=)ため、フローの間はレイクが変わらない前提。
_run_cache: dict[object, IrDocs] | None = None


def enable_run_cache() -> None:
    global _run_cache
    _run_cache = {}


def disable_run_cache() -> None:
    global _run_cache
    _run_cache = None


def load_ir_docs(lake: Lake) -> IrDocs:
    """レイクの書類一覧。fs は目録があれば目録(+目録に無い日付だけ走査)、無ければ全件走査。
    s3 は実行記録から作る。enable_run_cache() の後は、同じレイクについて最初の結果を使い回す。"""
    if _run_cache is None:
        return _load(lake)
    key: object = lake.root if isinstance(lake, FsLake) else lake
    hit = _run_cache.get(key)
    if hit is None:
        hit = _run_cache[key] = _load(lake)
    return hit


def _load(lake: Lake) -> IrDocs:
    if isinstance(lake, FsLake):
        return _load_ir_docs(lake.root)
    assert isinstance(lake, S3Lake)
    return IrDocs(_docs_from_records(lake), "records")


def _load_ir_docs(lake_root: Path) -> IrDocs:
    days = raw_day_dirs(lake_root)
    docs = read_manifest(lake_root)
    if docs is None:
        return IrDocs(_scan_days(sorted(days.items())), "scan")
    known = {d.date for d in docs}
    unknown = sorted((date, path) for date, path in days.items() if date not in known)
    if not unknown:
        return IrDocs(docs, "manifest")
    return IrDocs(docs + _scan_days(unknown), f"manifest+scan({len(unknown)}日)")


# --- landing の取り込み済みdocid ------------------------------------------------------------


def _signature(st: os.stat_result) -> list[int]:
    return [st.st_size, st.st_mtime_ns, st.st_ino]


def _read_docids(path: Path) -> list[str] | None:
    """part.parquet のdocid。読めない(破損)ならNone。"""
    try:
        tbl = pq.read_table(path, columns=["docid"])
    except (OSError, pa.ArrowException, KeyError):
        return None
    return sorted({d for d in tbl.column("docid").to_pylist() if d})


def _index_path(table_dir: Path) -> Path:
    return table_dir.parent / DOCID_INDEX_DIRNAME / f"{table_dir.name}.json"


def _load_index(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(data, dict) or data.get("v") != DOCID_INDEX_VERSION or not isinstance(data.get("parts"), dict):
        return {}
    parts: dict[str, Any] = data["parts"]
    return parts


def _save_index(path: Path, parts: dict[str, Any]) -> None:
    """控えを書く。書けなくても(読み取り専用等)判定自体には影響しないので黙って諦める。"""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.parent / (path.name + ".tmp")
        tmp.write_text(json.dumps({"v": DOCID_INDEX_VERSION, "parts": parts}, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
    except OSError:
        pass


def landing_docid_index(table_dir: Path) -> dict[str, frozenset[str]]:
    """table_dir(landing/<table>)の、空でない part.parquet があるパーティションごとのdocid。
    読めないParquet(破損)は空集合(=レイクに書類がある日は未取り込み扱い、従来と同じ)。"""
    out: dict[str, frozenset[str]] = {}
    if not table_dir.is_dir():
        return out
    index_path = _index_path(table_dir)
    cached = _load_index(index_path)
    fresh: dict[str, Any] = {}
    for d in table_dir.iterdir():
        if not (d.is_dir() and d.name.startswith("file_date=")):
            continue
        part = d / "part.parquet"
        try:
            st = part.stat()
        except OSError:
            continue
        if st.st_size <= 0:
            continue
        date = d.name.removeprefix("file_date=")
        sig = _signature(st)
        hit = cached.get(date)
        if isinstance(hit, dict) and hit.get("sig") == sig and isinstance(hit.get("docids"), list):
            docids: list[str] | None = [str(x) for x in hit["docids"]]
        else:
            docids = _read_docids(part)
        if docids is None:
            out[date] = frozenset()
            continue  # 破損は控えない(直ったら読み直す)
        out[date] = frozenset(docids)
        fresh[date] = {"sig": sig, "docids": docids}
    if fresh != cached:
        _save_index(index_path, fresh)
    return out
