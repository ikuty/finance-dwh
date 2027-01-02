# finance-dwh

`finance-lake`（レイク層）の後段を担う**ウェアハウス層**のリポジトリ。raw / cleansed /
mart の 3 層からなる DWH を、同じ Mac Mini 上に **DuckDB + dbt Core（dbt-duckdb）+
Prefect + docker compose** で構築する。全体像は `docs/architecture.md`、raw/landing の
抽出詳細は `docs/raw_landing_design.md`、デプロイは `docs/deployment_design.md`。

**mart層の指標（算出方法・計算式・企業固有パッチ等）は常に `docs/mart_indicators.md`
に記載する。** `dbt/models/mart/*.sql`・`dbt/models/intermediate/*.sql`の指標定義を
追加・変更した場合は、同じ変更の中で必ず`docs/mart_indicators.md`も最新の状態に
更新すること（正とするのは常にSQL本体、このドキュメントはその要約）。常に可読性を
意識し、**表で構造を理解させることを優先し、表の外の文章は最小限**にすること。

**2026-09-11: PostgreSQL + file_fdw から DuckDB + Parquet へ全面移行した**（下記参照）。
旧 Postgres 実装は git 履歴（`afc45c7`〜`5ea9b52`）に残る。

## ブランチ戦略（2026-09-16決定）

git-flowの修正版。従来の「mainへ直接コミット」は廃止した。

- `main`: リリース対象のみ。
- `dev`: `main`から派生。日常の開発はここに積む。
- `feature/*`: `dev`から派生。新規開発・機能改修用。PRのbaseは`dev`。
- リリース時: `dev`→`release`→`main`の順にmergeしてデプロイする。

マージ方式（GitHubにはマージ先ブランチごとの強制設定は無いため、運用上の約束事として
手動で選択する。squash・merge commitとも両リポジトリでリポジトリ設定上は有効化済み）:

| 遷移 | マージ方式 |
|---|---|
| `feature/*` → `dev` | squash merge |
| `dev` → `release` | merge commit |
| `release` → `main` | merge commit |

GitHub上のdefault branchは`main`のまま変更していない。PRのbaseは都度明示的に`dev`を
指定すること（省略すると`main`向けになってしまう）。

ブランチ保護はrulesetで行う（`protect-dev`・`protect-release`・`protect-main`）。3ブランチとも
削除・force push禁止、PR必須、必須チェックはCIの`check`ジョブ1つ。

## Claude の作業ルール（Claude Code・Claude Duet 共通、2026-12-16追加）

- **ブランチ・PR**: `dev`から`feature/*`（機能）・`fix/*`（不具合）・`docs/*`（文書）を切り、
  PRのbaseは必ず`dev`。タイトルとコミットは`種別(範囲): 内容 (#Issue番号)`の形で日本語
  （例: `fix(mart): … (#107)`）。
- **PR本文**: 「問題・目的」「変更」「確認したこと」「本番データで確かめること」を分けて書く。
  確かめていないことを確かめたと書かない。
- **ユーザーが行うこと**: PRのマージ（squash）、`dev`→`release`→`main`の昇格、Mac Miniへの
  デプロイ（workflow_dispatch）。Claudeはリリース PR の本文の下書きまで行ってよい。
- **ユーザーのOKが要る操作**: landingの再抽出（`--force`）、`--full-refresh`、seedの変更、
  Mac Mini上のデータの削除・移動、ruleset・Secrets・リポジトリ設定の変更、依存の
  メジャー更新。
- **本番データでの検証は読み取りのみ**。Mac Mini（tailnet内）に届くのはMac Miniや
  tailnet上で動くセッションだけで、クラウドのセッション（Claude Duet等）は届かない。
  届かないときは、PR本文の「本番データで確かめること」に手順と期待値を書いて渡す。
