"""lake_mirror.py の単体テスト(偽の S3 と実行記録)。"""

from __future__ import annotations

import json
from pathlib import Path

import duckdb

from flows import lake_mirror
from flows.lake_store import S3Lake
from test_lake_store import FakeS3, _object, _put_run


def _response(doc_id: str) -> bytes:
    return json.dumps({"results": [{"docID": doc_id}]}).encode()


def test_sync_copies_what_dbt_reads(tmp_path: Path) -> None:
    s3 = FakeS3()
    files = {
        ("edinet", "response/2026/01/05/20260105T040000000000.json"): _response("old"),
        ("edinet", "response/2026/01/05/20260106T040000000000.json"): _response("new"),
        ("edinet", "2026/01/05/E00001/pdf/S100AAAA.pdf"): b"pdf",
        ("jquants", "2026/01/05/daily_quotes.json"): b'{"data": [1]}',
        ("jquants", "2026/01/05/listed_master.json"): b'{"data": [2]}',
        ("jquants-validate", "fins_summary/2026-01-05.json"): b'{"data": [3]}',
    }
    _put_run(s3, "svc", "20260106T040000-aaaa", [(_object(b, k, data), data) for (b, k), data in files.items()])
    lake = S3Lake(s3, tmp_path / "index.db")
    dest = tmp_path / "mirror"

    assert lake_mirror.sync(lake, dest) == {"files": 4, "fetched": 4}

    assert sorted(p.relative_to(dest).as_posix() for p in dest.rglob("*") if p.is_file()) == [
        "edinet-dl/raw/response/2026/01/05/document_list.json",
        "jquants-dl/raw/2026/01/05/daily_quotes.json",
        "jquants-dl/raw/2026/01/05/listed_master.json",
        "jquants-validate/fins_summary/2026-01-05.json",
    ]
    # dbt の raw__edinet_document_index と同じ glob で、最後に取った応答が読める
    pattern = f"{dest.as_posix()}/edinet-dl/raw/response/*/*/*/document_list.json"
    rows = duckdb.connect().execute(f"select unnest(results, recursive := true) from read_json_auto('{pattern}')")
    assert rows.fetchall() == [("new",)]

    # 中身が記録と同じものは取り直さない。壊れた写しは取り直す。
    assert lake_mirror.sync(lake, dest) == {"files": 4, "fetched": 0}
    (dest / "jquants-dl/raw/2026/01/05/daily_quotes.json").write_bytes(b"broken")
    assert lake_mirror.sync(lake, dest) == {"files": 4, "fetched": 1}
    lake.close()
