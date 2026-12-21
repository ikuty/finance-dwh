"""ops/rerun: 日次ジョブの再実行（Mac Mini 側の helper とゲート、GitHub Actions 側の client）。

systemd・SSH は模擬（fake）で動かす。client は helper の本物のコードを fake systemd 越しに呼ぶ。
"""

from __future__ import annotations

import io
import itertools
import os
import shutil
import subprocess
from dataclasses import dataclass
from datetime import datetime, time as dtime
from pathlib import Path

import pytest

import dwh_rerun_helper as helper
import rerun_client as client
from rerun_client import RemoteError, Runner, SshRemote

RERUN_DIR = Path(__file__).resolve().parents[2] / "ops" / "rerun"
GATE = RERUN_DIR / "dwh-rerun-gate"
TRANSFORM = "finance-dwh-transform.service"
TRANSFER = "finance-dwh-mart-transfer.service"
DAILY = ["transform", "mart-transfer"]


# ---------------------------------------------------------------- fakes
class Clock:
    def __init__(self) -> None:
        self.t = 0.0

    def monotonic(self) -> float:
        return self.t

    def sleep(self, s: float) -> None:
        self.t += s


@dataclass
class FakeUnit:
    duration_s: float = 60.0
    result: str = "success"
    exit_status: str = "0"
    start_delay_s: float = 0.0
    active: str = "inactive"
    sub: str = "dead"
    last_result: str = "success"
    invocation: str = ""
    began_at: float | None = None
    queued_at: float | None = None
    runs: int = 0


class FakeSystemd(helper.Systemd):
    def __init__(self, clock: Clock, units: dict[str, FakeUnit], state: str = "running") -> None:
        self.clock, self.units, self.state = clock, units, state
        self._ids = (f"{n:032x}" for n in itertools.count(0xABC0))
        self.journals: dict[str, str] = {}
        self.calls: list[tuple[str, ...]] = []

    def _tick(self, u: FakeUnit) -> None:
        now = self.clock.t
        if u.queued_at is not None and now >= u.queued_at + u.start_delay_s:
            u.queued_at, u.began_at = None, now
            u.invocation, u.runs = next(self._ids), u.runs + 1
            u.active, u.sub = "activating", "start"
            self.journals[u.invocation] = f"line 1 of run {u.runs}\nline 2 of run {u.runs}\n"
        if u.began_at is not None and now >= u.began_at + u.duration_s:
            u.began_at = None
            u.last_result = u.result
            u.active, u.sub = ("inactive", "dead") if u.result == "success" else ("failed", "failed")

    def show(self, unit: str) -> dict[str, str]:
        u = self.units[unit]
        self._tick(u)
        done = u.began_at is None and bool(u.invocation)
        return {"ActiveState": u.active, "SubState": u.sub, "Result": u.last_result,
                "ExecMainStatus": u.exit_status if done else "0", "InvocationID": u.invocation,
                "ExecMainStartTimestamp": "Mon 2026-12-21 11:00:00 JST" if u.invocation else "",
                "ExecMainExitTimestamp": "Mon 2026-12-21 11:25:00 JST" if done else ""}

    def start(self, unit: str, restart: bool = False) -> None:
        self.calls.append(("restart" if restart else "start", unit))
        u = self.units[unit]
        if u.active == "activating" or (u.active == "active" and not restart):
            return
        u.queued_at = self.clock.t
        self._tick(u)

    def journal(self, invocation_id: str, lines: int) -> str:
        self.calls.append(("journal", invocation_id, str(lines)))
        return "".join(self.journals.get(invocation_id, "").splitlines(keepends=True)[-lines:])

    def system_state(self) -> str:
        return self.state


class HelperRemote:
    """SshRemote without SSH: the gate's job is tested separately, so call helper.main directly."""

    def __init__(self, sd: FakeSystemd, config: str, clock: Clock, fail_calls: set[int] | None = None):
        self.sd, self.config, self.clock = sd, config, clock
        self.n = 0
        self.fail_calls = fail_calls or set()
        self.log: list[tuple[str, ...]] = []

    def call(self, *args: str) -> str:
        self.n += 1
        self.log.append(args)
        if self.n in self.fail_calls:
            raise RemoteError("ssh: connect to host timed out")
        out, err = io.StringIO(), io.StringIO()
        rc = helper.main(list(args), sd=self.sd, config_path=self.config, check_owner=False,
                         out=out, err=err, sleep=self.clock.sleep, monotonic=self.clock.monotonic)
        if rc != 0:
            raise RemoteError(f"exit {rc}: {err.getvalue().strip()}")
        return out.getvalue()


