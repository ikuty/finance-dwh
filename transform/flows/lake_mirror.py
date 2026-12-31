"""`LAKE_BACKEND=s3` のとき、dbt が直接読む原本をローカルへ写す。

dbt のモデルは `{LAKE_ROOT}/...` のパスを DuckDB の glob で読む。s3 では、同じ並びのディレクトリを
`/data` の下に作って `LAKE_ROOT` をそこへ向けるので、モデルは変えない。対象は次の4つだけ。

- edinet の一覧APIの応答(日付ごとに最後に取ったものを `document_list.json` にする)
- jquants の daily_quotes.json・listed_master.json
- jquants-validate の fins_summary/*.json

中身が実行記録の sha256 と同じファイルは取り直さない。
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Iterator
from pathlib import Path

from flows.lake_store import FS_DIRS, S3Lake, day_dirs


def _targets(lake: S3Lake) -> Iterator[tuple[str, str, str]]:
    """写すものを (バケット, キー, 写し先の LAKE_ROOT からの相対パス) で返す。"""
    edinet = FS_DIRS["edinet"]
    for date, prefix in day_dirs(lake, "edinet", "response/"):
        # ファイル名は取得時刻なので、名前の最大が最後に取ったもの。
        names = [n for n in lake.children("edinet", prefix) if n.endswith(".json")]
        if names:
            yyyy, mm, dd = date.split("-")
            yield "edinet", f"{prefix}{max(names)}", f"{edinet}/response/{yyyy}/{mm}/{dd}/document_list.json"
    for _, prefix in day_dirs(lake, "jquants"):
        for name in ("daily_quotes.json", "listed_master.json"):
            if lake.exists("jquants", f"{prefix}{name}"):
                yield "jquants", f"{prefix}{name}", f"{FS_DIRS['jquants']}/{prefix}{name}"
    for name in lake.children("jquants-validate", "fins_summary/"):
        key = f"fins_summary/{name}"
        yield "jquants-validate", key, f"{FS_DIRS['jquants-validate']}/{key}"


def sync(lake: S3Lake, dest: Path) -> dict[str, int]:
    """dest へ写す。戻り値は {"files": 対象の数, "fetched": 取得した数}。"""
    files = fetched = 0
    for bucket, key, relative in _targets(lake):
        files += 1
        path = dest / relative
        record = lake.record(bucket, key)
        assert record is not None
        if path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == record.sha256:
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        # 途中で止まっても、dbt の glob に書きかけが掛からない名前にする。
        tmp = path.parent / (path.name + ".tmp")
        tmp.write_bytes(lake.read(bucket, key))
        os.replace(tmp, path)
        fetched += 1
    return {"files": files, "fetched": fetched}
