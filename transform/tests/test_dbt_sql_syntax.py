import json
from pathlib import Path
from typing import Any

import pytest

from validate.dbt_sql_syntax import check_sql, find_problems, main


def _manifest(*nodes: tuple[str, str, str | None]) -> dict[str, Any]:
    return {
        "nodes": {
            uid: {
                "resource_type": rtype,
                "original_file_path": f"models/{uid}.sql",
                **({"compiled_code": sql} if sql is not None else {}),
            }
            for uid, rtype, sql in nodes
        }
    }


def test_check_sql_accepts_select_with_ctes() -> None:
    assert check_sql("with a as (select 1 as x),\nb as (select x from a)\nselect * from b") is None


def test_check_sql_detects_missing_comma_between_ctes() -> None:
    # #192 の再現: CTE の閉じ括弧のあとのカンマ抜け
    message = check_sql("with daily as (select 1 as x)\ndaily_y as (select 2 as y)\nselect * from daily")
    assert message is not None
    assert "daily_y" in message


def test_check_sql_rejects_multiple_statements() -> None:
    message = check_sql("select 1; select 2")
    assert message is not None
    assert "2" in message


def test_check_sql_rejects_non_select() -> None:
    message = check_sql("create table t (x int)")
    assert message is not None
    assert "SELECT" in message


def test_find_problems_checks_models_and_tests_but_not_seeds() -> None:
    manifest = _manifest(
        ("model.p.ok", "model", "select 1"),
        ("test.p.bad", "test", "select from where"),
        ("seed.p.s", "seed", None),
    )
    checked, problems = find_problems(manifest)
    assert checked == 2
    assert [p.node.unique_id for p in problems] == ["test.p.bad"]


def test_find_problems_requires_compiled_manifest() -> None:
    with pytest.raises(ValueError):
        find_problems(_manifest(("model.p.m", "model", None)))


def test_main_exit_codes(tmp_path: Path) -> None:
    good = tmp_path / "good.json"
    good.write_text(json.dumps(_manifest(("model.p.ok", "model", "select 1"))))
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps(_manifest(("model.p.ng", "model", "select 1 from (select 2"))))
    empty = tmp_path / "empty.json"
    empty.write_text(json.dumps({"nodes": {}}))
    assert main(["x", str(good)]) == 0
    assert main(["x", str(bad)]) == 1
    assert main(["x", str(empty)]) == 2