@pytest.fixture
def config(tmp_path: Path) -> str:
    p = tmp_path / "jobs.conf"
    p.write_text(f"# test\ntransform {TRANSFORM}\nmart-transfer   {TRANSFER}  # comment\n")
    return str(p)


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def units() -> dict[str, FakeUnit]:
    return {TRANSFORM: FakeUnit(duration_s=25 * 60), TRANSFER: FakeUnit(duration_s=120)}


@pytest.fixture
def sd(clock: Clock, units: dict[str, FakeUnit]) -> FakeSystemd:
    return FakeSystemd(clock, units)


@pytest.fixture
def remote(sd: FakeSystemd, config: str, clock: Clock) -> HelperRemote:
    return HelperRemote(sd, config, clock)


def run_helper(argv: list[str], sd: FakeSystemd, config: str,
               clock: Clock | None = None, wait_s: float = 60) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    c = clock or Clock()
    rc = helper.main(argv, sd=sd, config_path=config, check_owner=False, out=out, err=err,
                     sleep=c.sleep, monotonic=c.monotonic, wait_s=wait_s)
    return rc, out.getvalue(), err.getvalue()


def make_runner(remote: HelperRemote, clock: Clock, at: str = "11:00",
                **kw: float) -> tuple[Runner, list[str]]:
    msgs: list[str] = []
    h, m = (int(x) for x in at.split(":"))
    r = Runner(remote, daily_window=(dtime(3, 30), dtime(6, 15)),
               now=lambda: datetime(2026, 12, 21, h, m, tzinfo=client.TZ),
               sleep=clock.sleep, monotonic=clock.monotonic, echo=msgs.append, **kw)  # type: ignore[arg-type]
    return r, msgs


# ---------------------------------------------------------------- helper (Mac Mini, root)
def test_helper_start_and_status(sd: FakeSystemd, config: str, clock: Clock) -> None:
    rc, out, _ = run_helper(["start", "transform"], sd, config, clock)
    word, inv = out.split()
    assert rc == 0 and word == "started" and len(inv) == 32
    rc, out, _ = run_helper(["status", "transform"], sd, config)
    st = dict(line.split("=", 1) for line in out.splitlines())
    assert st["ActiveState"] == "activating" and st["InvocationID"] == inv
    assert sd.calls == [("start", TRANSFORM)]


def test_helper_joins_a_run_already_going(sd: FakeSystemd, config: str, clock: Clock) -> None:
    run_helper(["start", "transform"], sd, config, clock)
    first = sd.units[TRANSFORM].invocation
    rc, out, _ = run_helper(["start", "transform"], sd, config, clock)
    assert rc == 0 and out.strip() == f"already-running {first}"
    assert sd.calls == [("start", TRANSFORM)]


def test_helper_failed_unit_can_start_again(sd: FakeSystemd, config: str, clock: Clock,
                                            units: dict[str, FakeUnit]) -> None:
    units[TRANSFER].active, units[TRANSFER].sub = "failed", "failed"
    rc, out, _ = run_helper(["start", "mart-transfer"], sd, config, clock)
    assert rc == 0 and out.startswith("started ")


def test_helper_remain_after_exit_unit_is_restarted(sd: FakeSystemd, config: str, clock: Clock,
                                                    units: dict[str, FakeUnit]) -> None:
    u = units[TRANSFORM]
    u.active, u.sub, u.invocation = "active", "exited", "0" * 32
    rc, out, _ = run_helper(["start", "transform"], sd, config, clock)
    assert rc == 0 and out.startswith("started ") and out.split()[1] != "0" * 32
    assert sd.calls == [("restart", TRANSFORM)]


def test_helper_queued_but_not_started(sd: FakeSystemd, config: str, clock: Clock,
                                       units: dict[str, FakeUnit]) -> None:
    units[TRANSFORM].start_delay_s = 3600
    rc, _, err = run_helper(["start", "transform"], sd, config, clock, wait_s=60)
    assert rc == 1 and "did not start within 60s" in err


def test_helper_log_only_for_the_latest_run(sd: FakeSystemd, config: str, clock: Clock) -> None:
    inv = run_helper(["start", "transform"], sd, config, clock)[1].split()[1]
    rc, out, _ = run_helper(["log", "transform", inv, "1"], sd, config)
    assert rc == 0 and out == "line 2 of run 1\n"
    other = run_helper(["start", "mart-transfer"], sd, config, clock)[1].split()[1]
    rc, _, err = run_helper(["log", "transform", other, "10"], sd, config)
    assert rc == 2 and "not the latest run" in err


def test_helper_ready(sd: FakeSystemd, config: str) -> None:
    sd.state = "starting"
    assert run_helper(["ready"], sd, config)[:2] == (0, "starting\n")


