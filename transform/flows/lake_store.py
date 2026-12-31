"""レイク(finance-lake)の原本の読み口。`LAKE_BACKEND=fs|s3` で切り替える。

- fs(既定): これまでどおり `LAKE_ROOT` 配下のファイルを読む。
- s3: ikutylake の RustFS を S3 API で読む。原本の一覧はバケット `lake-runs` の実行記録
  (finance-lake common/lakestore/lakestore/runlog.py)を全部読んで作る。同じ(bucket, key)は
  後の実行の記録が正しい(移行計画6章)。

呼ぶ側は「バケット」と「キー」で原本を指す。キーは今の `{サービス}/raw/` からの相対パスと同じ
(jquants-validate は `raw/` が無い)。
"""

from __future__ import annotations

import atexit
import contextlib
import hashlib
import json
import os
import sqlite3
import tempfile
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, cast

RUNS_BUCKET = "lake-runs"
RECORD_VERSION = 1
DEFAULT_REGION = "us-east-1"

# バケット → fs のときのディレクトリ(LAKE_ROOT からの相対パス)
FS_DIRS = {
    "edinet": "edinet-dl/raw",
    "jpx-daily-pdf": "jpx-daily-pdf-dl/raw",
    "ir-disclosure": "ir-disclosure-dl/raw",
    "jquants": "jquants-dl/raw",
    "mufg-corporate-actions": "mufg-corporate-actions/raw",
    "jquants-validate": "jquants-validate",
}


class LakeError(Exception):
    """レイクを正しく読めない(記録が読めない、中身が記録と違う等)。"""


class S3Client(Protocol):
    """boto3 の S3 クライアントのうち、ここで使う操作(読み取りだけ)。"""

    def get_object(self, **kwargs: Any) -> Any: ...

    def get_paginator(self, operation_name: Any) -> Any: ...


class Lake(Protocol):
    def children(self, bucket: str, prefix: str = "") -> list[str]:
        """prefix("" か "/" で終わる)直下の名前(ディレクトリとファイル)を昇順で返す。"""
        ...

    def exists(self, bucket: str, key: str) -> bool: ...

    def read(self, bucket: str, key: str) -> bytes:
        """原本の中身。無ければ FileNotFoundError。"""
        ...

    def local_path(self, bucket: str, key: str) -> contextlib.AbstractContextManager[Path]:
        """原本をパスで読みたい呼び出し向け。with を抜けた後はパスを使わない。"""
        ...


def lake_backend(env: Mapping[str, str] | None = None) -> str:
    env = os.environ if env is None else env
    backend = env.get("LAKE_BACKEND") or "fs"
    if backend not in ("fs", "s3"):
        raise ValueError(f"LAKE_BACKEND は fs か s3: {backend!r}")
    return backend


def _check_prefix(prefix: str) -> None:
    if prefix and (not prefix.endswith("/") or prefix.startswith("/") or ".." in prefix.split("/")):
        raise ValueError(f"bad prefix: {prefix!r}")


def _check_key(key: str) -> None:
    if not key or key.startswith("/") or key.endswith("/") or ".." in key.split("/"):
        raise ValueError(f"bad key: {key!r}")


class FsLake:
    def __init__(self, root: Path) -> None:
        self.root = root

    def _base(self, bucket: str) -> Path:
        return self.root / FS_DIRS[bucket]

    def _path(self, bucket: str, key: str) -> Path:
        _check_key(key)
        return self._base(bucket) / key

    def children(self, bucket: str, prefix: str = "") -> list[str]:
        _check_prefix(prefix)
        base = self._base(bucket) / prefix
        if not base.is_dir():
            return []
        return sorted(p.name for p in base.iterdir())

    def exists(self, bucket: str, key: str) -> bool:
        return self._path(bucket, key).is_file()

    def read(self, bucket: str, key: str) -> bytes:
        return self._path(bucket, key).read_bytes()

    @contextlib.contextmanager
    def local_path(self, bucket: str, key: str) -> Iterator[Path]:
        path = self._path(bucket, key)
        if not path.is_file():
            raise FileNotFoundError(path)
        yield path


