"""ikutylake の今日の取り込みが終わるのを待つ(s3 のときだけ。移行計画3.1)。

finance-lake の lake-check は、取り込みの後に `lake-runs/_status/{日本時間の日付}.json` を置く。
その印を30秒おきに確かめる。期限(既定 05:00 JST)を過ぎたら待つのをやめ、呼ぶ側は揃っている
分だけで進める。日中や深夜の手動実行で長く待たないように、待つのは長くても1時間。
"""

from __future__ import annotations

import datetime
import json
import logging
import os
import time
from collections.abc import Callable, Mapping
from zoneinfo import ZoneInfo

from flows.lake_store import RUNS_BUCKET, S3Client, lake_backend, s3_client

JST = ZoneInfo("Asia/Tokyo")
DEFAULT_DEADLINE = "05:00"
MAX_WAIT = datetime.timedelta(hours=1)
INTERVAL_S = 30.0

logger = logging.getLogger("finance-dwh.wait_for_lake")


def _now() -> datetime.datetime:
    return datetime.datetime.now(JST)


def _status(client: S3Client, key: str) -> str | None:
    """印の status。まだ無い・読めないときは None(lake サーバーに届かない場合も含む)。"""
    try:
        body = client.get_object(Bucket=RUNS_BUCKET, Key=key)["Body"].read()
        return str(json.loads(body)["status"])
    except Exception as e:  # noqa: BLE001 - 期限までは理由を問わず待ち直す
        logger.info(f"今日の完了の印をまだ読めない: {key} ({type(e).__name__})")
        return None


def wait_for_lake(
    env: Mapping[str, str] | None = None,
    *,
    client: S3Client | None = None,
    now: Callable[[], datetime.datetime] = _now,
    sleep: Callable[[float], None] = time.sleep,
) -> str | None:
    """印があって成功なら None。そうでなければ、レポートと Slack に出す一文を返す。"""
    env = os.environ if env is None else env
    if lake_backend(env) == "fs":
        return None
    started = now()
    limit = datetime.time.fromisoformat(env.get("LAKE_WAIT_DEADLINE") or DEFAULT_DEADLINE)
    deadline = min(datetime.datetime.combine(started.date(), limit, JST), started + MAX_WAIT)
    key = f"_status/{started.date().isoformat()}.json"
    client = s3_client(env) if client is None else client
    while True:
        status = _status(client, key)
        if status == "success":
            return None
        if status is not None:
            return f"⚠️ レイクの照合(lake-check)が失敗しています ({key})"
        if now() >= deadline:
            return f"⚠️ レイク未完了: {key} がないまま、揃っている分だけで進めます"
        sleep(INTERVAL_S)
