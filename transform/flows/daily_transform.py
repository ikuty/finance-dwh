"""finance-dwh の日次変換フロー。

Prefect の ephemeral モードで単発実行する（常駐サーバ・ワーカーは持たない）:
    python -m flows.daily_transform

流れ: (s3 のとき)ikutylake の取り込み完了を待つ → landing 取り込み(EDINET/JPX形式C・直近分のみ、mufg-corporate-actions) →
dbt build → 実行レポート生成 → S3 アップロード → Slack 通知 → landing 取り込み
(JPX形式C・バックログ、JPX形式B・過去分バックフィル)。mufg-corporate-actionsは
週次・軽量なためrecent/backlog分割対象外で常にdbt buildより前に置く。
DuckDB は組み込み型（サーバなし）のため、
Postgres 版にあった起動待ちは無い。dbt が失敗してもレポート生成・S3・Slack
までは実行し、最後に非ゼロ終了する。

**「バックログ・過去分バックフィル系のタスクは、dbt build/レポート/Slack通知
より後に置く」という設計原則**（2026-09-14〜15、実機障害を踏まえて確立）。
Mac Miniの Tapoスケジュール電源は固定2時間枠でシステムの`shutdown`より先に
物理的に電源を落とすため、`finance-lake-shutdown.service`の「実行中のジョブを
待ってからシャットダウン」という設計は機能しない（そもそも起動されない）。
処理量が不定・大きくなりうるタスク(バックログ・バックフィル)をdbt build等より
前に置くと、それが長引いた回はdbt build/レポート/Slack通知が一度も実行されずに
電源が落ちる。実際に2日連続でこの障害が実機発生した:
  - 2026-09-13: JPX形式B(過去分バックフィル)が長引き、Slack通知が飛ばず。
    → 形式Bを最後に回して解消(2026-09-14)。
  - 2026-09-14夜間: レイク層のPDFバックフィル直後でJPX形式Cのバックログが
    数百日分に膨れ上がり(1日あたりPDF解析に約2分半)、同じ理由でSlack通知が
    飛ばず。→ JPX形式Cを「直近LANDING_LOOKBACK_DAYS日(保証枠、サイズ小・
    dbt buildより前)」と「それより前のバックログ(サイズ不定・dbt build等より
    後)」の2タスクに分割して解消(2026-09-15、詳細はload_jpx_stq.py参照)。
  - 2026-09-15: 同じ理由でedinet-dlも先回りして分割。レイク層で2022年分
    （365日）を一括バックフィルした直後で、DWH側は2022年分を1日も取り込んで
    いなかったため、対策前のまま翌日実行すればJPX形式Cと同型の障害が起きる
    ことが判明した。EDINETもload_edinet_csv_facts_recent(保証枠)と
    load_edinet_csv_facts_backlog(バックログ)の2タスクに分割した
    (詳細はload_edinet.py参照)。
どちらの場合も、電源枠が尽きて処理が中断されてもlandingのアトミック書き込みに
より安全に次回実行へ持ち越せる。日次の本質的な処理(EDINET・JPX形式Cの直近分・
dbt build・レポート・Slack通知)は毎回確実に完了する。
"""

from __future__ import annotations

import logging
import os
import re
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from prefect import flow, get_run_logger, task

from flows.lake_ir_index import enable_run_cache as enable_ir_docs_run_cache
from flows import lake_mirror
from flows.lake_store import S3Lake, lake_backend, open_lake
from flows.load_edinet import load_edinet_csv_facts_backlog, load_edinet_csv_facts_recent
from flows.load_ir_disclosure_forecast_revision import (
    load_ir_disclosure_forecast_revision_backlog,
    load_ir_disclosure_forecast_revision_recent,
)
from flows.load_ir_disclosure_kessan import (
    load_ir_disclosure_kessan_backlog,
    load_ir_disclosure_kessan_recent,
)
from flows.load_ir_disclosure_reit import (
    load_ir_disclosure_reit_backlog,
    load_ir_disclosure_reit_recent,
)
from flows.load_jpx_monthly_ohlc import load_jpx_monthly_ohlc_facts
from flows.load_jpx_stq import load_jpx_stq_prices_backlog, load_jpx_stq_prices_recent
from flows.load_mufg_corporate_actions import load_mufg_corporate_actions
from flows.mart_transfer import write_build_marker
from flows.notify import send_slack_notification, upload_report_to_s3
from flows.test_violations import find_notify_worthy_violations, format_violation_message
from flows.wait_for_lake import wait_for_lake
from report.run_report import DbtOutcome, generate_report

