"""lake_ir_index.py(レイクの書類一覧・landingの取り込み済みdocidの索引)の単体テスト。

レイクの目録(finance-lake ir-disclosure-dl の manifest/raw-YYYY-MM.jsonl と _built.json)は、
レイク側の scripts/manifest.py が書く形式をここで模す。"""

from __future__ import annotations

import datetime
import json
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from flows import lake_ir_index as idx
from flows import load_ir_disclosure_forecast_revision as forecast
from flows import load_ir_disclosure_kessan as kessan
from flows import load_ir_disclosure_reit as reit
from flows.lake_store import FsLake, S3Lake
from test_lake_store import FakeS3, _object, _put_run

REIT_IXBRL = "081220260917537732_tse-anrejpsm-32690-20260917332690-ixbrl.htm"


def put_doc(
    lake: Path, date: str, code: str, docid: str, kind: str = "kessan_tanshin",
    ixbrl: str | None = None, pdf: bool = True,
) -> dict[str, Any]:
    company = lake / "ir-disclosure-dl" / "raw" / Path(*date.split("-")) / code
    company.mkdir(parents=True, exist_ok=True)
    if pdf:
        (company / f"{docid}.pdf").write_bytes(b"%PDF")
    if ixbrl:
        (company / ixbrl).write_bytes(b"<html/>")
    meta: dict[str, Any] = {
        "edinet_code": code, "company_name": "テスト", "disclosure_kind": kind,
        "ixbrl_url": f"https://www2.jpx.co.jp/disc/32690/{ixbrl}" if ixbrl else None,
    }
    (company / f"{docid}.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    return meta


def write_manifest(lake: Path, docs: list[idx.IrDoc], built: bool = True) -> Path:
    """レイク側 manifest.py rebuild と同じ形式で目録を書く。"""
    mdir = lake / "ir-disclosure-dl" / "manifest"
    mdir.mkdir(parents=True, exist_ok=True)
    for d in docs:
        line = {"v": 1, "date": d.date, "edinet_code": d.edinet_code, "docid": d.docid,
                "files": sorted(d.files), "meta": d.meta}
        with open(mdir / f"raw-{d.date[:7]}.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(line, ensure_ascii=False) + "\n")
    if built:
        (mdir / "_built.json").write_text('{"v": 1}')
    return mdir


def manifest_from_scan(lake: Path) -> None:
    write_manifest(lake, idx.load_ir_docs(FsLake(lake)).docs)


def forbid_json_reads(monkeypatch: pytest.MonkeyPatch) -> None:
    """レイクのメタデータJSONを開いたら失敗させる(目録だけで判定できていることの確認)。"""
    original = Path.read_text

    def guarded(self: Path, *args: Any, **kwargs: Any) -> str:
        if "/raw/" in self.as_posix() and self.suffix == ".json":
            raise AssertionError(f"レイクのJSONを開いた: {self}")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", guarded)


def make_landing(table_dir: Path, date: str, docids: list[str]) -> Path:
    out = table_dir / f"file_date={date}"
    out.mkdir(parents=True, exist_ok=True)
    path = out / "part.parquet"
    pq.write_table(pa.table({"docid": pa.array(docids, type=pa.string())}), path)
    return path


# --- レイクの書類一覧 ----------------------------------------------------------------------


def test_scan_without_manifest(tmp_path: Path) -> None:
    meta = put_doc(tmp_path, "2026-09-17", "E1", "docA")
    put_doc(tmp_path, "2026-09-17", "E2", "docR", ixbrl=REIT_IXBRL)
    put_doc(tmp_path, "2026-09-18", "E3", "docNoPdf", pdf=False)
    raw = tmp_path / "ir-disclosure-dl" / "raw"
    (raw / "2026" / "09" / "18" / "E3" / "broken.json").write_text("{x")
    (raw / "2026" / "09" / "18" / "E3" / "list.json").write_text("[]")
    (raw / "2026" / "09" / "18" / "E4").mkdir()
    (raw / "2026" / "09" / "18" / "E4" / "half.pdf").write_bytes(b"%PDF")  # JSON無し=書きかけ
    (raw / "tmp" / "01" / "01" / "E1").mkdir(parents=True)  # 年でないディレクトリは見ない

    got = idx.load_ir_docs(FsLake(tmp_path))

    assert got.source == "scan"
    by_id = {d.docid: d for d in got.docs}
    assert set(by_id) == {"docA", "docR", "docNoPdf"}
    assert by_id["docA"] == idx.IrDoc("2026-09-17", "E1", "docA", meta, frozenset({"docA.pdf", "docA.json"}))
    assert by_id["docR"].files == {"docR.pdf", "docR.json", REIT_IXBRL}
    assert not by_id["docNoPdf"].has_pdf


def test_no_lake_is_empty(tmp_path: Path) -> None:
    assert idx.load_ir_docs(FsLake(tmp_path)) == idx.IrDocs([], "scan")


def test_manifest_is_used_without_opening_lake_json(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    put_doc(tmp_path, "2026-09-17", "E1", "docA")
    put_doc(tmp_path, "2026-09-18", "E2", "docB", kind="forecast_revision")
    manifest_from_scan(tmp_path)
    expected = sorted(idx.load_ir_docs(FsLake(tmp_path)).docs, key=lambda d: d.docid)
    forbid_json_reads(monkeypatch)

    got = idx.load_ir_docs(FsLake(tmp_path))

    assert got.source == "manifest"
    assert sorted(got.docs, key=lambda d: d.docid) == expected


def test_manifest_without_built_marker_is_ignored(tmp_path: Path) -> None:
    put_doc(tmp_path, "2026-09-17", "E1", "docA")
    write_manifest(tmp_path, [], built=False)
    assert idx.load_ir_docs(FsLake(tmp_path)).source == "scan"


def test_manifest_last_line_wins_and_broken_lines_are_skipped(tmp_path: Path) -> None:
    put_doc(tmp_path, "2026-09-17", "E1", "docA")
    old = idx.IrDoc("2026-09-17", "E1", "docA", {"disclosure_kind": "other"}, frozenset({"docA.json"}))
    new = idx.IrDoc("2026-09-17", "E1", "docA", {"disclosure_kind": "kessan_tanshin"}, frozenset({"docA.pdf", "docA.json"}))
    mdir = write_manifest(tmp_path, [old, new])
    with open(mdir / "raw-2026-09.jsonl", "a", encoding="utf-8") as f:
        f.write('{"date": "2026-09-19", "edin')  # 電源断で書きかけの最終行
        f.write('\n{"date": "2026-09-19"}\n')  # 必要なキーが無い行

    got = idx.load_ir_docs(FsLake(tmp_path))

    assert got.docs == [new] and got.source == "manifest"


def test_days_missing_from_manifest_are_scanned(tmp_path: Path) -> None:
    put_doc(tmp_path, "2026-09-17", "E1", "docA")
    manifest_from_scan(tmp_path)
    put_doc(tmp_path, "2026-09-18", "E2", "docNew")  # 目録対応前のコードで書かれた日
    put_doc(tmp_path, "2026-09-17", "E3", "docLate")  # 既知の日に後から足された書類(verifyで検出する範囲)

    got = idx.load_ir_docs(FsLake(tmp_path))

    assert got.source == "manifest+scan(1日)"
    assert {d.docid for d in got.docs} == {"docA", "docNew"}


def test_run_cache_reads_lake_once(tmp_path: Path) -> None:
    put_doc(tmp_path, "2026-09-17", "E1", "docA")
    idx.enable_run_cache()
    try:
        first = idx.load_ir_docs(FsLake(tmp_path))
        put_doc(tmp_path, "2026-09-18", "E2", "docB")  # フローの途中でレイクは変わらない前提
        assert idx.load_ir_docs(FsLake(tmp_path)) is first
    finally:
        idx.disable_run_cache()
    assert {d.docid for d in idx.load_ir_docs(FsLake(tmp_path)).docs} == {"docA", "docB"}


def test_unreadable_manifest_dir_falls_back_to_scan(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    put_doc(tmp_path, "2026-09-17", "E1", "docA")
    manifest_from_scan(tmp_path)

    def boom(*args: Any, **kwargs: Any) -> Any:
        raise OSError("io error")

    monkeypatch.setattr(idx, "open", boom, raising=False)
    got = idx.load_ir_docs(FsLake(tmp_path))
    assert got.source == "scan" and [d.docid for d in got.docs] == ["docA"]


# --- landing の取り込み済みdocid ------------------------------------------------------------


def test_landing_index_reuses_unchanged_partitions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    table = tmp_path / "landing" / "t"
    make_landing(table, "2026-09-17", ["a", "b"])
    make_landing(table, "2026-09-18", [])
    empty = table / "file_date=2026-09-19"
    empty.mkdir()
    (empty / "part.parquet").write_bytes(b"")  # 0バイトは未取り込み
    (table / "file_date=2026-09-20").mkdir()  # part.parquet無し
    (table / "stray.txt").write_text("x")

    first = idx.landing_docid_index(table)
    assert first == {"2026-09-17": {"a", "b"}, "2026-09-18": frozenset()}
    assert (tmp_path / "landing" / "_docid_index" / "t.json").is_file()

    reads: list[Path] = []
    original = idx._read_docids

    def counting(p: Path) -> list[str] | None:
        reads.append(p)
        return original(p)

    monkeypatch.setattr(idx, "_read_docids", counting)
    assert idx.landing_docid_index(table) == first
    assert reads == []  # 変わっていないパーティションは読み直さない

    make_landing(table, "2026-09-18", ["c"])  # 書き換え(rename で別inode)
    assert idx.landing_docid_index(table)["2026-09-18"] == {"c"}
    assert [p.parent.name for p in reads] == ["file_date=2026-09-18"]


def test_landing_index_does_not_cache_corrupt_partitions(tmp_path: Path) -> None:
    table = tmp_path / "landing" / "t"
    bad = table / "file_date=2026-09-17"
    bad.mkdir(parents=True)
    (bad / "part.parquet").write_bytes(b"not parquet")

    assert idx.landing_docid_index(table) == {"2026-09-17": frozenset()}
    make_landing(table, "2026-09-17", ["a"])
    assert idx.landing_docid_index(table) == {"2026-09-17": {"a"}}


@pytest.mark.parametrize("content", ["{broken", '{"v": 0, "parts": {}}', "[]", '{"v": 1, "parts": []}'])
def test_landing_index_ignores_bad_index_file(tmp_path: Path, content: str) -> None:
    table = tmp_path / "landing" / "t"
    make_landing(table, "2026-09-17", ["a"])
    index_file = tmp_path / "landing" / "_docid_index" / "t.json"
    index_file.parent.mkdir(parents=True)
    index_file.write_text(content)
    assert idx.landing_docid_index(table) == {"2026-09-17": {"a"}}
    assert json.loads(index_file.read_text())["v"] == 1


def test_landing_index_works_when_index_cannot_be_written(tmp_path: Path) -> None:
    table = tmp_path / "landing" / "t"
    make_landing(table, "2026-09-17", ["a"])
    (tmp_path / "landing" / "_docid_index").write_text("ここはファイル")  # ディレクトリを作れない
    assert idx.landing_docid_index(table) == {"2026-09-17": {"a"}}


def test_landing_index_missing_table(tmp_path: Path) -> None:
    assert idx.landing_docid_index(tmp_path / "nothing") == {}


# --- 各loaderの判定が、目録でも全件走査でも同じになること -------------------------------------


def _lake_for_all_loaders(lake: Path) -> None:
    put_doc(lake, "2026-09-17", "E1", "kA")
    put_doc(lake, "2026-09-17", "E2", "kB")
    put_doc(lake, "2026-09-18", "E3", "kC")
    put_doc(lake, "2026-09-18", "E4", "kNoPdf", pdf=False)
    put_doc(lake, "2026-09-19", "E5", "rA", ixbrl=REIT_IXBRL)
    put_doc(lake, "2026-09-20", "E6", "fA", kind="forecast_revision")
    put_doc(lake, "2026-09-20", "E7", "fB", kind="forecast_revision")


@pytest.mark.parametrize("use_manifest", [False, True])
def test_loaders_decide_the_same_with_and_without_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, use_manifest: bool
) -> None:
    lake, landing = tmp_path / "lake", tmp_path / "landing"
    _lake_for_all_loaders(lake)
    make_landing(landing / "ir_disclosure_kessan_facts", "2026-09-17", ["kA"])  # kBが足りない
    make_landing(landing / "ir_disclosure_kessan_facts", "2026-09-18", ["kC"])
    make_landing(landing / forecast.FACTS_DIR, "2026-09-20", ["fA", "fB"])
    if use_manifest:
        manifest_from_scan(lake)
        forbid_json_reads(monkeypatch)
    today = datetime.date(2026, 9, 21)

    assert kessan.complete_dates(FsLake(lake), landing) == {"2026-09-18"}
    assert kessan.recent_dates_to_load(FsLake(lake), landing, today, lookback=7) == ["2026-09-17"]
    assert kessan.backlog_dates_to_load(FsLake(lake), landing, today, lookback=1) == ["2026-09-17"]
    assert reit.disk_dates(FsLake(lake)) == {"2026-09-19"}
    assert forecast.dates_to_load(FsLake(lake), landing, {"2026-09-17", "2026-09-20"}) == []
    assert forecast.lake_docids_by_date(FsLake(lake)) == {"2026-09-20": {"fA", "fB"}}


# --- s3(実行記録)の書類一覧 -----------------------------------------------------------------


def s3_lake_from(lake: Path, work: Path, keep_json: bool = True) -> S3Lake:
    """fs のレイクと同じファイルを、実行記録つきで偽の S3 に置く。writer_meta は PDF の記録に付ける。"""
    raw = lake / "ir-disclosure-dl" / "raw"
    s3 = FakeS3()
    objects: list[tuple[dict[str, Any], bytes]] = []
    for path in sorted(p for p in raw.rglob("*") if p.is_file()):
        if path.suffix == ".json" and not keep_json:
            continue
        meta = None
        sidecar = path.with_suffix(".json")
        if path.suffix == ".pdf" and sidecar.is_file():
            meta = json.loads(sidecar.read_text(encoding="utf-8"))
        data = path.read_bytes()
        key = path.relative_to(raw).as_posix()
        objects.append((_object("ir-disclosure", key, data, writer_meta=meta), data))
    _put_run(s3, "ir-disclosure-dl", "20260921T040000-aaaa", objects)
    return S3Lake(s3, work / "index.db")


def test_records_give_the_same_documents_as_fs(tmp_path: Path) -> None:
    lake = tmp_path / "lake"
    _lake_for_all_loaders(lake)
    fs = FsLake(lake)
    s3 = s3_lake_from(lake, tmp_path)

    got = idx.load_ir_docs(s3)

    key = lambda d: (d.date, d.edinet_code, d.docid)  # noqa: E731
    assert got.source == "records"
    assert sorted(got.docs, key=key) == sorted(idx.load_ir_docs(fs).docs, key=key)
    for date in ("2026-09-17", "2026-09-18", "2026-09-19", "2026-09-21"):
        assert idx.day_docs(s3, date) == idx.day_docs(fs, date)
    s3.close()


def test_records_without_json_files_use_writer_meta(tmp_path: Path) -> None:
    """メタデータJSONを置かなくなった後も、PDF の記録の writer_meta から書類が分かる(移行計画D6)。"""
    lake = tmp_path / "lake"
    meta = put_doc(lake, "2026-09-17", "E1", "docA")
    put_doc(lake, "2026-09-19", "E5", "rA", ixbrl=REIT_IXBRL)
    s3 = s3_lake_from(lake, tmp_path, keep_json=False)

    assert idx.day_docs(s3, "2026-09-17") == [idx.IrDoc("2026-09-17", "E1", "docA", meta, frozenset({"docA.pdf"}))]
    assert idx.day_docs(s3, "2026-09-19")[0].files == {"rA.pdf", REIT_IXBRL}
    s3.close()