@dataclass(frozen=True)
class LakeRecord:
    """実行記録にある1オブジェクト。"""

    bucket: str
    key: str
    size_bytes: int
    sha256: str
    kind: str
    doc_id: str
    file_date: str
    entity_code: str | None
    writer_meta: dict[str, Any] | None
    members: list[dict[str, Any]] | None


class S3Lake:
    """実行記録から作った索引(一時ファイルの SQLite)を引き、原本は S3 API で取る。"""

    def __init__(self, client: S3Client, index_path: Path) -> None:
        self.client = client
        self.db = sqlite3.connect(index_path, check_same_thread=False)
        self.db.execute(
            "CREATE TABLE objects (bucket TEXT, key TEXT, size_bytes INTEGER, sha256 TEXT, kind TEXT,"
            " doc_id TEXT, file_date TEXT, entity_code TEXT, writer_meta TEXT, members TEXT,"
            " PRIMARY KEY (bucket, key)) WITHOUT ROWID"
        )
        self._load()

    def close(self) -> None:
        self.db.close()

    def _get(self, bucket: str, key: str) -> bytes:
        body: bytes = self.client.get_object(Bucket=bucket, Key=key)["Body"].read()
        return body

    def _record_keys(self) -> list[str]:
        keys = [
            item["Key"]
            for page in self.client.get_paginator("list_objects_v2").paginate(Bucket=RUNS_BUCKET)
            for item in page.get("Contents", [])
            if item["Key"].endswith(".jsonl") and not item["Key"].startswith("_")
        ]
        # ファイル名は run_id(開始時刻が先頭)なので、実行の順に並ぶ。
        return sorted(keys, key=lambda k: k.rsplit("/", 1)[-1])

    def _load(self) -> None:
        for record_key in self._record_keys():
            # 1つでも読めなければ止める(欠けた一覧で取り込みを進めない)。
            try:
                self._add(self._get(RUNS_BUCKET, record_key))
            except (ValueError, KeyError, TypeError, sqlite3.Error) as e:
                raise LakeError(f"実行記録を読めない: {record_key} ({e})") from e
        self.db.commit()

    def _add(self, data: bytes) -> None:
        for line in data.decode("utf-8").splitlines():
            r = json.loads(line)
            if r["v"] != RECORD_VERSION:
                raise ValueError(f"unknown record version: {r['v']}")
            if r["type"] != "object":
                continue
            meta, members = r["writer_meta"], r["members"]
            self.db.execute(
                "INSERT OR REPLACE INTO objects VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    r["bucket"], r["key"], r["size_bytes"], r["sha256"], r["kind"], r["doc_id"],
                    r["file_date"], r["entity_code"],
                    None if meta is None else json.dumps(meta, ensure_ascii=False),
                    None if members is None else json.dumps(members, ensure_ascii=False),
                ),
            )

    def record(self, bucket: str, key: str) -> LakeRecord | None:
        _check_key(key)
        row = self.db.execute("SELECT * FROM objects WHERE bucket = ? AND key = ?", (bucket, key)).fetchone()
        if row is None:
            return None
        bucket_, key_, size, sha256, kind, doc_id, file_date, entity_code, meta, members = row
        return LakeRecord(
            bucket_, key_, size, sha256, kind, doc_id, file_date, entity_code,
            None if meta is None else json.loads(meta),
            None if members is None else json.loads(members),
        )

    def records(self, bucket: str, prefix: str = "") -> Iterator[LakeRecord]:
        """prefix の下のオブジェクトの記録をキー順に返す。"""
        _check_prefix(prefix)
        query = "SELECT key FROM objects WHERE bucket = ? AND key >= ? AND key < ? ORDER BY key"
        for (key,) in self.db.execute(query, (bucket, prefix, prefix + "\U0010ffff")).fetchall():
            record = self.record(bucket, key)
            assert record is not None
            yield record

    def children(self, bucket: str, prefix: str = "") -> list[str]:
        _check_prefix(prefix)
        names: list[str] = []
        start = prefix
        while True:
            row = self.db.execute(
                "SELECT key FROM objects WHERE bucket = ? AND key >= ? ORDER BY key LIMIT 1", (bucket, start)
            ).fetchone()
            if row is None or not row[0].startswith(prefix):
                return sorted(names)
            name, slash, _ = row[0][len(prefix):].partition("/")
            names.append(name)
            # ディレクトリなら中のキーをまとめて飛ばす("0" は "/" の次の文字)。
            start = prefix + name + ("0" if slash else "\0")

    def exists(self, bucket: str, key: str) -> bool:
        return self.record(bucket, key) is not None

    def read(self, bucket: str, key: str) -> bytes:
        record = self.record(bucket, key)
        if record is None:
            raise FileNotFoundError(f"{bucket}/{key}")
        # 通信の失敗(OSError)を、呼ぶ側の「壊れたファイルは読み飛ばす」に巻き込ませない。
        try:
            data = self._get(bucket, key)
        except OSError as e:
            raise LakeError(f"取得できない: {bucket}/{key} ({e})") from e
        if hashlib.sha256(data).hexdigest() != record.sha256:
            raise LakeError(f"中身が実行記録と違う: {bucket}/{key}")
        return data

    @contextlib.contextmanager
    def local_path(self, bucket: str, key: str) -> Iterator[Path]:
        data = self.read(bucket, key)
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / key.rsplit("/", 1)[-1]
            path.write_bytes(data)
            yield path