DBT_PROJECT_DIR = os.environ.get("DBT_PROJECT_DIR", "/app/dbt")
DBT_PROFILES_DIR = os.environ.get("DBT_PROFILES_DIR", DBT_PROJECT_DIR)
DBT_TARGET = os.environ.get("DBT_TARGET", "prod")

# dbt の最終行: "Done. PASS=26 WARN=0 ERROR=0 SKIP=0 NO-OP=0 TOTAL=26"
_SUMMARY_RE = re.compile(r"PASS=(\d+)\s+WARN=(\d+)\s+ERROR=(\d+)\s+SKIP=(\d+)")


def parse_dbt_summary(output: str) -> tuple[int, int, int, int]:
    """dbt の出力から (PASS, WARN, ERROR, SKIP) を取り出す。見つからなければ全て 0。"""
    match = _SUMMARY_RE.search(output)
    if match is None:
        return (0, 0, 0, 0)
    return (int(match.group(1)), int(match.group(2)), int(match.group(3)), int(match.group(4)))


@dataclass
class DbtBuildResult:
    returncode: int
    passed: int
    warned: int
    errored: int
    skipped: int
    duration_s: float
    tail: str

    @property
    def ok(self) -> bool:
        return self.returncode == 0


@task
def ensure_data_dirs() -> None:
    """landing・cleansed・intermediate・mart・.duckdb カタログの出力先ディレクトリを用意する。

    dbt の external materialization（Parquet 書き出し）は親ディレクトリを
    自動作成しないため、無いと `IO Error: Cannot open file` で落ちる。
    """
    for env_var, default in (
        ("LANDING_ROOT", "/data/landing"),
        ("CLEANSED_ROOT", "/data/cleansed"),
        ("INTERMEDIATE_ROOT", "/data/intermediate"),
        ("MART_ROOT", "/data/mart"),
    ):
        Path(os.environ.get(env_var, default)).mkdir(parents=True, exist_ok=True)
    duckdb_path = Path(os.environ.get("DUCKDB_PATH", "/data/finance_dwh.duckdb"))
    duckdb_path.parent.mkdir(parents=True, exist_ok=True)


@task
def wait_for_todays_lake() -> str | None:
    """レイクが揃わないまま進むときは、後で失敗しても分かるように、その場で Slack へ出す。"""
    note = wait_for_lake()
    if note is not None:
        get_run_logger().warning(note)
        webhook = os.environ.get("SLACK_WEBHOOK_URL")
        if webhook:
            send_slack_notification(webhook, note, logging.getLogger("finance-dwh.notify"))
    return note


@task
def prepare_dbt_lake() -> str | None:
    """s3 のとき、dbt が読む原本をローカルへ写して、その場所を返す。fs では None(LAKE_ROOT のまま)。"""
    if lake_backend() == "fs":
        return None
    dest = Path(os.environ.get("LAKE_MIRROR_ROOT", "/data/lake_mirror"))
    with open_lake(Path(os.environ.get("LAKE_ROOT", "/lake"))) as lake:
        assert isinstance(lake, S3Lake)
        counts = lake_mirror.sync(lake, dest)
    get_run_logger().info(f"dbt 用にレイクの原本を写した: 対象{counts['files']}件 / 取得{counts['fetched']}件")
    return str(dest)


@task
def dbt_build(lake_root: str | None = None) -> DbtBuildResult:
    """dbt build を実行し、結果を解析して返す（例外は投げない）。

    tag:jquants_validation は常に除外する（2026-10-06決定）。第三者データ
    （J-Quants）による数値検証専用・不定期手動実行のモデル群で、ソースが
    検証実行時にしか存在しないため、日次ビルドに含めると毎日エラーになる。
    検証時は `dbt build --select tag:jquants_validation` のように明示的に
    指定して実行する。将来similarな検証専用モデルが増えた場合も同じタグで
    対応する（allow-list方式だと通常モデル追加時に列挙漏れで静かに日次から
    欠落するリスクがあるため、少数派である検証系モデルをタグで除外する
    deny-list方式を採用した）。
    """
    logger = get_run_logger()
    cmd = [
        "dbt",
        "build",
        "--project-dir",
        DBT_PROJECT_DIR,
        "--profiles-dir",
        DBT_PROFILES_DIR,
        "--target",
        DBT_TARGET,
        "--exclude",
        "tag:jquants_validation",
    ]
    logger.info("実行: " + " ".join(cmd))
    started = time.monotonic()
    env = None if lake_root is None else {**os.environ, "LAKE_ROOT": lake_root}
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False, env=env)  # noqa: S603
    duration = time.monotonic() - started

    output = proc.stdout + proc.stderr
    lines = output.splitlines()
    for line in lines:
        logger.info(line)

    passed, warned, errored, skipped = parse_dbt_summary(output)

    return DbtBuildResult(
        returncode=proc.returncode,
        passed=passed,
        warned=warned,
        errored=errored,
        skipped=skipped,
        duration_s=duration,
        tail="\n".join(lines[-20:]),
    )


