# デプロイ・実行基盤設計（2026-09-11、DuckDB/Parquet 化）

`finance-lake` の `services/edinet-dl/docs/deployment_design.md` と同じ方針
（ビルドとデプロイを分離、ghcr.io、Tailscale+SSH、`latest` タグのみ）。ここでは
finance-dwh 固有の点だけ記す。

GitHub リポジトリ（public, `ikuty/finance-dwh`）・Secrets・Mac Mini への初回デプロイは
Postgres 版（2026-09-10〜11）で完了済み。本ドキュメントは DuckDB/Parquet 移行後の
状態を記す。

## Mac Mini 上のパス

| | パス |
|---|---|
| リポジトリ | `/home/ikuty/finance-dwh` |
| compose | `/home/ikuty/finance-dwh/compose/docker-compose.yml`（+ 同ディレクトリの `.env`） |
| DuckDB カタログ・landing・cleansed の Parquet | `/home/ikuty/finance-dwh/data/`（HDD 側 `/home` 配下） |
| レイク（read-only mount 元） | `/home/ikuty/finance-lake/data` → コンテナ内 `/lake:ro` |
| systemd unit | `/etc/systemd/system/finance-dwh-{transform.service,transform.timer}`・`dbt-docs-gen.{service,timer}`（常駐サービスは無い） |

## `compose/.env`（deploy 時に手で用意、git 管理外）

```
LAKE_DIR=/home/ikuty/finance-lake/data
DATA_DIR=/home/ikuty/finance-dwh/data
DBT_TARGET=prod
LANDING_LOOKBACK_DAYS=7
S3_BUCKET_NAME=ikuty-finance
AWS_ACCESS_KEY_ID=<finance-lake と共用の IAM ユーザー>
AWS_SECRET_ACCESS_KEY=<同上>
AWS_DEFAULT_REGION=ap-northeast-1
SLACK_WEBHOOK_URL=<finance-lake と共用>
```

Postgres 版にあった `PGDATA_DIR` / `POSTGRES_USER` / `POSTGRES_PASSWORD` /
`POSTGRES_DB` は不要になった（DuckDB は組み込み型でユーザー・パスワードの概念が無い）。

- S3 バケット（`ikuty-finance`、静的サイトホスティング、7 日ライフサイクル）と IAM ユーザーは
  `finance-lake` で作成済みのものを共用。レポートのキーは `finance-dwh/run_report.html`
  （lake は `edinet-dl/…` / `jpx-daily-pdf-dl/…`。キーで名前空間分離）。dbt docs
  （`dbt-docs-gen`、2026-10-25追加）は `finance-dwh/docs/` 配下に `index.html`・
  `manifest.json`・`catalog.json`等を並べる。7日ライフサイクルだが毎日再アップロード
  で上書きされるため（`run_report.html`と同じ理由）実質失効しない。
- `S3_BUCKET_NAME` / `SLACK_WEBHOOK_URL` 未設定なら該当ステップは静かにスキップされる。

## GitHub Actions

| ワークフロー | トリガー | 内容 |
|---|---|---|
| `finance-dwh-ci.yml` | push(main) / PR | `mypy --strict` + `pytest` + `dbt compile` + コンパイル済みSQLのDuckDB構文チェック（`transform/validate/dbt_sql_syntax.py`、2026-12-16追加。DuckDB `ci` ターゲットは `:memory:`、DB 接続設定不要） |
| `finance-dwh-build-push.yml` | push(main, paths: transform/dbt) | `finance-dwh-transform` の1イメージを ghcr.io へ push（postgres イメージは廃止） |
| `finance-dwh-deploy.yml` | `workflow_dispatch`（手動） | Tailscale+SSH で `git pull` + `docker pull` + ローカルタグへ retag |
| `finance-dwh-rerun.yml` | `workflow_dispatch`（手動、2026-12-21追加） | Tailscale+SSH（制限付きユーザー `dwhrerun`）で transform → mart-transfer を再実行。設計は `ops/rerun/README.md` |
| `gitleaks.yml` | push(main)・pull_request | 秘密情報スキャン（main への push は merge commit のみで 0 commits scanned になるため、PR のコミットをスキャンする、2026-11-14） |

### Secrets（登録済み）

`TS_OAUTH_CLIENT_ID` / `TS_OAUTH_SECRET` / `SSH_PRIVATE_KEY` / `MAC_MINI_HOST` /
`MAC_MINI_USER`。
再実行用（2026-12-21追加、`finance-dwh-rerun.yml`）: `RERUN_SSH_PRIVATE_KEY`（`dwhrerun` 専用の鍵）/
`MAC_MINI_KNOWN_HOSTS`（Mac Mini のホスト鍵1行）。

### イメージタグの retag

compose / systemd はレジストリ接頭辞の無いローカルタグ（`finance-dwh-transform:latest`）
を参照する。deploy は `docker pull ghcr.io/...` の後に同名タグへ `docker tag` する
（edinet-dl で実機確認済みの不具合対策）。

