"""wait_for_lake.py の単体テスト(時計と S3 は偽物)。"""

from __future__ import annotations

import datetime
import io
import json
from pathlib import Path
from typing import Any

from flows.wait_for_lake import JST, wait_for_lake
from report.run_report import DbtOutcome, generate_report

S3_ENV = {"LAKE_BACKEND": "s3"}
KEY = "_status/2027-01-05.json"


class FakeClock:
    def __init__(self, hour: int, minute: int) -> None:
        self.time = datetime.datetime(2027, 1, 5, hour, minute, tzinfo=JST)
        self.slept = 0.0

    def now(self) -> datetime.datetime:
        return self.time

    def sleep(self, seconds: float) -> None:
        self.slept += seconds
        self.time += datetime.timedelta(seconds=seconds)


class FakeS3:
    """clock が appears_at を過ぎてから、今日の印が読める。"""

    def __init__(self, clock: FakeClock, body: bytes | None, appears_after_s: float = 0) -> None:
        self.clock, self.body, self.appears_after_s = clock, body, appears_after_s
        self.keys: list[str] = []

    def get_object(self, **kwargs: Any) -> Any:
        self.keys.append(kwargs["Key"])
        if self.body is None or self.clock.slept < self.appears_after_s:
            raise KeyError(kwargs["Key"])
        return {"Body": io.BytesIO(self.body)}

    def get_paginator(self, operation_name: Any) -> Any:
        raise AssertionError("unused")


def _run(clock: FakeClock, s3: FakeS3, env: dict[str, str] = S3_ENV) -> str | None:
    return wait_for_lake(env, client=s3, now=clock.now, sleep=clock.sleep)


def _body(status: str) -> bytes:
    return json.dumps({"v": 1, "status": status}).encode()


def test_fs_does_not_wait() -> None:
    clock = FakeClock(4, 1)
    s3 = FakeS3(clock, None)
    assert _run(clock, s3, {"LAKE_BACKEND": "fs"}) is None
    assert s3.keys == []


def test_ready_marker_returns_at_once() -> None:
    clock = FakeClock(4, 1)
    s3 = FakeS3(clock, _body("success"))
    assert _run(clock, s3) is None
    assert s3.keys == [KEY] and clock.slept == 0


def test_waits_every_30s_until_the_marker_appears() -> None:
    clock = FakeClock(4, 1)
    assert _run(clock, FakeS3(clock, _body("success"), appears_after_s=90)) is None
    assert clock.slept == 90


def test_gives_up_at_the_deadline() -> None:
    clock = FakeClock(4, 30)
    note = _run(clock, FakeS3(clock, None))
    assert note is not None and "レイク未完了" in note
    assert clock.time == datetime.datetime(2027, 1, 5, 5, 0, tzinfo=JST)


def test_deadline_is_configurable() -> None:
    clock = FakeClock(4, 30)
    _run(clock, FakeS3(clock, None), {**S3_ENV, "LAKE_WAIT_DEADLINE": "04:40"})
    assert clock.slept == 600


def test_does_not_wait_after_the_deadline() -> None:
    clock = FakeClock(14, 0)
    assert _run(clock, FakeS3(clock, None)) is not None
    assert clock.slept == 0


def test_waits_at_most_one_hour_when_run_at_night() -> None:
    clock = FakeClock(0, 30)
    assert _run(clock, FakeS3(clock, None)) is not None
    assert clock.slept == 3600


def test_failed_check_proceeds_with_a_note() -> None:
    clock = FakeClock(4, 1)
    note = _run(clock, FakeS3(clock, _body("failed")))
    assert note is not None and "lake-check" in note
    assert clock.slept == 0


def test_unreadable_marker_counts_as_not_ready() -> None:
    clock = FakeClock(4, 59)
    note = _run(clock, FakeS3(clock, b"{"))
    assert note is not None and "レイク未完了" in note


def test_note_appears_in_report_and_summary(tmp_path: Path) -> None:
    html, summary = generate_report(
        DbtOutcome(ok=True, passed=1, warned=0, errored=0, skipped=0, duration_s=1.0),
        cleansed_root=str(tmp_path), mart_root=str(tmp_path), intermediate_root=str(tmp_path),
        lake_note="⚠️ レイク未完了 <x>",
    )
    assert "⚠️ レイク未完了 &lt;x&gt;" in html
    assert "レイク未完了" not in summary  # Slack の要約には build_report が足す