def build_summary_text(result: DbtBuildResult) -> str:
    status = "✅ 成功" if result.ok else "❌ 失敗"
    return (
        f"{status} / finance-dwh 日次変換 / "
        f"PASS={result.passed} WARN={result.warned} ERROR={result.errored} SKIP={result.skipped} / "
        f"{result.duration_s:.1f}s"
    )


def _outcome(result: DbtBuildResult) -> DbtOutcome:
    return DbtOutcome(
        ok=result.ok,
        passed=result.passed,
        warned=result.warned,
        errored=result.errored,
        skipped=result.skipped,
        duration_s=result.duration_s,
    )


@task
def build_report(result: DbtBuildResult, lake_note: str | None = None) -> tuple[str, str]:
    """実行レポート HTML と Slack 用サマリを作る。DB 接続不可等でも落とさない。"""
    logger = get_run_logger()
    try:
        html, summary = generate_report(_outcome(result), lake_note=lake_note)
    except Exception as e:  # noqa: BLE001
        logger.error(f"実行レポートの生成に失敗しました: {e}")
        html, summary = "", build_summary_text(result)
    return html, summary if lake_note is None else f"{summary}\n{lake_note}"


@task
def publish_and_notify(html: str, summary: str) -> str:
    """レポートを S3 へ上げ、URL があればサマリに付けて Slack へ通知する。返り値は最終サマリ。"""
    logger = get_run_logger()
    std_logger = logging.getLogger("finance-dwh.notify")

    report_url = upload_report_to_s3(html, std_logger) if html else None
    if report_url:
        summary = summary + "\n\n📊 実行レポート: " + report_url
        logger.info(f"実行レポートをアップロードしました: {report_url}")

    webhook = os.environ.get("SLACK_WEBHOOK_URL")
    if webhook:
        send_slack_notification(webhook, summary, std_logger)
        logger.info("Slack 通知を送信しました")
    else:
        logger.info("SLACK_WEBHOOK_URL 未設定のため Slack 通知はスキップ")
    return summary


@task
def notify_test_violations() -> None:
    """meta.notify_slack=trueのdbtテストでwarnが出ていれば、該当行を添えて
    通常のビルドサマリとは別にSlack通知する（human-in-the-loop、詳細は
    flows/test_violations.pyのモジュールdocstring参照）。DB接続不可等でも
    落とさない。"""
    logger = get_run_logger()
    std_logger = logging.getLogger("finance-dwh.notify")

    duckdb_path = os.environ.get("DUCKDB_PATH", "/data/finance_dwh.duckdb")
    violations = find_notify_worthy_violations(DBT_PROJECT_DIR, duckdb_path, std_logger)
    if not violations:
        logger.info("Slack通知対象のテスト違反はありませんでした")
        return

    webhook = os.environ.get("SLACK_WEBHOOK_URL")
    if not webhook:
        logger.info("SLACK_WEBHOOK_URL 未設定のためテスト違反のSlack通知はスキップ")
        return

    for violation in violations:
        send_slack_notification(webhook, format_violation_message(violation), std_logger)
    logger.info(f"テスト違反のSlack通知を送信しました({len(violations)}件のテスト)")