@pytest.mark.parametrize("argv", [
    [], ["ready", "x"], ["stop", "transform"], ["restart", "transform"],
    ["start"], ["start", "unknown-job"], ["start", "TRANSFORM"], ["start", "transform", "x"],
    ["start", "../etc"], ["status", "transform", "x"],
    ["log", "transform"], ["log", "transform", "nothex", "10"],
    ["log", "transform", "a" * 32, "0"], ["log", "transform", "a" * 32, "501"],
    ["log", "transform", "a" * 32, "-1"], ["log", "transform", "a" * 32, "１０"],
])
def test_helper_refuses(argv: list[str], sd: FakeSystemd, config: str) -> None:
    rc, out, err = run_helper(argv, sd, config)
    assert rc == 2 and out == "" and "refused" in err
    assert sd.calls == []


@pytest.mark.parametrize("text", [
    "", "# only comments\n", "transform\n", "transform a.service extra\n",
    "transform evil.target\n", "Bad-Name a.service\n", "x a.service\nx b.service\n",
    "x ../a.service\n",
])
def test_helper_refuses_bad_config(tmp_path: Path, sd: FakeSystemd, text: str) -> None:
    p = tmp_path / "jobs.conf"
    p.write_text(text)
    assert run_helper(["status", "x"], sd, str(p))[0] == 2


def test_helper_config_must_be_root_owned(tmp_path: Path) -> None:
    p = tmp_path / "jobs.conf"
    p.write_text(f"transform {TRANSFORM}\n")
    if os.getuid() == 0:
        os.chmod(p, 0o666)  # root in a container: check the mode instead
    with pytest.raises(helper.Refused, match="owned by root"):
        helper.load_jobs(str(p), check_owner=True)


def test_helper_config_symlink_is_refused(tmp_path: Path) -> None:
    real = tmp_path / "real.conf"
    real.write_text(f"transform {TRANSFORM}\n")
    link = tmp_path / "jobs.conf"
    link.symlink_to(real)
    with pytest.raises(helper.Refused, match="cannot read"):
        helper.load_jobs(str(link), check_owner=False)


def test_helper_is_a_standalone_executable() -> None:
    path = RERUN_DIR / "dwh_rerun_helper.py"
    assert os.access(path, os.X_OK)
    text = path.read_text()
    assert text.startswith("#!/usr/bin/python3 -I\n")
    imports = [ln for ln in text.splitlines() if ln.startswith(("import ", "from "))]
    assert not [ln for ln in imports if "rerun" in ln]


# ---------------------------------------------------------------- gate (ForceCommand)
SHELLS = [s for s in ("dash", "bash") if shutil.which(s)]


def run_gate(shell: str, command: str | None, tmp_path: Path) -> subprocess.CompletedProcess[str]:
    # PATH holds only a fake sudo that prints its arguments (never the real sudo).
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir(exist_ok=True)
    fake = fake_bin / "sudo"
    fake.write_text('#!/bin/sh\necho "FAKE-SUDO $*"\n')
    fake.chmod(0o755)
    env = {"PATH": str(fake_bin)}
    if command is not None:
        env["SSH_ORIGINAL_COMMAND"] = command
    sh = shutil.which(shell)
    assert sh is not None
    return subprocess.run([sh, str(GATE)], env=env, capture_output=True, text=True, timeout=10)


@pytest.mark.parametrize("shell", SHELLS)
@pytest.mark.parametrize("command", [
    None, "", "id", "bash", "sudo -s", "cat /etc/passwd",
    "start transform; id", "start transform && id", "start $(id)", "start `id`",
    "start transform | sh", "start *", "start ../x", "start mart_transfer",
    "START transform", "stop transform", "restart transform",
    "start transform\nid", "start\ttransform", "start transformé", "status " + "a" * 120,
])
def test_gate_refuses(shell: str, command: str | None, tmp_path: Path) -> None:
    res = run_gate(shell, command, tmp_path)
    assert res.returncode == 2, res.stdout
    assert "not allowed" in res.stderr and res.stdout == ""


@pytest.mark.parametrize("shell", SHELLS)
@pytest.mark.parametrize(("command", "expected"), [
    ("ready", "ready"),
    ("start transform", "start transform"),
    ("status  mart-transfer ", "status mart-transfer"),
    ("log transform " + "ab" * 16 + " 40", "log transform " + "ab" * 16 + " 40"),
])
def test_gate_passes_to_helper(shell: str, command: str, expected: str, tmp_path: Path) -> None:
    res = run_gate(shell, command, tmp_path)
    assert res.returncode == 0, res.stderr
    assert res.stdout.strip() == f"FAKE-SUDO -n /usr/local/bin/dwh-rerun-helper {expected}"