- **dbtのSQLの構文はCIが確かめる**（2026-12-16〜）: CIの`check`ジョブが`dbt compile`後の
  SQLをモデル・データテスト1件ずつDuckDBのパーサーで解析する（`transform/validate/dbt_sql_syntax.py`。
  #192のカンマ抜けは以前の`dbt parse`だけのCIを通り、本番の日次ジョブで初めて失敗した）。
  手元では`cd dbt && DBT_TARGET=ci dbt compile --no-partial-parse --profiles-dir . && cd .. &&
  python transform/validate/dbt_sql_syntax.py`。見るのは構文だけで、列名・テーブル名の誤りや
  `select a b`のような別名として読めてしまうカンマ抜け、post_hookは検出しないので、
  それらは引き続きPR本文の「本番データで確かめること」に書く。
- **指標を変えたら`docs/mart_indicators.md`も同じPRで更新する**（下記の既存ルール）。
- **秘密情報**: `.env`・鍵・トークンをコミットしない（PRごとにgitleaksが走る）。
  PR・Issueにも書かない。
- **このファイルの「現状」は、変更をマージするPRの中で更新する**（古いままだと次の
  セッションが古い前提で動くため）。

## 固有の設計判断

- **DuckDB は組み込み型（サーバなし）**。永続化される実体はホスト上の **Parquet
  ファイル**（+ スキーマ情報だけの小さい `.duckdb` カタログファイル）。「コンテナ内に
  デーモンを置かない」方針に完全に沿う（Postgres 版で唯一の常駐例外だった
  `finance-dwh-postgres.service` は不要になり廃止した）。
- **移行の理由（実測、2026-09-11）**: Postgres + `file_fdw` は `raw__edinet_csv_facts`
  の `count(*)` が実機で **約12分**（20.5M行・82,631個の gzip・述語プッシュダウン不可）、
  `cleansed__edinet__facts` の初回 incremental ビルドが **約30分**（HDD 上の外部ソート）
  だった。同じデータを DuckDB + Parquet に移したところ、**dbt build 全体が 0.2〜8秒**
  （コンテナ起動込み）に短縮。詳細は `docs/raw_landing_design.md`。
- **raw 層は用途によって方式が違う**（無理に統一しない）:
  - `raw__edinet_document_index`（書類一覧 JSON）: DuckDB のネイティブ JSON リーダーで
    レイクを **直接 glob 読み**する dbt view モデル。中間ステップ不要（JSON は軽量）。
  - EDINET CSV 明細: DuckDB 自身の CSV パーサーが EDINET の長大なテキストブロック
    （引用符付きフィールドが数万文字）で解析エラーになることを実機で確認したため、
    **CSV を DuckDB に読ませない**。`edinet_csv_fdw.py`（Python の csv モジュール、
    テスト済み）でパースし、日付単位で Parquet（`landing.edinet_csv_facts`）へ書く。
- **landing 層**（CSV facts のみ）: `transform/flows/load_edinet.py`（Prefect task、
  dbt の外）が `{DATA_DIR}/landing/edinet_csv_facts/file_date=YYYY-MM-DD/part.parquet`
  を日付ごとに書く。対象日 = 直近 `LANDING_LOOKBACK_DAYS`(7) 日 ∪（レイクに日付
  ディレクトリがあるが landing にまだ無い日）。1 日ぶんは列指向集約 + pyarrow Table
  経由で DuckDB `COPY` → 一時ファイル→rename でアトミックに置換。実測 15〜20万行/秒。
- **cleansed 層**: dbt-duckdb の `materialized='external'`（`location=...parquet`）で
  Parquet へ直接書く。Postgres 版にあった incremental（delete+insert・透かし・既存行
  再結合）は**廃止し、常に全量 rebuild**にした。DuckDB は landing の全量読み込み自体が
  速く、複雑な仕組みを持つ理由が無くなったため（実データ規模で遅くなったら日付
  パーティション単位の再構築に戻す）。現状は `cleansed__edinet__documents`（毎回
  rebuild、上場会社のみ、docID で名寄せ）と `cleansed__edinet__facts`（同上）のみ。
  jpx・mart は用途が固まってから。
