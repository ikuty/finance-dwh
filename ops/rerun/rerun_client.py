"""GitHub Actions side: re-run daily jobs on the Mac Mini over SSH (tailnet).

Run by .github/workflows/finance-dwh-rerun.yml on a GitHub-hosted runner that has
joined the tailnet (same as finance-dwh-deploy.yml):

    python3 ops/rerun/rerun_client.py --jobs transform,mart-transfer

Flow:
  1. refuse inside the daily window (the Mac Mini's own 04:00-06:00 run).
  2. wait until systemd on the Mac Mini has finished booting.
  3. for each job in order: start it (or wait for a run already going), wait for the
     end, print the tail of its journal. Stop at the first failure.

The Mac Mini side only accepts `ready / start / status / log` from the restricted
`dwhrerun` user (ops/rerun/dwh-rerun-gate, dwh-rerun-helper). Power is not handled
here: the Mac Mini must be up (finance-tools' power workflow, run before this one).
stdlib only.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, time as dtime
from typing import Callable, Protocol
from zoneinfo import ZoneInfo

JOB_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,39}", re.ASCII)
SAFE_TOKEN_RE = re.compile(r"[a-z0-9-]{1,64}", re.ASCII)
INVOCATION_RE = re.compile(r"[0-9a-f]{32}", re.ASCII)
WINDOW_RE = re.compile(r"(\d{2}):(\d{2})-(\d{2}):(\d{2})", re.ASCII)
RUNNING_ACTIVE_STATES = {"activating", "deactivating", "reloading"}
TZ = ZoneInfo("Asia/Tokyo")


class RemoteError(Exception):
    pass


class Remote(Protocol):
    def call(self, *args: str) -> str: ...


class SshRemote:
    """ssh <options> <user>@<host> <args...>; the Mac Mini's ForceCommand only accepts plain words."""

    def __init__(self, target: str, key: str, known_hosts: str, timeout_s: float = 90):
        self.target, self.key, self.known_hosts, self.timeout_s = target, key, known_hosts, timeout_s

    def argv(self, *args: str) -> list[str]:
        for a in args:
            if not SAFE_TOKEN_RE.fullmatch(a):
                raise ValueError(f"unsafe argument: {a!r}")
        return ["ssh", "-i", self.key, "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes",
                "-o", f"UserKnownHostsFile={self.known_hosts}", "-o", "StrictHostKeyChecking=yes",
                "-o", "ConnectTimeout=15", "-o", "ServerAliveInterval=10",
                "-o", "ServerAliveCountMax=3", self.target, " ".join(args)]

    def call(self, *args: str) -> str:
        argv = self.argv(*args)
        try:
            res = subprocess.run(argv, capture_output=True, text=True, timeout=self.timeout_s,
                                 stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            raise RemoteError(f"ssh {' '.join(args)}: timed out") from None
        if res.returncode != 0:
            raise RemoteError(f"ssh {' '.join(args)}: exit {res.returncode}: "
                              f"{(res.stderr or res.stdout).strip()[:300]}")
        return res.stdout


@dataclass
class JobResult:
    job: str
    invocation: str = ""
    joined: bool = False          # a run was already going; we waited for it instead of starting one
    result: str = ""              # systemd Result (success, exit-code, ...) or our own reason
    exit_status: str = ""
    started_at: str = ""
    finished_at: str = ""
    log: str = ""

    @property
    def ok(self) -> bool:
        return self.result == "success"


@dataclass
class Report:
    jobs: list[str]
    notes: list[str] = field(default_factory=list)
    results: list[JobResult] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return len(self.results) == len(self.jobs) and all(r.ok for r in self.results)

    def markdown(self) -> str:
        lines = [f"### rerun: {'成功' if self.ok else '失敗'}", ""]
        lines += [f"- {n}" for n in self.notes]
        if self.results:
            lines += ["", "| job | 結果 | 開始 | 終了 | invocation |", "|---|---|---|---|---|"]
            for r in self.results:
                mark = "（実行中の回を待った）" if r.joined else ""
                lines.append(f"| {r.job} | {r.result or '-'}{mark} | {r.started_at or '-'} | "
                             f"{r.finished_at or '-'} | `{r.invocation or '-'}` |")
        skipped = self.jobs[len(self.results):]
        if skipped:
            lines += ["", f"実行しなかった job: {', '.join(skipped)}"]
        for r in self.results:
            if r.log:
                lines += ["", f"<details><summary>{r.job} のログ（末尾）</summary>", "",
                          "```", r.log.rstrip(), "```", "</details>"]
        return "\n".join(lines) + "\n"


def parse_kv(text: str) -> dict[str, str]:
    out = {}
    for line in text.splitlines():
        k, sep, v = line.partition("=")
        if sep:
            out[k.strip()] = v.strip()
    return out


def parse_window(spec: str) -> tuple[dtime, dtime]:
    m = WINDOW_RE.fullmatch(spec)
    if not m:
        raise ValueError(f"bad window: {spec!r} (expected HH:MM-HH:MM)")
    h1, m1, h2, m2 = (int(x) for x in m.groups())
    return dtime(h1, m1), dtime(h2, m2)


def in_window(now: dtime, window: tuple[dtime, dtime]) -> bool:
    start, end = window
    return start <= now < end if start <= end else (now >= start or now < end)


class Runner:
    def __init__(self, remote: Remote, *, job_timeout_s: float = 5400,
                 ready_timeout_s: float = 300, poll_s: float = 15, log_lines: int = 40,
                 daily_window: tuple[dtime, dtime] | None = None,
                 now: Callable[[], datetime] = lambda: datetime.now(TZ),
                 sleep: Callable[[float], None] = time.sleep,
                 monotonic: Callable[[], float] = time.monotonic,
                 echo: Callable[[str], None] = print):
        self.remote = remote
        self.job_timeout_s, self.ready_timeout_s = job_timeout_s, ready_timeout_s
        self.poll_s, self.log_lines, self.daily_window = poll_s, log_lines, daily_window
        self.now, self.sleep, self.monotonic, self.echo = now, sleep, monotonic, echo

    def wait_ready(self) -> str:
        deadline = self.monotonic() + self.ready_timeout_s
        while True:
            try:
                state = self.remote.call("ready").strip()
            except RemoteError as e:
                state = f"ssh error: {e}"
            if state in ("running", "degraded"):
                return state
            if self.monotonic() >= deadline:
                raise RemoteError(f"Mac Mini に届かないか、起動が終わっていません（最後の応答: {state}）")
            self.sleep(10)

    def run_job(self, job: str) -> JobResult:
        r = JobResult(job)
        try:
            word, _, inv = self.remote.call("start", job).strip().partition(" ")
        except RemoteError as e:
            r.result = f"start failed: {e}"
            return r
        if word not in ("started", "already-running") or not INVOCATION_RE.fullmatch(inv):
            r.result = f"unexpected answer: {word} {inv}"[:200]
            return r
        r.invocation, r.joined = inv, word == "already-running"
        self.echo(f"{job}: {'joined the run already going' if r.joined else 'started'}, invocation {inv}")

        deadline = self.monotonic() + self.job_timeout_s
        misses = 0
        while True:
            self.sleep(self.poll_s)
            try:
                st = parse_kv(self.remote.call("status", job))
                misses = 0
            except RemoteError as e:
                misses += 1
                self.echo(f"{job}: status check failed ({misses}): {e}")
                if misses >= 5:
                    r.result = "lost contact with the Mac Mini"
                    return r
                continue
            if st.get("InvocationID") != inv:
                r.result = "another run replaced this one"
                return r
            r.started_at = st.get("ExecMainStartTimestamp", "")
            running = st.get("ActiveState") in RUNNING_ACTIVE_STATES or st.get("SubState") == "running"
            if not running:
                r.result = st.get("Result", "") or "unknown"
                r.exit_status = st.get("ExecMainStatus", "")
                r.finished_at = st.get("ExecMainExitTimestamp", "")
                break
            if self.monotonic() >= deadline:
                r.result = f"still running after {self.job_timeout_s / 60:g} min (left running)"
                break
        if self.log_lines > 0:
            try:
                r.log = self.remote.call("log", job, inv, str(self.log_lines))
            except RemoteError as e:
                r.log = f"(could not read the log: {e})"
        self.echo(f"{job}: {r.result} (exit {r.exit_status or '-'})")
        return r

    def run(self, jobs: list[str]) -> Report:
        for j in jobs:
            if not JOB_RE.fullmatch(j):
                raise ValueError(f"bad job name: {j!r}")
        rep = Report(jobs)
        if self.daily_window and in_window(self.now().time(), self.daily_window):
            w = self.daily_window
            rep.notes.append(f"日次ジョブの時間帯（{w[0]:%H:%M}-{w[1]:%H:%M} JST）なので実行しませんでした")
            return rep
        try:
            rep.notes.append(f"Mac Mini の起動状態: {self.wait_ready()}")
            for job in jobs:
                res = self.run_job(job)
                rep.results.append(res)
                if not res.ok:
                    break
        except RemoteError as e:
            rep.notes.append(f"中断: {e}")
        return rep


def one_line(text: str, limit: int = 300) -> str:
    return " ".join(text.split())[:limit]


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="rerun_client")
    p.add_argument("--jobs", required=True, help="comma-separated job names, run in order")
    p.add_argument("--target", default=os.environ.get("RERUN_TARGET", ""), help="user@host")
    p.add_argument("--key", default=os.environ.get("RERUN_KEY_FILE", ""))
    p.add_argument("--known-hosts", default=os.environ.get("RERUN_KNOWN_HOSTS_FILE", ""))
    p.add_argument("--timeout-min", type=int, default=90, help="per job")
    p.add_argument("--log-lines", type=int, default=0)
    p.add_argument("--daily-window", default="03:30-06:15", help="HH:MM-HH:MM JST; empty to disable")
    a = p.parse_args(argv)

    jobs = [j.strip() for j in a.jobs.split(",") if j.strip()]
    if not jobs or not a.target or not a.key or not a.known_hosts \
            or not 1 <= a.timeout_min <= 600 or not 0 <= a.log_lines <= 500:
        p.error("bad arguments")
    try:
        window = parse_window(a.daily_window) if a.daily_window else None
    except ValueError as e:
        p.error(str(e))

    runner = Runner(SshRemote(a.target, a.key, a.known_hosts), job_timeout_s=a.timeout_min * 60,
                    log_lines=a.log_lines, daily_window=window,
                    echo=lambda m: print(m, flush=True))
    # Mac Mini output (logs, error text) is printed below: keep GitHub from reading
    # "::command::" lines in it until we are done.
    stop = os.urandom(16).hex()
    print(f"::stop-commands::{stop}", flush=True)
    try:
        rep = runner.run(jobs)
    except ValueError as e:
        print(f"::{stop}::")
        print("::error::" + one_line(str(e)))
        return 1
    md = rep.markdown()
    print(md)
    print(f"::{stop}::")
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write(md)
    if not rep.ok:
        failed = next((r for r in rep.results if not r.ok), None)
        why = f"{failed.job}: {failed.result}" if failed else "; ".join(rep.notes[-1:])
        print(f"::error::rerun did not succeed ({one_line(why)})")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