旧イメージは、同じタグを付け替えた時点で dangling（`<none>`）になる。デプロイのたびに
約1.4GBずつ溜まる（2026-11-14の実機で約5.9GB）ため、付け替えの後に `docker image prune -f`
で回収する。`-a` は付けない（日次の systemd タイマーが使う `:latest` のイメージは残す。
停止中のコンテナが使うイメージは prune が除外する）。回収の失敗は警告にとどめる。

### 反映タイミング

`docker compose run --rm` 方式（コンテナ内にデーモンを置かない）のため、pull 後の
再起動やサービス再読み込みは不要。次回の systemd タイマー実行から新しいイメージが使われる。
Postgres 版にあった「postgres サービスの即時反映」の考慮は不要になった（常駐サービスが無いため）。

## systemd unit と実行順序

- `finance-dwh-transform.service`: `Type=oneshot`。`docker compose run --rm transform`。
  `After=` に docker / edinet-dl / jpx-daily-pdf-dl を列挙（順序制約のみ、`Requires=`
  無し）。旧 `finance-dwh-postgres.service` は廃止（DuckDB は組み込み型で常駐不要）。
- `finance-dwh-transform.timer`: `OnCalendar=*-*-* 04:01:45 Asia/Tokyo`、`Persistent=true`。
- `dbt-docs-gen.service`（2026-10-25追加）: `Type=oneshot`。
  `docker compose run --rm dbt-docs-gen`（`transform`と同一イメージ、entrypointのみ
  `python -m flows.dbt_docs_gen`に上書き）。`After=finance-dwh-transform.service`
  （dbt docs generateは本体のdbt build完了後のカタログ情報が必要なため、サービス
  チェーンの最後に置く）。
- `dbt-docs-gen.timer`: `OnCalendar=*-*-* 04:01:48 Asia/Tokyo`、`Persistent=true`。
- `finance-dwh-mart-transfer.service`（2026-10-31追加）: `Type=oneshot`。
  `docker compose run --rm mart-transfer`。mart の Parquet を ikuty.com（VPS）へ
  転送する。`After=finance-dwh-transform.service`、`TimeoutStartSec=600`。
  `dbt-docs-gen.service` の `After=` にも追加（mart 配信を docs より優先）。
  詳細は `docs/mart_transfer_design.md`。
- `finance-dwh-mart-transfer.timer`: `OnCalendar=*-*-* 04:01:46 Asia/Tokyo`、`Persistent=true`。

タイミング: **jpx 04:01:00 → edinet 04:01:30 → (mufg 04:01:40、月のみ) →
ir-disclosure-dl 04:01:42 → jquants-dl 04:01:43 → transform 04:01:45 →
mart-transfer 04:01:46 → dbt-docs-gen 04:01:48 → shutdown 04:02:00**（finance-lake側リポジトリも参照）。
transform のタイマーを lake の両タイマーより後にするのは、遅延起動時に取得ジョブより先に
発火して `After=` が空振りするのを避けるため。shutdown のタイマーより前にするのは、
shutdown 側の `After=` がこのサービスを「実行中」と認識できるようにするため。

`finance-lake/systemd/finance-lake-shutdown.service` の `After=` には
`finance-dwh-transform.service`・`dbt-docs-gen.service`が既に追記済み
（`finance-dwh-mart-transfer.service` は2026-10-31時点で未追記、finance-lake側での追記が必要）
（`finance-dwh-postgres.service` への参照はそもそも含まれていなかったため、今回の
Postgres 撤去にあたって finance-lake 側の変更は不要）。

### dbt-docs-genとTapoの固定電源枠に関する注意

後述の「落とし穴」節で記録した実機障害（長時間ジョブがTapoの固定2時間枠終端で
強制停止される問題）と同じ構造のリスクが、dbt-docs-genをtransformの後に置くことで
再度生じる。実機確認（2026-10-25）ではdbt docs generate+S3アップロードは約12秒と
短く、通常は問題にならないが、`finance-dwh-transform`自体が長時間化する日（フル
リビルド等）には、dbt-docs-genが一度も実行されずに電源枠が尽きる可能性は残る。
影響はドキュメントが古いまま残るだけ（cleansed層やSlack通知には影響しない）で、
過去の実機障害（dbt_build自体が飛ぶ）より深刻度は低いため、現時点では追加の対策
（タスク順序の分割等）は行わない。

### 落とし穴: `After=` による「待つ」はTapoの物理電源遮断には勝てない（2026-09-13実機障害）

`finance-lake-shutdown.service`は`After=`（`Requires=`/`Wants=`無し、純粋な順序制約）
により「該当サービスが実行中なら起動を遅らせる」設計だが、これはsystemdの`shutdown`
コマンドが実行される場合の話であり、**Tapoスマートプラグは固定2時間枠の終端でOSの
状態に関わらず物理的に電源を遮断する**。実機でJPX形式Bバックフィル
（`load_jpx_monthly_ohlc_facts`、当時は`dbt_build`より前に配置）が長引いた日、
`finance-lake-shutdown.timer`は04:02:00 JSTに発火したものの、`finance-dwh-transform.service`
がまだactivating状態だったため`finance-lake-shutdown.service`の起動自体が
（`journalctl`にStarting行すら無いまま）待たされ続け、そのままTapoの電源枠終端で
マシンごと強制停止した。結果、**`dbt_build`/`build_report`/`publish_and_notify`が
その日一度も実行されず、Slack通知が飛ばず、cleansed層も更新されないまま**次の起動を
迎えた。