- **landing の source 宣言**: dbt-duckdb の `source` + `meta.external_location`
  （`read_parquet(...)`）で、DuckDB の `read_parquet` を直接 source として使う。
  `hive_partitioning=false` を明示すること（`file_date=YYYY-MM-DD` というディレクトリ名
  から DuckDB が Hive パーティショニングを自動検出し、ファイル内の file_date 列
  （VARCHAR で書いている）を DATE 型の値で上書きしてしまう実機確認済みの挙動がある。
  書き込み自体は常に正しい）。
- **JPX 形式C（株式相場表・詳細日次）は PDF テキスト化＋構造化まで実装済み**（2026-09-13）。
  レイクの PDF（`jpx-daily-pdf-dl/raw/detailed-daily/{yyyy}/{mm}/{dd}/stq.pdf`）から
  セクション1（立会市場普通取引）の銘柄別明細を取り出す。単純なテキスト抽出では
  PDF 生成時の描画順序により列順が保持されないことを実機で確認したため、
  `pdfplumber` で座標（x0）とフォントサイズを保持した単語データを取り出す
  Stage1（`jpx_stq_pdf.py`、landing.jpx_stq_words）と、そこから銘柄別明細に
  構造化する Stage2（`jpx_stq_facts.py`、landing.jpx_stq_facts）に分離した
  （EDINET と同じ「重い処理と変わりやすいロジックを分ける」考え方）。cleansed
  （`cleansed__jpx__stq_prices`）は毎回全量 rebuild（EDINET と同じ理由。実測
  28日分・124,403行の型付けが0.024秒で、incremental 化の理由が無い）。
  検証として dbt の singular テストで **OHLC整合性**（前場・後場それぞれ
  安値<=始値・終値<=高値）と **VWAP再計算**（売買代金÷売買高との照合、列の
  取り違えを検出できる検算）を追加した。詳細は `docs/raw_landing_design.md`
  「JPX 形式C」参照。セクション1以外の取引種別（ToSTNeT等）は未対応（Stage1
  は全ページ分保持しているため対象を広げても Stage1 の再実行は不要）。
  Postgres 版にあった `jpx_catalog_fdw.py`（ファイル目録のみ）は削除済み
  （git 履歴に残る）。
- **JPX 形式B（株式相場表・月次簡易OHLC、確定済み過去アーカイブ、2020-01〜
  2025-09の69ヶ月）も実装済み**（2026-09-13）。形式Cより単純（市場区分・
  業種の見出しが無い単一フラット表、日付が各行にある）だが、実機で3つの
  重大な落とし穴を発見した:
  1. OHLC8列は数値が右揃えのため**x0ではなくx1（右端）で列判定する必要が
     ある**（低位株の短い数値はx0が隣列の境界を越えて誤分類される）。
  2. **列座標は固定できない**。PDF生成ソフトウェアが2022年12月→2023年1月
     でAntennaHouse→iTextに切り替わるのに加え、AntennaHouse世代内でも
     月によって座標が変動する（69ヶ月一括バックフィルを実行して初めて
     発覚。2020-01分だけ想定の1/1600以下の行数しか取り込めなかった）。
     固定座標定数を諦め、**各月PDFのヘッダー行から列境界を動的に算出する**
     方式に設計変更した。AntennaHouse世代はコード・名称がスペース無しで
     1トークンに結合される（例:"13010極洋"）ため、「数字の後に非ASCII
     文字が来る」ことを目印に分離する。
  3. **メモリ逼迫でMac Miniが到達不能になった**（物理メモリ7.7GB）。
     1ヶ月ぶんの単語（実測100万語超）を`list()`で一括保持していたことに
     加え、**pdfplumberがページごとの解析結果を内部キャッシュし続ける**
     ため、ページ単位でストリーム処理するだけではピークメモリが下がら
     なかった（実測約9.8GB）。`page.flush_cache()`を追加してピーク約
     173MB（約56分の1）に削減した（`jpx_stq_pdf.py`、形式Cとも共通の
     Stage1のため一括対応）。
  銘柄コードも新体系（2024年1月導入、英字が途中に混在する5桁コード）に
  対応。1ファイル=1ヶ月ぶんを日付ごとの`landing.jpx_monthly_ohlc_facts`
  パーティションへ書き分け、「取り込み済み」は本体と別ディレクトリの
  月次マーカーで判定する（確定済みアーカイブのため、EDINET/形式Cのような
  遡及窓は不要）。4世代サンプル（2020-01/2022-12/2023-01/2025-09）で
  OHLC違反0件を確認済み。詳細は `docs/raw_landing_design.md`「JPX 形式B」
  参照。
