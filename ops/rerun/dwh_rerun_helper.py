#!/usr/bin/python3 -I
"""dwh-rerun-helper: runs as root on the Mac mini (via sudo from dwh-rerun-gate).

Installed as a single file at /usr/local/bin/dwh-rerun-helper (stdlib only). It can
only touch the systemd units listed in /etc/dwh-rerun/jobs.conf, and only in these ways:

    dwh-rerun-helper ready                          -> prints `systemctl is-system-running`
    dwh-rerun-helper start  <job>                   -> "started <id>" / "already-running <id>"
    dwh-rerun-helper status <job>                   -> key=value lines (state, result, invocation, times)
    dwh-rerun-helper log    <job> <invocation> <n>  -> last n journal lines of that run

Exit codes: 0 ok, 1 error, 2 refused (bad arguments or unsafe config).
"""

from __future__ import annotations

import os
import re
import stat
import subprocess
import sys
import time
from typing import Callable, TextIO

CONFIG_PATH = "/etc/dwh-rerun/jobs.conf"
SYSTEMCTL = "/usr/bin/systemctl"
JOURNALCTL = "/usr/bin/journalctl"

JOB_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,39}", re.ASCII)
UNIT_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9@._-]{0,95}\.service", re.ASCII)
INVOCATION_RE = re.compile(r"[0-9a-f]{32}", re.ASCII)
MAX_LOG_LINES = 500
START_WAIT_S = 60.0

# States in which the unit's process is still going (a new start would only join it).
RUNNING_ACTIVE_STATES = {"activating", "deactivating", "reloading"}
STATUS_PROPS = ["ActiveState", "SubState", "Result", "ExecMainStatus", "InvocationID",
                "ExecMainStartTimestamp", "ExecMainExitTimestamp"]


class Refused(Exception):
    """Bad arguments or unsafe configuration: exit 2."""


class Failed(Exception):
    """The request was fine but systemd did not do what we asked: exit 1."""