@flow(name="finance-dwh-daily-transform")
def daily_transform() -> str:
    logger = get_run_logger()
    ensure_data_dirs()
    # ir-disclosure-dlの書類一覧を、このフローの間は1回だけ読む(flows/lake_ir_index.py参照)
    enable_ir_docs_run_cache()
    # レイクの原本の一覧は最初に読むときに作るので、読む前に待つ
    lake_note = wait_for_todays_lake()

    loaded = load_edinet_csv_facts_recent()
    logger.info(f"landing 取り込み(EDINET・直近分): {loaded['dates']} 日 / {loaded['rows']} 行")

    jpx_loaded = load_jpx_stq_prices_recent()
    logger.info(f"landing 取り込み(JPX形式C・直近分): {jpx_loaded['dates']} 日 / {jpx_loaded['rows']} 銘柄")

    ir_disclosure_loaded = load_ir_disclosure_kessan_recent()
    logger.info(
        f"landing 取り込み(ir-disclosure-dl決算短信・直近分): "
        f"{ir_disclosure_loaded['dates']} 日 / {ir_disclosure_loaded['rows']} 件"
    )

    forecast_revision_loaded = load_ir_disclosure_forecast_revision_recent()
    logger.info(
        f"landing 取り込み(ir-disclosure-dl業績予想修正・直近分): "
        f"{forecast_revision_loaded['dates']} 日 / {forecast_revision_loaded['rows']} 件"
    )

    ir_disclosure_reit_loaded = load_ir_disclosure_reit_recent()
    logger.info(
        f"landing 取り込み(ir-disclosure-dl REIT決算短信iXBRL・直近分): "
        f"{ir_disclosure_reit_loaded['dates']} 日 / {ir_disclosure_reit_loaded['rows']} 件"
    )

    # mufg-corporate-actionsは週次・3ファイルのみで処理量が常に小さいため、
    # recent/backlog分割は不要（load_mufg_corporate_actions.py参照）。
    mufg_loaded = load_mufg_corporate_actions()
    logger.info(
        f"landing 取り込み(mufg-corporate-actions): {mufg_loaded['dates']} 日 / "
        f"分割{mufg_loaded.get('mufg_stock_splits', 0)}件 / "
        f"併合{mufg_loaded.get('mufg_stock_consolidations', 0)}件 / "
        f"商号変更{mufg_loaded.get('mufg_company_name_changes', 0)}件"
    )

    result = dbt_build(prepare_dbt_lake())
    # mart 転送サービス(finance-dwh-mart-transfer)が、失敗した日のmartをVPSへ送らないための印
    write_build_marker(result.ok)

    html, summary = build_report(result, lake_note)
    summary = publish_and_notify(html, summary)
    notify_test_violations()

    # バックログ・過去分バックフィル系は日次の本質的な処理より後に回す(理由は
    # モジュールdocstring参照)。ここで電源枠が尽きて中断されても、landingは
    # アトミック書き込みのため安全に次回実行へ持ち越される。
    edinet_backlog_loaded = load_edinet_csv_facts_backlog()
    logger.info(
        f"landing 取り込み(EDINET・バックログ): {edinet_backlog_loaded['dates']} 日 / "
        f"{edinet_backlog_loaded['rows']} 行"
    )

    jpx_backlog_loaded = load_jpx_stq_prices_backlog()
    logger.info(
        f"landing 取り込み(JPX形式C・バックログ): {jpx_backlog_loaded['dates']} 日 / "
        f"{jpx_backlog_loaded['rows']} 銘柄"
    )

    ir_disclosure_backlog_loaded = load_ir_disclosure_kessan_backlog()
    logger.info(
        f"landing 取り込み(ir-disclosure-dl決算短信・バックログ): "
        f"{ir_disclosure_backlog_loaded['dates']} 日 / {ir_disclosure_backlog_loaded['rows']} 件 "
        f"(未処理のバックログ残り {ir_disclosure_backlog_loaded['remaining']} 日)"
    )

    forecast_revision_backlog_loaded = load_ir_disclosure_forecast_revision_backlog()
    logger.info(
        f"landing 取り込み(ir-disclosure-dl業績予想修正・バックログ): "
        f"{forecast_revision_backlog_loaded['dates']} 日 / {forecast_revision_backlog_loaded['rows']} 件 "
        f"(未処理のバックログ残り {forecast_revision_backlog_loaded['remaining']} 日)"
    )

    ir_disclosure_reit_backlog_loaded = load_ir_disclosure_reit_backlog()
    logger.info(
        f"landing 取り込み(ir-disclosure-dl REIT決算短信iXBRL・バックログ): "
        f"{ir_disclosure_reit_backlog_loaded['dates']} 日 / {ir_disclosure_reit_backlog_loaded['rows']} 件"
    )

    jpx_monthly_loaded = load_jpx_monthly_ohlc_facts()
    logger.info(
        f"landing 取り込み(JPX形式B): {jpx_monthly_loaded['months']} ヶ月 / "
        f"{jpx_monthly_loaded['days']} 日 / {jpx_monthly_loaded['rows']} 行"
    )

    logger.info(summary)
    if not result.ok:
        raise RuntimeError(summary + "\n\n" + result.tail)
    return summary


if __name__ == "__main__":
    print(daily_transform())