対策として、`transform/flows/daily_transform.py`のタスク順序を変更し、**JPX形式B
バックフィルを`dbt_build`/`build_report`/`publish_and_notify`より後に回した**
（2026-09-14）。形式Bは一回限りの確定済み過去アーカイブであり、landingは月単位
アトミック書き込みのため中断されても安全に持ち越せる一方、EDINET/JPX形式Cの日次
取り込み・dbt build・レポート・Slack通知は毎回確実に完了させたい非対称な性質を持つ
ため、この順序が両者の要求に合う。unit側（`After=`）の変更は行っていない（原理的な
限界がunit側の設定だけでは解消できないため、フロー側のタスク順序で対処した）。

### 落とし穴の再発: JPX形式Cのバックログでも同じ障害が起きた（2026-09-14夜間実機障害）

上記対応（形式Bを最後に回す）を入れた翌日、**形式Bとは別の原因で同じ障害が
再発した**。レイク層（`jpx-daily-pdf-dl`）で過去日付ぶんのdetailed-daily PDFを
大量にバックフィルした直後の日次実行で、`load_jpx_stq_prices`（当時はJPX形式Cを
1タスクで丸ごと処理していた）の取り込み対象が204日分に膨れ上がった。1日あたり
PDF解析に約2分半かかるため、EDINET取り込み後この1タスクだけで電源枠を使い切り、
`dbt_build`以降に一度も到達しないままTapoの電源枠終端でマシンごと強制停止した
（`load_jpx_stq_prices`はまだ`dbt_build`より前に配置されていたため）。

これは「形式Bのバックフィルだけが特殊」なのではなく、**「処理量が不定・
大きくなりうるタスクをdbt build/レポート/Slack通知より前に置くと、それが
長引いた回は後段に一度も到達できない」という一般的な設計原則**の別の顕在化
だったと判断した。対策として、`transform/flows/load_jpx_stq.py`の
`load_jpx_stq_prices`を2タスクに分割した（2026-09-15）:

- `load_jpx_stq_prices_recent`: 直近`LANDING_LOOKBACK_DAYS`日分のみ（サイズが
  常に小さく抑えられる保証枠）。`dbt_build`より前、従来通りの位置。
- `load_jpx_stq_prices_backlog`: それより前の未取り込み分（サイズ不定・
  大きくなりうるバックログ）。`publish_and_notify`より後、形式Bバックフィルと
  同じ位置。

これにより、EDINET・JPX形式Cの直近分・dbt build・レポート・Slack通知という
「日次の本質的な処理」は、バックログがどれだけ大きくても毎回確実に電源枠内で
完了するようになった。

## Postgres → DuckDB 移行手順（Mac Mini、既存デプロイからの切り替え）

Postgres 版が既に Mac Mini 上で稼働・初回バックフィル済みの状態からの移行。

1. `sudo systemctl disable finance-dwh-transform.timer`（移行中に日次実行が走らないように。
   Postgres 版からの移行作業中に一時停止した状態のまま）
2. `git pull origin main` で DuckDB 版を取得
3. `sudo systemctl stop finance-dwh-postgres.service`
   `sudo systemctl disable finance-dwh-postgres.service`
   `sudo rm /etc/systemd/system/finance-dwh-postgres.service`
4. `sudo cp systemd/finance-dwh-transform.service /etc/systemd/system/`
   （`After=`/`Requires=` の更新版で上書き）
5. `sudo systemctl daemon-reload`
6. `compose/.env` を更新（`PGDATA_DIR`/`POSTGRES_*` を削除、`DATA_DIR` を追加。上記参照）
7. `docker pull` + `docker tag` で `finance-dwh-transform:latest` を更新（deploy workflow
   を回すか手動で。deploy workflow は旧イメージの `docker image prune -f` も行う）
8. 動作確認: `sudo systemctl start finance-dwh-transform.service` →
   `journalctl -u finance-dwh-transform.service` で landing 取り込み・dbt build・
   レポート URL を確認
9. 実スケール（2000万行超）での初回 landing 投入・cleansed フルビルドの所要時間を計測
   （ローカルサンプルでは 0.2〜8秒だが、実データでの検証はここが初回）
10. 問題無ければ `sudo systemctl enable --now finance-dwh-transform.timer`
11. Postgres 版のデータ（`/home/ikuty/finance-dwh/data/pgdata`）は当面残す
    （ロールバック用）。安定稼働を確認後に `sudo rm -rf` で削除する
12. `docker image rm finance-dwh-postgres:latest ghcr.io/ikuty/finance-dwh-postgres:latest`
    で不要イメージを削除

## 実装状況（2026-09-11 時点）

- ローカル: pytest / mypy --strict / `docker compose` フルフロー（コンテナ含む）緑。
- 未了: 上記移行手順の Mac Mini での実施、実スケールでの性能検証。