- **mufg-corporate-actions（株式分割・株式併合・商号変更、2026-09-16追加）**:
  レイク層は週次（月曜）で3ページの生HTMLをそのまま保存するのみ。DWH側で
  `transform/fdw/mufg_corporate_actions.py`（BeautifulSoup、`html.parser`
  バックエンド）がパースし、`load_mufg_corporate_actions.py`が
  `landing.mufg_stock_splits` / `mufg_stock_consolidations` /
  `mufg_company_name_changes`へ書く。3ページとも**列構成が異なる**
  （分割7列・併合5列・商号変更4列）ため独立したdataclass・パース関数を持つ。
  **各ページはその時点での全履歴＋今後の予定を毎回まるごと再掲載する形式**
  （実機確認: 3ページとも2002年8月まで遡る）のため、EDINET/JPXのような
  「日付ごとに独立したファイル」ではなく「バックフィル」という概念が存在
  しない。landingは週ごとに`file_date=YYYY-MM-DD`で蓄積する（監査証跡）が、
  **cleansedはlandingの最新file_dateのみを読む**（古い週のスナップショットは
  新しい週に完全に包含されるため）。比率列（"1：2"、"10株→1株"）はcleansedで
  `ratio_before`/`ratio_after`のdecimal 2列に分割する（実データで書式が完全に
  一貫していることを確認済み）。個人利用限定
  （`services/mufg-corporate-actions/CLAUDE.md`参照、kabu.com利用規約により
  商用利用・第三者への再配信は不可）。処理量が常に小さい（週次・3ファイルの
  み）ため、JPX-C/EDINETのようなrecent/backlog分割は不要で常に`dbt_build`
  より前に置く。
- **Prefect は ephemeral 実行**（常駐サーバ・ワーカーなし）。フロー `daily_transform` を
  `python -m flows.daily_transform` で単発実行。UI が要るようになったら通電枠限定の
  `prefect-server` compose サービスを後付け。
- **実行レポート**: フローが `dbt build` の後に HTML を生成し、S3（`ikuty-finance`
  バケット、キー `finance-dwh/run_report.html`、finance-lake と共用）へ上げて Slack へ
  URL 付き通知。`upload_report_to_s3` / `send_slack_notification` は finance-lake の
  `fetch_documents.py` と同実装（失敗はログのみ、`unfurl` 無効）。dbt 失敗時も
  レポート/S3/Slack まで実行してから非ゼロ終了する。レポートは cleansed・
  intermediate・mart の Parquet の行数を数える（対象は`transform/report/run_report.py`の
  `COUNTED_RELATIONS`。DuckDB での読み取りは高速なので、Postgres 版のような「直接数えない」
  制約は無い）。JPX（形式B/C）の行数・最新日も含む（当初は未移行のため含めていなかった）。

## 2026-09-13以降の主な変更

- **`cleansed__edinet__facts`をincrementalへ変更**（2026-09-17〜20）: landingが
  813日・2.8GBまで積み上がった結果、`materialized='external'`での毎回全量
  rebuildがdbt build全体の95%（980秒）を占めるようになったため。DuckDBネイティブ
  テーブル（`materialized='incremental'`）＋`post_hook`でのParquetエクスポートに
  変更した。粒度もcontext_idの意味の誤解（相対年度ラベルを絶対年度と誤認）を
  修正し、doc_id単位（1行=1書類内の1項目）に変更した。詳細はモデルSQL冒頭コメント
  参照。