def test_gate_is_executable() -> None:
    assert os.access(GATE, os.X_OK)


# ---------------------------------------------------------------- client (GitHub Actions)
def test_client_daily_rerun(remote: HelperRemote, clock: Clock, sd: FakeSystemd) -> None:
    r, _ = make_runner(remote, clock)
    rep = r.run(DAILY)
    assert rep.ok
    assert [(x.job, x.result, x.joined) for x in rep.results] == [
        ("transform", "success", False), ("mart-transfer", "success", False)]
    assert sd.units[TRANSFORM].runs == 1 and sd.units[TRANSFER].runs == 1
    last_transform_status = max(i for i, a in enumerate(remote.log) if a[:2] == ("status", "transform"))
    assert remote.log.index(("start", "mart-transfer")) > last_transform_status
    assert "line 2 of run 1" in rep.results[0].log
    assert "成功" in rep.markdown()


@pytest.mark.parametrize("at", ["03:30", "04:01", "06:14"])
def test_client_refuses_in_daily_window(remote: HelperRemote, clock: Clock, sd: FakeSystemd,
                                        at: str) -> None:
    r, _ = make_runner(remote, clock, at=at)
    rep = r.run(DAILY)
    assert not rep.ok and rep.results == [] and remote.log == []
    assert "日次ジョブの時間帯（03:30-06:15 JST）" in rep.markdown()


@pytest.mark.parametrize("at", ["03:29", "06:15", "23:59"])
def test_client_runs_outside_daily_window(remote: HelperRemote, clock: Clock, at: str) -> None:
    r, _ = make_runner(remote, clock, at=at)
    assert r.run(DAILY).ok


def test_client_failure_stops_the_sequence(remote: HelperRemote, clock: Clock,
                                           units: dict[str, FakeUnit]) -> None:
    units[TRANSFORM].result, units[TRANSFORM].exit_status = "exit-code", "1"
    r, _ = make_runner(remote, clock)
    rep = r.run(DAILY)
    assert not rep.ok
    assert [(x.job, x.result, x.exit_status) for x in rep.results] == [("transform", "exit-code", "1")]
    assert units[TRANSFER].runs == 0
    assert "実行しなかった job: mart-transfer" in rep.markdown()


def test_client_joins_the_catch_up_run(remote: HelperRemote, clock: Clock, sd: FakeSystemd,
                                       units: dict[str, FakeUnit]) -> None:
    # Persistent=true: after a missed morning, booting the Mac Mini starts transform by itself
    sd.start(TRANSFORM)
    clock.sleep(600)
    r, msgs = make_runner(remote, clock)
    rep = r.run(DAILY)
    assert rep.ok and rep.results[0].joined
    assert units[TRANSFORM].runs == 1
    assert any("joined the run already going" in m for m in msgs)
    assert "実行中の回を待った" in rep.markdown()


def test_client_job_timeout_leaves_it_running(remote: HelperRemote, clock: Clock,
                                              units: dict[str, FakeUnit]) -> None:
    units[TRANSFORM].duration_s = 10 * 3600
    r, _ = make_runner(remote, clock, job_timeout_s=30 * 60)
    rep = r.run(DAILY)
    assert not rep.ok and "still running after 30 min" in rep.results[0].result


def test_client_waits_for_boot(remote: HelperRemote, clock: Clock, sd: FakeSystemd) -> None:
    sd.state = "starting"
    orig = remote.call
    readies = 0

    def call(*args: str) -> str:
        nonlocal readies
        if args == ("ready",):
            readies += 1
            if readies >= 3:
                sd.state = "running"
        return orig(*args)

    remote.call = call  # type: ignore[method-assign]
    r, _ = make_runner(remote, clock)
    assert r.run(["mart-transfer"]).ok and readies == 3


def test_client_mac_mini_unreachable(sd: FakeSystemd, config: str, clock: Clock) -> None:
    remote = HelperRemote(sd, config, clock, fail_calls=set(range(1, 1000)))
    r, _ = make_runner(remote, clock, ready_timeout_s=60)
    rep = r.run(DAILY)
    assert not rep.ok and rep.results == []
    assert any("Mac Mini に届かない" in n for n in rep.notes)


def test_client_retries_transient_ssh_errors(sd: FakeSystemd, config: str, clock: Clock) -> None:
    remote = HelperRemote(sd, config, clock, fail_calls={3, 4})  # ready, start, then 2 failed status
    r, msgs = make_runner(remote, clock)
    assert r.run(["transform"]).ok
    assert sum("status check failed" in m for m in msgs) == 2