class Systemd:
    """Thin wrapper over systemctl / journalctl (replaced by a fake in tests)."""

    def _run(self, argv: list[str], timeout: float = 30) -> str:
        res = subprocess.run(argv, capture_output=True, text=True, timeout=timeout,
                             stdin=subprocess.DEVNULL, env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"})
        if res.returncode != 0:
            raise Failed(f"{os.path.basename(argv[0])} exit {res.returncode}: {res.stderr.strip()[:300]}")
        return res.stdout

    def show(self, unit: str) -> dict[str, str]:
        out = self._run([SYSTEMCTL, "show", *[f"--property={p}" for p in STATUS_PROPS], "--", unit])
        props: dict[str, str] = {}
        for line in out.splitlines():
            key, sep, value = line.partition("=")
            if sep:
                props[key] = value
        return props

    def start(self, unit: str, restart: bool = False) -> None:
        self._run([SYSTEMCTL, "restart" if restart else "start", "--no-block", "--", unit])

    def journal(self, invocation_id: str, lines: int) -> str:
        return self._run([JOURNALCTL, "--no-pager", "--output=short-iso", f"--lines={lines}",
                          f"_SYSTEMD_INVOCATION_ID={invocation_id}"], timeout=60)

    def system_state(self) -> str:
        # is-system-running exits non-zero for "degraded" / "starting"; we only want the word.
        res = subprocess.run([SYSTEMCTL, "is-system-running"], capture_output=True, text=True,
                             timeout=30, stdin=subprocess.DEVNULL,
                             env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"})
        return res.stdout.strip() or "unknown"


def load_jobs(path: str = CONFIG_PATH, check_owner: bool = True) -> dict[str, str]:
    """Parse `<job> <unit>` lines. The file must be root-owned and not writable by others,
    because it decides which units root will start."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError as e:
        raise Refused(f"cannot read {path}: {e.strerror}") from None
    with os.fdopen(fd) as f:
        st = os.fstat(f.fileno())
        if check_owner and (st.st_uid != 0 or st.st_mode & (stat.S_IWGRP | stat.S_IWOTH)):
            raise Refused(f"{path} must be owned by root and not group/world-writable")
        text = f.read()
    jobs: dict[str, str] = {}
    for n, raw in enumerate(text.splitlines(), 1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        parts = line.split()
        if len(parts) != 2 or not JOB_RE.fullmatch(parts[0]) or not UNIT_RE.fullmatch(parts[1]):
            raise Refused(f"{path}:{n}: expected '<job> <unit>.service'")
        if parts[0] in jobs:
            raise Refused(f"{path}:{n}: duplicate job {parts[0]}")
        jobs[parts[0]] = parts[1]
    if not jobs:
        raise Refused(f"{path} lists no jobs")
    return jobs


def is_running(props: dict[str, str]) -> bool:
    return props.get("ActiveState") in RUNNING_ACTIVE_STATES or props.get("SubState") == "running"


def cmd_start(sd: Systemd, unit: str, sleep: Callable[[float], None] = time.sleep,
              monotonic: Callable[[], float] = time.monotonic,
              wait_s: float = START_WAIT_S) -> str:
    before = sd.show(unit)
    if is_running(before):
        return f"already-running {before.get('InvocationID', '')}".strip()
    # A oneshot with RemainAfterExit=yes stays "active/exited"; start would be a no-op.
    sd.start(unit, restart=before.get("ActiveState") == "active")
    old = before.get("InvocationID", "")
    deadline = monotonic() + wait_s
    while True:
        now = sd.show(unit)
        inv = now.get("InvocationID", "")
        if inv and inv != old:
            return f"started {inv}"
        if monotonic() >= deadline:
            raise Failed(f"{unit} was queued but did not start within {wait_s:g}s "
                         "(it may still start later)")
        sleep(1.0)


def cmd_status(sd: Systemd, unit: str) -> str:
    props = sd.show(unit)
    return "\n".join(f"{p}={props.get(p, '')}" for p in STATUS_PROPS)


def main(argv: list[str], sd: Systemd | None = None, config_path: str = CONFIG_PATH,
         check_owner: bool = True, out: TextIO | None = None, err: TextIO | None = None,
         sleep: Callable[[float], None] = time.sleep,
         monotonic: Callable[[], float] = time.monotonic,
         wait_s: float = START_WAIT_S) -> int:
    sd = sd or Systemd()
    out = out or sys.stdout
    err = err or sys.stderr
    try:
        if argv == ["ready"]:
            print(sd.system_state(), file=out)
            return 0
        if len(argv) < 2 or argv[0] not in ("start", "status", "log"):
            raise Refused("usage: ready | start <job> | status <job> | log <job> <invocation> <lines>")
        verb, job = argv[0], argv[1]
        if not JOB_RE.fullmatch(job):
            raise Refused("bad job name")
        jobs = load_jobs(config_path, check_owner)
        if job not in jobs:
            raise Refused(f"unknown job: {job}")
        unit = jobs[job]
        if verb == "start" and len(argv) == 2:
            print(cmd_start(sd, unit, sleep, monotonic, wait_s), file=out)
        elif verb == "status" and len(argv) == 2:
            print(cmd_status(sd, unit), file=out)
        elif verb == "log" and len(argv) == 4:
            inv, lines = argv[2], argv[3]
            if not INVOCATION_RE.fullmatch(inv):
                raise Refused("bad invocation id")
            if not lines.isascii() or not lines.isdigit() or not 1 <= int(lines) <= MAX_LOG_LINES:
                raise Refused(f"lines must be 1-{MAX_LOG_LINES}")
            # Only runs of this job's unit: refuse an invocation id that is not the unit's latest.
            if sd.show(unit).get("InvocationID") != inv:
                raise Refused("invocation id is not the latest run of this job")
            out.write(sd.journal(inv, int(lines)))
        else:
            raise Refused("wrong number of arguments")
        return 0
    except Refused as e:
        print(f"dwh-rerun-helper: refused: {e}", file=err)
        return 2
    except (Failed, subprocess.TimeoutExpired) as e:
        print(f"dwh-rerun-helper: error: {e}", file=err)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