- **`cleansed__edinet__report_periods`を新設**（2026-09-19）: 銘柄×期の期間
  ディメンション。`filer_category`（company/fund/reit/infra_fund/etf）・
  `regime`（旧制度/移行期/新制度）の判定を持つ。
- **mart層の拡充**: `mart__edinet__financial_indicators`（2026-09-20、J-GAAP/IFRS/
  US GAAPをcoalesce）を皮切りに、`mart__jpx_edinet__disclosed_fundamentals`・
  `mart__jpx_edinet__daily_valuation_indicators`（2026-09-26、JPX株価×開示指標）・
  `mart__jpx_edinet__quarterly_fundamentals`（J-Quants比較検証用）を追加。J-Quants
  API（第三者データ）との比較検証でF1〜F4の特殊処理（企業固有パッチ）を発見・
  修正した（詳細は`docs/jquants_validation.md`・`docs/mart_indicators.md`参照）。
- **REIT（投資法人）対応完了**（2026-10-11〜13）: EDINET書類一覧APIの`secCode`が
  REITで常にNULLになる構造的欠落を`formCode`（`07B`/`10B`始まり）で回避。絶対額系
  指標はEDINETの生タグ（`jppfs_cor:`、通常企業と共通）、1口当たり系（EPS/BPS相当）
  はEDINETに構造化タグが存在しないため`ir-disclosure-dl`経由のTDnet/JPX決算短信
  iXBRL（`tse-re-t:`）から取得する設計にした。`cleansed__ir_disclosure__reit_ixbrl_facts`・
  `intermediate__edinet__reit_financial_facts`・`mart__edinet__reit_financial_indicators`
  を新設。sec_codeはDEIタグで補完（REITもsecCode常時NULLのため、2026-10-13修正）。
  本番デプロイ済み。
- **ETF（上場投資信託）対応完了**（2026-10-17〜18）: REITと異なり`formCode`が他の
  国内投資信託と完全に共有され判別不能、DEI証券コードタグも運用会社依存で
  信頼できないため、`finance-lake`側でJPX公式ETF一覧とのファンド名称照合により
  確認した`edinet_etf_fund_issuers`seed（332件、複合キー`(edinet_code, fund_code)`）
  で判定する。1口当たり指標はTDnet/JPX決算短信がPDFのみ（iXBRL化されていない）かつ
  ETFの市場価格が基準価額とほぼ一致する性質があるため見送り、絶対額指標のみを
  対象にした。`intermediate__edinet__etf_financial_facts`・
  `mart__edinet__etf_financial_indicators`を新設。実装中に`raw__edinet_document_index`の
  JSON型推論バグ（`fund_code`等5列がDuckDBの`read_json_auto`で`JSON`型に推論され
  `cast(... as varchar)`がJSON直列化された値を返す不具合）を発見・修正した。
  2026-10-20に`dev`へマージ（#62）し、本番デプロイ済み。
- **`cleansed__edinet__facts`のfull-refresh時メモリ問題への対処**（2026-10-18）:
  上記参照、「既知の制約」（`README.md`）参照。
- **jquants-dlのcleansed層を追加**（2026-10-25）: `cleansed__jquants__daily_quotes`・
  `cleansed__jquants__listed_master`（finance-lake側jquants-dlが取得するJ-Quants
  APIの生JSONを型付け）。既存の`cleansed__jpx__stq_prices`（東証日報PDF由来）とは
  完全に独立したテーブルとして持つ。突合調査で発見したTOKYO PRO Market上場ETN/ETF
  39件の業種分類ギャップ（`cleansed__jpx__stq_prices`側）も同時に修正した
  （`jpx_tpm_fund_codes`seed追加）。
