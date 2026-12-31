"""lake_store.py の単体テスト(fs は一時ディレクトリ、s3 はメモリ上の偽クライアント)。"""

from __future__ import annotations

import hashlib
import io
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from flows import lake_store


class FakeS3:
    def __init__(self) -> None:
        self.objects: dict[tuple[str, str], bytes] = {}

    def get_object(self, **kwargs: Any) -> Any:
        return {"Body": io.BytesIO(self.objects[(kwargs["Bucket"], kwargs["Key"])])}

    def get_paginator(self, operation_name: Any) -> Any:
        objects = self.objects

        class Paginator:
            def paginate(self, Bucket: str) -> Iterator[dict[str, Any]]:
                for key in sorted(k for b, k in objects if b == Bucket):
                    yield {"Contents": [{"Key": key}]}

        return Paginator()


def _object(bucket: str, key: str, data: bytes, **extra: Any) -> dict[str, Any]:
    return {
        "v": 1, "type": "object", "bucket": bucket, "key": key, "size_bytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest(), "kind": "pdf", "doc_id": "d", "file_date": "2026-01-05",
        "entity_code": None, "writer_meta": None, "members": None, **extra,
    }


def _put_run(s3: FakeS3, service: str, run_id: str, objects: list[tuple[dict[str, Any], bytes]]) -> None:
    lines = [o for o, _ in objects] + [{"v": 1, "type": "run", "run_id": run_id}]
    s3.objects[("lake-runs", f"{service}/2026/01/05/{run_id}.jsonl")] = "".join(
        json.dumps(line) + "\n" for line in lines
    ).encode()
    for record, data in objects:
        s3.objects[(record["bucket"], record["key"])] = data


KEYS = [
    "2026/01/05/E00001/pdf/S100AAAA.pdf",
    "2026/01/05/E00001/csv/S100AAAA.zip",
    "2026/01/05/E00002/pdf/S100BBBB.pdf",
    "2026/01/06/E00001/pdf/S100CCCC.pdf",
    "response/2026/01/05/20260105T040000000000.json",
]


@pytest.fixture(params=["fs", "s3"])
def lake(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[lake_store.Lake]:
    if request.param == "fs":
        for key in KEYS:
            path = tmp_path / "edinet-dl" / "raw" / key
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(key.encode())
        yield lake_store.FsLake(tmp_path)
        return
    s3 = FakeS3()
    _put_run(s3, "edinet-dl", "20260105T040000-aaaa", [(_object("edinet", k, k.encode()), k.encode()) for k in KEYS])
    index = lake_store.S3Lake(s3, tmp_path / "index.db")
    yield index
    index.close()


def test_children(lake: lake_store.Lake) -> None:
    assert lake.children("edinet") == ["2026", "response"]
    assert lake.children("edinet", "2026/01/") == ["05", "06"]
    assert lake.children("edinet", "2026/01/05/") == ["E00001", "E00002"]
    assert lake.children("edinet", "2026/01/05/E00001/") == ["csv", "pdf"]
    assert lake.children("edinet", "2026/01/05/E00001/pdf/") == ["S100AAAA.pdf"]
    assert lake.children("edinet", "2025/") == []


def test_read(lake: lake_store.Lake) -> None:
    key = KEYS[0]
    assert lake.exists("edinet", key)
    assert not lake.exists("edinet", "2026/01/05/E00001/pdf/none.pdf")
    assert lake.read("edinet", key) == key.encode()
    with lake.local_path("edinet", key) as path:
        assert path.name == "S100AAAA.pdf"
        assert path.read_bytes() == key.encode()
    with pytest.raises(FileNotFoundError):
        lake.read("edinet", "2026/01/05/E00001/pdf/none.pdf")


def test_s3_later_run_wins(tmp_path: Path) -> None:
    s3 = FakeS3()
    # サービス名の順ではなく run_id の順で後勝ちになる
    _put_run(s3, "a-later", "20260106T040000-bbbb", [(_object("ir-disclosure", "k.pdf", b"new", writer_meta={"title": "決算短信"}), b"new")])
    _put_run(s3, "z-earlier", "20260105T040000-aaaa", [(_object("ir-disclosure", "k.pdf", b"old"), b"old")])
    s3.objects[("ir-disclosure", "k.pdf")] = b"new"  # 原本は後の実行の中身
    s3.objects[("lake-runs", "_status/2026-01-06.json")] = b"not a record"
    lake = lake_store.S3Lake(s3, tmp_path / "index.db")
    assert lake.read("ir-disclosure", "k.pdf") == b"new"
    record = lake.record("ir-disclosure", "k.pdf")
    assert record is not None and record.writer_meta == {"title": "決算短信"}
    lake.close()


def test_s3_unreadable_record_stops(tmp_path: Path) -> None:
    s3 = FakeS3()
    s3.objects[("lake-runs", "svc/2026/01/05/20260105T040000-aaaa.jsonl")] = b"{broken"
    with pytest.raises(lake_store.LakeError):
        lake_store.S3Lake(s3, tmp_path / "index.db")


def test_s3_content_differs_from_record(tmp_path: Path) -> None:
    s3 = FakeS3()
    _put_run(s3, "svc", "20260105T040000-aaaa", [(_object("jquants", "k.json", b"recorded"), b"other")])
    lake = lake_store.S3Lake(s3, tmp_path / "index.db")
    with pytest.raises(lake_store.LakeError):
        lake.read("jquants", "k.json")
    lake.close()


def test_backend(tmp_path: Path) -> None:
    assert lake_store.lake_backend({}) == "fs"
    assert lake_store.lake_backend({"LAKE_BACKEND": ""}) == "fs"
    with pytest.raises(ValueError):
        lake_store.lake_backend({"LAKE_BACKEND": "S3"})
    with lake_store.open_lake(tmp_path, {}) as lake:
        assert isinstance(lake, lake_store.FsLake)


def test_day_dirs(lake: lake_store.Lake) -> None:
    assert list(lake_store.day_dirs(lake, "edinet")) == [("2026-01-05", "2026/01/05/"), ("2026-01-06", "2026/01/06/")]
    assert list(lake_store.day_dirs(lake, "edinet", "response/")) == [("2026-01-05", "response/2026/01/05/")]