def test_client_lost_contact(sd: FakeSystemd, config: str, clock: Clock) -> None:
    remote = HelperRemote(sd, config, clock, fail_calls=set(range(3, 1000)))
    r, _ = make_runner(remote, clock)
    rep = r.run(["transform"])
    assert not rep.ok and rep.results[0].result == "lost contact with the Mac Mini"


def test_client_reports_unknown_job(remote: HelperRemote, clock: Clock) -> None:
    r, _ = make_runner(remote, clock)
    rep = r.run(["nope"])
    assert not rep.ok and "unknown job" in rep.results[0].result


def test_client_bad_job_name_raises_before_anything(remote: HelperRemote, clock: Clock) -> None:
    r, _ = make_runner(remote, clock)
    with pytest.raises(ValueError):
        r.run(["transform; id"])
    assert remote.log == []


def test_ssh_remote_argv() -> None:
    s = SshRemote("dwhrerun@macmini", "/k", "/kh")
    argv = s.argv("status", "transform")
    assert argv[0] == "ssh" and argv[-2:] == ["dwhrerun@macmini", "status transform"]
    assert "StrictHostKeyChecking=yes" in argv and "UserKnownHostsFile=/kh" in argv
    with pytest.raises(ValueError):
        s.argv("start", "x;id")


@pytest.mark.parametrize(("spec", "now", "inside"), [
    ("03:30-06:15", "03:30", True), ("03:30-06:15", "06:15", False),
    ("23:00-01:00", "23:30", True), ("23:00-01:00", "00:30", True), ("23:00-01:00", "12:00", False),
])
def test_window(spec: str, now: str, inside: bool) -> None:
    h, m = (int(x) for x in now.split(":"))
    assert client.in_window(dtime(h, m), client.parse_window(spec)) is inside


def test_main_hides_workflow_commands_and_writes_summary(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str],
        remote: HelperRemote, clock: Clock) -> None:
    real_runner = client.Runner

    def fake_runner(_remote: object, **kw: object) -> Runner:
        kw.update(sleep=clock.sleep, monotonic=clock.monotonic, echo=lambda m: None,
                  daily_window=None)
        return real_runner(remote, **kw)  # type: ignore[arg-type]

    monkeypatch.setattr(client, "Runner", fake_runner)
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    rc = client.main(["--jobs", "transform,mart-transfer", "--target", "u@h", "--key", "/k",
                      "--known-hosts", "/kh", "--log-lines", "5"])
    out = capsys.readouterr().out.splitlines()
    assert rc == 0
    assert out[0].startswith("::stop-commands::")
    assert out[-1] == f"::{out[0].split('::')[2]}::"
    assert "成功" in summary.read_text()


def test_main_fails_on_job_failure(monkeypatch: pytest.MonkeyPatch,
                                   capsys: pytest.CaptureFixture[str], remote: HelperRemote,
                                   clock: Clock, units: dict[str, FakeUnit]) -> None:
    units[TRANSFER].result = "exit-code"
    real_runner = client.Runner

    def fake_runner(_remote: object, **kw: object) -> Runner:
        kw.update(sleep=clock.sleep, monotonic=clock.monotonic, echo=lambda m: None,
                  daily_window=None)
        return real_runner(remote, **kw)  # type: ignore[arg-type]

    monkeypatch.setattr(client, "Runner", fake_runner)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    rc = client.main(["--jobs", "transform,mart-transfer", "--target", "u@h", "--key", "/k",
                      "--known-hosts", "/kh"])
    assert rc == 1
    assert capsys.readouterr().out.splitlines()[-1] == \
        "::error::rerun did not succeed (mart-transfer: exit-code)"


@pytest.mark.parametrize("args", [
    ["--jobs", ""], ["--jobs", "a"], ["--jobs", "a", "--target", "u@h", "--key", "/k"],
    ["--jobs", "a", "--target", "u@h", "--key", "/k", "--known-hosts", "/kh", "--timeout-min", "0"],
    ["--jobs", "a", "--target", "u@h", "--key", "/k", "--known-hosts", "/kh", "--log-lines", "501"],
    ["--jobs", "a", "--target", "u@h", "--key", "/k", "--known-hosts", "/kh", "--daily-window", "4-6"],
])
def test_main_bad_args(args: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    for k in ("RERUN_TARGET", "RERUN_KEY_FILE", "RERUN_KNOWN_HOSTS_FILE"):
        monkeypatch.delenv(k, raising=False)
    with pytest.raises(SystemExit) as e:
        client.main(args)
    assert e.value.code == 2