- **dbt-docs-genサービスを追加**（2026-10-25）: `dbt docs generate`で生成した静的
  ファイルをS3（`finance-dwh/docs/`、既存のikuty-financeバケット共用）へアップロード
  し静的ホスティングする。サービスチェーンの最後（transform完了後）に実行。

## 2026-10-31以降の主な変更（2026-12-16追記）

詳細は各PR・Issue。指標の定義は`docs/mart_indicators.md`。

| 時期 | 変更 | 主なPR・Issue |
|---|---|---|
| 2026-10-31 | dbt build後にmartのParquetをVPS（ikuty.com）へ転送する`finance-dwh-mart-transfer`を追加。VPS上のMCPサーバ（`finance-poc/mcp-mart`）が参照する。設計は`docs/mart_transfer_design.md` | #69・#70・#72 |
| 2026-11-01 | PER・PSR・配当利回り・益回りをTTM（直近12か月）に補正 | #76 |
| 2026-11-05〜08 | PBRを決算短信（2026-10-01から取り込み、#33）の純資産から推定したBPSで埋める（`intermediate__ir_disclosure__bps_estimates`）。決算短信のバックログ取り込みに時間予算を設け、PDFのテキスト化をPyMuPDFへ変更 | #90・#95・#103（#94） |
| 2026-11-07 | 東証日報に無い（銘柄, 日付）の株価をJ-Quantsで補完 | #100（#99） |
| 2026-11-12〜12-13 | 決算短信の配当表を配当のソースに加え、配当利回り・予想配当利回りを追加。配当表の書式の変種に順次対応 | #110（#108）、#165系 |
| 2026-11-16〜29 | 決算短信の1株当たり純資産の直接利用、開示後の最初の営業日と会計期の列、BPS推定の安全装置の見直し | #131・#135・#153・#162（#106・#139） |
| 2026-12-09 | REITのマートを拡充（投資口分割の調整列、決算短信だけの期、営業収益・業績予想、元の提出日） | #171〜#180（#170） |
| 2026-12-13〜16 | REITの日次バリュエーション`mart__jpx_edinet__reit_daily_valuation_indicators`を追加し、中間期の行の扱いを修正 | #191・#195（#107） |
| 2026-12-20 | 業績予想修正PDFの配当予想を予想配当利回りに反映（`forecast_dividend_basis`を追加）。決算短信の年間配当の合計「－」が0円になる問題を修正 | #165 |
| 2026-12-21 | ir-disclosure-dl（決算短信・業績予想修正・REIT）の取り込み済み判定を、レイクの目録（finance-lake側の書き込み記録）とlandingのdocidの控えで行う（`flows/lake_ir_index.py`）。メタデータJSONの全件走査（HDDで1回約21分）をやめる。詳細は`docs/raw_landing_design.md` | #209 |
| 2026-12-24 | 業績予想修正PDFで、内訳（普通配当・記念配当）つきの表の合計を読み違える問題を修正。取り込み済みの書類を保存済みのテキストから読み直す`flows/reextract_ir_disclosure_forecast_revision_facts.py`を追加 | #165 |

## 依存

Python 3.12。外部依存は `transform/` のみ: `dbt-core` / `dbt-duckdb` / `duckdb` /
`pyarrow` / `prefect` / `boto3` / `pdfplumber`（JPX PDF のテキスト化、`py.typed`
同梱のため追加 stub 不要）/ `pymupdf`（決算短信 PDF のテキスト化、2026-11-08追加。AGPL、
依存を引き込まない1.26系にピン留め、`py.typed`なしのため`# type: ignore[import-untyped]`）/ `beautifulsoup4`（mufg-corporate-actionsのHTMLテーブル
解析、2026-09-16追加。標準ライブラリのみでの実装は現実的でないための例外。
lxml等のC拡張依存は増やさず`html.parser`バックエンドのみ使用）。開発は
`requirements-dev.txt`（+ `mypy` / `pytest` / `boto3-stubs` / `pyarrow-stubs`）。
`mypy --strict` + `pytest`。CSV 抽出ロジック（`transform/fdw/edinet_csv_fdw.py`）は
標準ライブラリのみ。

