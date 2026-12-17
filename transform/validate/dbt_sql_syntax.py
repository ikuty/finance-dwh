"""dbt のコンパイル済み SQL を DuckDB のパーサーで構文チェックする（CI 用）。

`dbt parse` は Jinja とプロジェクト構造しか見ないため、SQL 本体の構文エラー
（#192 の CTE 間のカンマ抜け等）は本番の日次ジョブで初めて失敗していた。
`dbt compile`（`ci` ターゲット = `:memory:`、レイクの実データ不要）で Jinja を
展開した SQL を `target/manifest.json` から読み、モデルとデータテスト1件ずつを
DuckDB のパーサー（`duckdb.extract_statements`、`json_serialize_sql` と同じ
パーサー）に通す。

見るのは構文だけ。列名・テーブル名の誤り（バインド時のエラー）や型の誤りは
検出しない（実データのスキーマが CI に無いため）。post_hook 等のフックも対象外
（manifest にはコンパイル前の Jinja しか残らない）。

実行例（リポジトリルートで）:
    cd dbt && DBT_TARGET=ci dbt compile --no-partial-parse --profiles-dir . && cd ..
    python transform/validate/dbt_sql_syntax.py dbt/target/manifest.json
"""

from __future__ import annotations

import json
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import duckdb

# 構文チェックの対象にする manifest のノード種別。seed は SQL を持たない。
CHECKED_RESOURCE_TYPES = frozenset({"model", "test", "analysis", "snapshot"})


@dataclass(frozen=True)
class CompiledNode:
    unique_id: str
    original_file_path: str
    compiled_code: str


@dataclass(frozen=True)
class SyntaxProblem:
    node: CompiledNode
    message: str


def check_sql(sql: str) -> str | None:
    """SQL が単一の SELECT 文として解析できれば None、できなければ理由を返す。

    dbt はモデルを `create table ... as (<SQL>)` 等で包んで実行するため、
    文が2つ以上（途中の `;` 等）や SELECT 以外の文も本番では失敗する。
    """
    try:
        statements = duckdb.extract_statements(sql)
    except duckdb.ParserException as e:
        return str(e)
    if len(statements) != 1:
        return f"文が{len(statements)}個ある（1個の SELECT 文であるべき）"
    if statements[0].type != duckdb.StatementType.SELECT:
        return f"SELECT 文ではない（{statements[0].type.name}）"
    return None


def iter_compiled_nodes(manifest: dict[str, Any]) -> Iterator[CompiledNode]:
    for unique_id, node in sorted(manifest["nodes"].items()):
        if node.get("resource_type") not in CHECKED_RESOURCE_TYPES:
            continue
        compiled = node.get("compiled_code")
        if compiled is None:
            # dbt compile を経ていない（dbt parse だけの）manifest。黙って通すと
            # チェックしたことにならないので、呼び出し側でエラーにする。
            raise ValueError(f"{unique_id} に compiled_code が無い（dbt compile 後の manifest を渡すこと）")
        yield CompiledNode(unique_id, node.get("original_file_path", ""), compiled)


def find_problems(manifest: dict[str, Any]) -> tuple[int, list[SyntaxProblem]]:
    """(チェックしたノード数, 問題の一覧) を返す。"""
    checked = 0
    problems: list[SyntaxProblem] = []
    for node in iter_compiled_nodes(manifest):
        checked += 1
        message = check_sql(node.compiled_code)
        if message is not None:
            problems.append(SyntaxProblem(node, message))
    return checked, problems


def main(argv: list[str]) -> int:
    manifest_path = Path(argv[1] if len(argv) > 1 else "dbt/target/manifest.json")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    try:
        checked, problems = find_problems(manifest)
    except ValueError as e:
        print(f"::error::{e}")
        return 2
    if checked == 0:
        print("::error::構文チェックの対象が0件（manifest の内容を確認すること）")
        return 2
    for p in problems:
        # GitHub Actions のアノテーションとしても出す（PR の Files changed に表示される）
        first_line = p.message.splitlines()[0] if p.message else ""
        print(f"::error file=dbt/{p.node.original_file_path}::{p.node.unique_id}: {first_line}")
        print(p.message)
        print()
    print(f"dbt SQL 構文チェック: {checked}件中 {len(problems)}件エラー")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