def s3_client(env: Mapping[str, str]) -> S3Client:
    """LAKE_S3_* の環境変数から作る。AWS_*(レポート公開用の本物のAWS)とは別の鍵。"""
    import boto3
    from botocore.config import Config

    client: object = boto3.client(
        "s3",
        endpoint_url=env["LAKE_S3_ENDPOINT"],
        region_name=env.get("LAKE_S3_REGION") or DEFAULT_REGION,
        aws_access_key_id=env["LAKE_S3_ACCESS_KEY_ID"],
        aws_secret_access_key=env["LAKE_S3_SECRET_ACCESS_KEY"],
        config=Config(s3={"addressing_style": "path"}, retries={"mode": "standard", "max_attempts": 5}),
    )
    return cast(S3Client, client)


def read_text(lake: Lake, bucket: str, key: str, errors: str = "strict") -> str:
    """UTF-8 の原本を、Path.read_text と同じく改行を LF にそろえて読む。"""
    text = lake.read(bucket, key).decode("utf-8", errors=errors)
    return text.replace("\r\n", "\n").replace("\r", "\n")


def day_dirs(lake: Lake, bucket: str, prefix: str = "") -> Iterator[tuple[str, str]]:
    """prefix の下の {yyyy}/{mm}/{dd}/ を (日付 YYYY-MM-DD, その日の prefix) で返す。"""
    for year in lake.children(bucket, prefix):
        if not (year.isdigit() and len(year) == 4):
            continue
        for month in lake.children(bucket, f"{prefix}{year}/"):
            if not month.isdigit():
                continue
            for day in lake.children(bucket, f"{prefix}{year}/{month}/"):
                if day.isdigit():
                    yield f"{year}-{month}-{day}", f"{prefix}{year}/{month}/{day}/"


# s3 の索引は実行記録を全部読んで作るので、プロセス(=日次フロー1回)の中で1つを使い回す。
# レイクの取り込みは変換より前に終わる前提で、途中では読み直さない。
_shared_s3: S3Lake | None = None


def _shared_s3_lake(env: Mapping[str, str]) -> S3Lake:
    global _shared_s3
    if _shared_s3 is None:
        work = tempfile.TemporaryDirectory()
        _shared_s3 = S3Lake(s3_client(env), Path(work.name) / "lake_index.db")
        atexit.register(work.cleanup)
    return _shared_s3


@contextlib.contextmanager
def open_lake(lake_root: Path, env: Mapping[str, str] | None = None) -> Iterator[Lake]:
    env = os.environ if env is None else env
    if lake_backend(env) == "fs":
        yield FsLake(lake_root)
        return
    yield _shared_s3_lake(env)