## Mac Mini 上のパス

- リポジトリ: `/home/ikuty/finance-dwh`
- compose + `.env`: `/home/ikuty/finance-dwh/compose/`
- DuckDB カタログ・landing・cleansed の Parquet: `/home/ikuty/finance-dwh/data/`
  （HDD 側。`DATA_DIR` としてコンテナに `/data` で bind mount）
- systemd unit: `/etc/systemd/system/finance-dwh-{transform.service,transform.timer}`・
  `finance-dwh-mart-transfer.{service,timer}`（2026-10-31追加）・
  `dbt-docs-gen.{service,timer}`（2026-10-25追加）
  （常駐サービスは無い。旧 `finance-dwh-postgres.service` は廃止）
- systemd テンプレートは `<user>` プレースホルダを持たず `/home/ikuty/...` で確定済み
  （finance-lake で `<user>` 未置換により 2 日ジョブが止まった事故を踏まえた判断）。

## 実行順序（通電枠 04:00-06:00 JST）

jpx 04:01:00 → edinet 04:01:30 → mufg-corporate-actions 04:01:40（週次・月曜のみ）
→ ir-disclosure-dl 04:01:42 → jquants-dl 04:01:43（finance-lake側）→
**transform 04:01:45** → **mart-transfer 04:01:46**（2026-10-31追加）→
**dbt-docs-gen 04:01:48**（サービスチェーンの最後）→ shutdown 04:02:00。
`finance-dwh-transform.service` は `After=` で lake 各ジョブの完了を待つ。
`finance-dwh-mart-transfer.service` は `After=finance-dwh-transform.service`、
`dbt-docs-gen.service` は `After=` に transform と mart-transfer の両方を持つ（dbt docs
generate は dbt build 完了後のカタログ情報が必要で、mart の配信を docs より優先するため）。
`finance-lake/systemd/finance-lake-shutdown.service` の `After=` には
`finance-dwh-transform.service`・`finance-dwh-mart-transfer.service`・`dbt-docs-gen.service`
が追記済み。

## 現状（2026-12-20 時点）

- DuckDB/Parquet化・JPX形式B/C・mufg-corporate-actions・REIT・ETF・J-Quants・決算短信の
  取り込みまで実装し、本番デプロイ済み。cleansed層は`cleansed__edinet__facts`のみ
  incremental、他は全量rebuild。
- 業績予想修正PDFの配当予想は、2026-12-20から取り込み、本番に反映済み（#203、過去分は12/23に取り込み）。
  読み取り精度の測定は`docs/forecast_revision_measurement/`。
- 日次ジョブの再実行ワークフロー`finance-dwh-rerun.yml`（2026-12-21）: deployと同じTailscale+SSHで、
  制限付きユーザー`dwhrerun`がtransform・mart-transferの開始・状態確認だけを行う（`ops/rerun/README.md`）。
  Mac MiniとSecretsへの設置は未了。電源は扱わないので、止まっていればfinance-toolsの`power`で先にupする。
- ir-disclosure-dlの取り込み済み判定の高速化（2026-12-21、#209）は未デプロイ。レイクの目録は
  finance-lake側のデプロイと`manifest.py rebuild`（Mac Mini上で1回、全件走査）が済むまで無く、その間は
  従来どおり全件走査で判定する（landingのdocidの控えだけ先に効く）。
- 決算短信は、レイク側が同じPDFを2つの日付に保存することがあり、cleansedでdocidごとに
  最初の1行に絞っている（2026-12-17）。レイク側（ir-disclosure-dl）の割り当ての修正は未対応。
- mart層（7モデル、指標定義は`docs/mart_indicators.md`）:

  | モデル | 内容 |
  |---|---|
  | `mart__edinet__financial_indicators` | 事業会社の期ごとの財務指標 |
  | `mart__edinet__reit_financial_indicators` | REITの期ごとの財務指標 |
  | `mart__edinet__etf_financial_indicators` | ETFの期ごとの財務指標（絶対額のみ） |
  | `mart__jpx_edinet__disclosed_fundamentals` | 銘柄（jpx_code）×開示ごとの財務指標 |
  | `mart__jpx_edinet__daily_valuation_indicators` | 株式の日次バリュエーション（PER・PBR・配当利回り等） |
  | `mart__jpx_edinet__reit_daily_valuation_indicators` | REITの日次バリュエーション（PBR・分配金利回り等） |
  | `mart__jpx_edinet__quarterly_fundamentals` | EDINETと決算短信の実績値を1本にまとめたもの（J-Quantsとの比較にも使う） |

- martは毎朝VPSへ転送され、MCPサーバ経由でClaudeから読める（`docs/mart_transfer_design.md`）。
- 開いている課題はGitHub Issueで管理する（2026-12-16時点で#106・#107・#109・#130・#165・#170）。
- 未対応: `cleansed__edinet__facts`の`max_file_date`チャンク分割の運用手順の整備（現状は
  手動バッチ実行）。jpx のファイル目録（raw層）・形式A・セクション1以外の取引種別。
  CIでのdbtのSQLの列名・テーブル名の検証（構文は2026-12-16からCIで検証、上記「Claude の作業ルール」参照）。

## 次にやること（2026-12-24 時点）

| 項目 | 内容 | ユーザーのOK |
|---|---|---|
| 移動平均 | 日次マートに5・25・75日の移動平均（`ma_5`・`ma_25`・`ma_75`と`close_split_adjusted`）を足した。残り: Mac Miniのデータのコピーで値と所要時間を確かめる。MCP（finance-poc）への列の追加とVPSへのデプロイ（MCPの説明文は`close`を調整済みとしているが、実際は無調整なので合わせて直す） | 要（コピーの作成・デプロイ） |
| 古い期の訂正 | 日次マートは提出日時が最新の書類を使うため、古い期の訂正が後から出ると値が古い期に戻る（未対応。影響の件数は未集計） | 方針の判断が要る |
| レイク移行(段階5) | `LAKE_BACKEND=fs\|s3`で読み先を切り替える(#218)。取り込み・再抽出・dbtの対応は実装済み(dbtが読む原本は`flows/lake_mirror.py`で`/data/lake_mirror`に写す)。残り: `lake-dwh`の鍵(finance-infra)を適用した後、別の`DATA_DIR`で`s3`を1回動かして`fs`と比べる。取り込み完了を待つ処理(`flows/wait_for_lake.py`、`s3`のときだけ、期限05:00 JST)は実装済み。残り: 切り替え | 不要(切り替えは要) |
| 業績予想修正の読み直し | 内訳つきの表の修正（2026-12-24）を取り込み済みの書類に効かせる。`flows.reextract_ir_disclosure_forecast_revision_facts`を`--dry-run`で確かめてから実行（変わるのは4件の見込み） | 要（landingの書き換え） |
| 決算短信のlandingの再抽出 | 配当性向の列がある会社（加賀電子等）・7列の表（9628・2301）は、過去分を再抽出しないと直らない。合計「－」の0円はcleansedで直るため再抽出は不要 | 要（`--force`） |
| 読めない修正 | `unknown`の85件（2026-08-24〜12-23）。期中の分割で合計が「－」37件、表が見つからない14件、対象期が分からない12件、PDFに文字が無い9件等 | 不要 |
| 効力発生前の分割を織り込んだ予想 | 注記から見分ける方法を検討（内外テック等） | 不要 |
| 終わった期の予想の持ち越し | `forecast_dividend_period_end`が過去の行をNULLにするか決める（2026-12-18で51銘柄） | 方針の判断が要る |
