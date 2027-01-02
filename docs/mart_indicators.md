# mart層 指標定義一覧（2026-11-05時点）

mart層の各指標について、どのような計算式・ソースで集計しているかをまとめる。
実装が変わったらこのドキュメントも合わせて更新すること（正とするのは常に
`dbt/models/mart/*.sql`・`dbt/models/intermediate/*.sql`本体で、このドキュメントは
その要約。詳細な根拠・実機確認の経緯は各SQLのコメント、またはJ-Quants比較検証の
経緯は`docs/jquants_validation.md`を参照）。

## 会計期と指標の参照期間（全体像）

以降の指標定義を読む前提となる図解。図は`docs/img/`のSVG（3月決算・新制度の例）。
正とするのは各SQL。

### 図1　会計期（`period_type`）と開示が持つ「期間」の長さ

![会計期と開示の構造](img/mart_fiscal_period_structure.svg)

| `period_type` | 提出書類 | 集計期間（フロー項目） | 提出ラグ | 制度 |
|---|---|---|---|---|
| `annual` | 有価証券報告書 | 期首〜期末（12か月） | 期末+約87〜90日 | 全期間 |
| `q1` / `q3` | 四半期報告書 | 期首からの累計（3 / 9か月） | 期末+約43日 | 旧制度のみ（2024-04廃止） |
| `q2` | 四半期報告書 | 期首からの累計（6か月） | 期末+約43日 | 旧制度のみ |
| `half` | 半期報告書 | 期首からの累計（6か月） | 期末+約44日 | 新制度（`q2`の後継） |

| 項目の性質 | 開示が持つ値 | 該当する列（`mart__edinet__financial_indicators`） |
|---|---|---|
| フロー（期首からの累計値） | `period_type`ごとに1〜12か月分が混在 | `sales` `net_income` `ordinary_income` `eps` `diluted_eps` `comprehensive_income` `operating_cf` `investing_cf` `financing_cf` `dividend_per_share` |
| ストック（`period_end`時点） | 期の長さに依存しない | `total_assets` `net_assets` `bps` `capital` `cash_and_equivalents` `shares_outstanding` |
| 比率（開示値そのまま） | 開示書類の自己計算値 | `equity_ratio` `roe` `per` `payout_ratio` |

四半期報告書は「単独四半期」と「期初来累計」が共存しうるため、累計を優先する（特殊処理F1）。

### 図2　TTM（直近12か月）補正

![TTM補正](img/mart_ttm_adjustment.svg)

| 対象 | 式 | 実装 |
|---|---|---|
| `eps_ttm` `sales_ttm` `dividend_per_share_ttm` | annual行: 自分自身 / それ以外: ①今回累計 + ②直前通期 − ③1年前の同時点累計 | `mart__jpx_edinet__disclosed_fundamentals` |
| `bps` `shares_outstanding` | ストック項目のためTTM化しない | 同上 |

詳細（月一致の判定・決算期変更企業の多重マッチ対策）は後述の「TTM(直近12か月)補正」参照。

### 図3　指標ごとの参照期間（`mart__jpx_edinet__daily_valuation_indicators`）

![指標ごとの参照期間](img/mart_indicator_reference_periods.svg)

取引日`t`には、`submit_date_time <= t`を満たす**直近の開示**（図では`half`）を使う。

`t`の終値（`close`）は、東証日報（`stq_prices`、2025-09〜／`daily_ohlc`、2020-01〜2025-09）を正とする。日報は翌営業日以降にならないと出ないため、日報に無い（銘柄, 日付）に限り、J-Quantsの調整前終値（`cleansed__jquants__daily_quotes`）で補う（`intermediate__jpx__daily_prices`、Issue #99）。日報が後から追いつけば日報の値になる（両者の終値は一致することを実測で確認済み）。

| 指標 | 株価 | 開示値 | 開示値の参照期間 | 分割・併合調整 |
|---|---|---|---|---|
| `per` | `t`の終値 | `eps_ttm` | **TTM 12か月**（最新開示の期末まで） | `adj_ratio`（権利落ち日基準） |
| `earnings_yield` | `t`の終値 | `eps_ttm` | TTM 12か月 | `adj_ratio` |
| `psr` | `t`の終値（`market_cap`経由） | `sales_ttm`・`shares_outstanding` | 売上: TTM 12か月 / 株数: 期末時点 | 株数: `shares_adj_ratio`（期末側は効力発生日基準、`t`側は`close`と同じ権利落ち日基準）。売上は不要 |
| `dividend_yield` | `t`の終値 | **期末が最も新しい直近12か月配当**（EDINETのTTM配当、または決算短信の配当表から算出。出所は`dividend_basis`） | TTM 12か月 | 配当自身の`period_end`の係数（効力発生日基準） ÷ `t`の係数（権利落ち日基準） |
| `forecast_dividend_yield` | `t`の終値 | 直近の決算短信または業績予想修正の**予想年間配当**（出所は`forecast_dividend_basis`） | 予想（当期、通期決算短信は次期） | 開示日時点の係数（効力発生日基準） ÷ `t`の係数 |
| `pbr` | `t`の終値 | **期末が最も新しいBPS**（EDINET年次のBPS、または決算短信の純資産からの推定BPS。出所は`pbr_basis`） | **期末時点**（TTM化しない）。直近の開示が半期・四半期でも、決算短信があれば最新期末の推定BPSを使う | BPS自身の`period_end`の係数 ÷ `t`の係数（`adj_ratio`と同じ権利落ち日基準） |
| `market_cap` | `t`の終値 | `shares_outstanding` | 期末時点（調整係数を`period_end`で取得するため期末扱い） | `shares_adj_ratio` |
| `eps_adjusted` / `dividend_per_share_adjusted` | - | `eps` / `dividend_per_share` | 期首からの**累計**（TTM補正前） | `adj_ratio` / `shares_adj_ratio` |

`dividend_yield`も、上記の「直近の開示」ではなく、配当の時系列から**期末が最も新しい行**を選ぶ（EDINETの半期報告書には1株配当が載らないため）。詳細は後述の「配当の時系列と決算短信からの算出」参照。

`pbr`だけは、上記の「直近の開示」ではなく、BPSの時系列から**期末が最も新しい行**を選ぶ（EDINETの半期・四半期にはBPSがほぼ無いため）。決算短信の純資産が前期比0.8倍未満・1.25倍超動いた銘柄は推定せず、古い年次のBPSを繰り越さず`pbr`をNULLにする。詳細は後述の「PBRのBPSと決算短信からの推定」参照（図3のSVGは`pbr`を直近の開示の`bps`として描いており、この経路は反映していない）。

調整係数は「開示の`period_end`時点」と「`t`時点」の比。分子（株価）は常に`t`、分母（開示値）は
`period_end`までの期間のため、**両者の時間差がそのまま分割調整の対象期間**になる（図の赤線）。

### 他のmartとの対応

| mart | 期の扱い |
|---|---|
| `mart__edinet__financial_indicators` | 図1のとおり開示1件=1行。TTM補正なし（開示値そのまま） |
| `mart__jpx_edinet__disclosed_fundamentals` | 図1の行に図2のTTM列を付与 |
| `mart__jpx_edinet__daily_valuation_indicators` | 図3。開示を`t`ごとにASOF JOIN |
| `mart__jpx_edinet__quarterly_fundamentals` | EDINET + 決算短信（`q1`/`q2_half`/`q3`/`annual`）のUNION ALL。TTM補正なし。一意化は`is_preferred_actuals`（同じ日時に複数あれば値の入っている行） |
| `mart__edinet__reit_*` / `etf_*` | fiscal_year・`period_type`の概念なし。grainは`period_end`（決算期末） |

## mart__edinet__financial_indicators

grain: `(edinet_code, fiscal_year, period_type)`。訂正報告書がある場合は
`submit_date_time`最新の1件を採用。

### 基本ルール

| ルール | 内容 |
|---|---|
| 会計基準の優先順位 | 企業自身の`accounting_standard`（DEI由来）を優先。無ければIFRS→J-GAAP→US GAAPの順でフォールバック |
| 連結/個別 | 連結値を優先。個別値へのフォールバックは`has_consolidated=false`の企業のみ（例外は下表） |
| 通貨単位 | 金額系は`unit_id='JPY'`必須（1株当たり指標は`JPYPerShares`）。比率系（pure）は対象外 |
| 連結/個別ルールの例外 | `dividend_per_share`は常に個別値へフォールバック（連結決算企業でも経営指標等表では個別コンテキストのみタグ付けされるのが通例、99.9%）。`shares_outstanding`は下記専用ロジック |

### 指標一覧

| 列名 | 説明 | 単位 | J-GAAP候補item_name（経営指標等） | IFRS候補item_name | US GAAP候補item_name | 特殊処理 |
|---|---|---|---|---|---|---|
| `total_assets` | 総資産額 | 円 | 総資産額 | 総資産額（IFRS） | 総資産額（US GAAP） | - |
| `net_assets` | 純資産額 | 円 | 純資産額 | 親会社の所有者に帰属する持分（IFRS） | 純資産額（US GAAP） | - |
| `equity_ratio` | 自己資本比率 | pure | 自己資本比率 | 親会社所有者帰属持分比率（IFRS） | 自己資本比率（US GAAP） | - |
| `ordinary_income` | 経常利益 | 円 | 経常利益又は経常損失（△） | 対応概念なし | 対応概念なし | - |
| `net_income` | 当期純利益 | 円 | 親会社株主に帰属する当期純利益→無ければ当期純利益の順でcoalesce | 当期利益：親会社の所有者に帰属（IFRS） | 当社株主に帰属する純利益（US GAAP） | F1 |
| `sales` | 売上高 | 円 | 売上高→営業収益→経常収益→営業収入→営業総収入の順でcoalesce | 売上収益（IFRS）→売上収益の順でcoalesce | 売上高（US GAAP） | F1, F2, F3 |
| `eps` | 1株当たり当期純利益（実績） | 円/株 | １株当たり当期純利益又は当期純損失（△） | 基本的１株当たり利益（IFRS） | 基本的１株当たり利益（US GAAP） | F1, F4 |
| `bps` | 1株当たり純資産額 | 円/株 | １株当たり純資産額 | １株当たり親会社所有者帰属持分（IFRS） | １株当たり株主資本（US GAAP） | F4 |
| `roe` | 自己資本利益率 | pure | 自己資本利益率 | 親会社所有者帰属持分利益率（IFRS） | 株主資本利益率（US GAAP） | - |
| `per` | 株価収益率（実績EPSベース、詳細後述） | pure | 株価収益率 | 株価収益率（IFRS） | 株価収益率（US GAAP） | - |
| `operating_cf` | 営業活動CF | 円 | 営業活動によるキャッシュ・フロー | 同左（IFRS） | 同左（US GAAP） | - |
| `investing_cf` | 投資活動CF | 円 | 投資活動によるキャッシュ・フロー | 同左（IFRS） | 同左（US GAAP） | - |
| `financing_cf` | 財務活動CF | 円 | 財務活動によるキャッシュ・フロー | 同左（IFRS） | 同左（US GAAP） | - |
| `capital` | 資本金 | 円 | 資本金 | 対応概念なし | 対応概念なし | - |
| `payout_ratio` | 配当性向 | pure | 配当性向 | 対応概念なし | 対応概念なし | - |
| `diluted_eps` | 潜在株式調整後EPS | 円/株 | 潜在株式調整後１株当たり当期純利益 | 希薄化後１株当たり利益（IFRS） | 希薄化後１株当たり利益（US GAAP） | F1(IFRS/US GAAPのみ), F4(J-GAAPのみ) |
| `comprehensive_income` | 包括利益 | 円 | 包括利益 | 当期包括利益：親会社の所有者に帰属（IFRS）→無ければ当期包括利益 | 当社株主に帰属する包括利益（US GAAP）→無ければ包括利益 | F1(IFRS/US GAAPのみ) |
| `cash_and_equivalents` | 現金及び現金同等物残高 | 円 | 現金及び現金同等物の残高 | 現金及び現金同等物（IFRS） | 現金及び現金同等物（US GAAP） | - |
| `dividend_per_share` | 1株当たり配当額 | 円/株 | １株当たり配当額 | 同左（3会計基準共通item_name） | 同左 | - |

`shares_outstanding`（発行済株式総数、普通株式、shares）は抽出元が異なる:

| 優先順位 | ソース | 判定条件 | カバレッジ |
|---|---|---|---|
| 1 | `intermediate__edinet__dei_facts`「株式の総数等」 | 会計基準・連結スコープに依存しない企業単位の法的事実 | 77,666書類 |
| 2 | 経営指標等「発行済株式総数（普通株式）」（会計基準別モデル、連結優先・個別フォールバック） | 1が無い場合のみ | 35,045書類 |

`accounting_standard`・`has_consolidated`は`intermediate__edinet__dei_facts`から
そのまま引き継ぐ。

### 特殊処理一覧（企業固有パッチ・構造的な例外ルール）

| コード | 処理内容 | 発動条件・対象 | 実装箇所 |
|---|---|---|---|
| F1 | 四半期報告書で「単独四半期(CurrentQuarter)」と「期初来累計(CurrentYTD)」の両コンテキストが共存する場合、累計を優先（単純な`max()`だと数値が大きい方を機械的に選び、損益が四半期で符号反転する企業で誤る） | 全企業（四半期報告書のみ）。対象列は指標一覧表の「特殊処理」列を参照 | 各`intermediate__edinet__{jgaap,ifrs,usgaap}_financial_facts.sql` |
| F2 | 裸の`営業収入`タグ(`jppfs_cor:OperatingRevenue2`、経営指標等の接尾辞なし)を売上高に加算 | seed `edinet_sales_operating_revenue_addback`（17社、個別確認済み） | `intermediate__edinet__jgaap_financial_facts.sql` |
| F3 | `、営業活動による収益`で終わるタグ群（複数件ありうる）の合計を売上高に加算 | seed `edinet_sales_sibling_revenue_addback`（2社、個別確認済み） | `intermediate__edinet__jgaap_financial_facts.sql` |
| F4 | `\|値\|>100万`の異常値を近似値に差し替え（提出者側のXBRL生成不具合と推定）。eps=`net_income÷(発行済株式数−自己株式数)`、bps=`(net_assets−非支配株主持分)÷(発行済株式数−自己株式数)`、diluted_eps=フォールバック後のepsと同値 | seed `edinet_eps_bps_implausible_fallback`（4社、個別確認済み）かつ異常値の期のみ | `intermediate__edinet__jgaap_financial_facts.sql` |

F2・F3は同じ「加算対象は`売上高、経営指標等`タグ自体が存在する期のみ」という
ガード（`net_sales_tag_value is not null`）を共有する。経営指標等が既に`営業収益`
等の完全な集計値にフォールバックしている期に加算すると二重計上になるため
（髙島屋(8233)の半期報告書で実機確認）。

F1〜F4はいずれも、J-Quants API（第三者データ）との比較検証で発見した。詳細な
調査過程・反例企業・全量検証の結果は`docs/jquants_validation.md`参照。

## mart__edinet__reit_financial_indicators

`mart__edinet__financial_indicators`とは完全に独立したモデル（2026-10-12決定、
会計基準の混在・fiscal_year/regimeの概念がREITには無いため）。grain:
`(edinet_code, period_end)`。訂正報告書対応は`mart__edinet__financial_indicators`
と同じ「列単位のlatest-non-null」方式（指標列ごとに、その書類に値が無ければ古い
書類から遡る）。

| 列名 | 説明 | ソース |
|---|---|---|
| `total_assets` | 資産 | `jppfs_cor:Assets`（EDINETの生タグ、経営指標等に相当する構造化集計タグがREITには無い） |
| `net_assets` | 純資産 | `jppfs_cor:NetAssets` |
| `operating_income` | 営業利益又は営業損失 | `jppfs_cor:OperatingIncome` |
| `ordinary_income` | 経常利益又は経常損失 | `jppfs_cor:OrdinaryIncome` |
| `income_before_tax` | 税引前当期純利益又は税引前当期純損失 | `jppfs_cor:IncomeBeforeIncomeTaxes` |
| `net_income` | 当期純利益又は当期純損失 | `jppfs_cor:ProfitLoss` |
| `net_income_per_unit` | 1口当たり利益（EPS相当） | `tse-re-t:NetIncomePerUnitREIT`（ir-disclosure-dl経由のTDnet/JPX決算短信iXBRL。EDINET側に構造化タグが存在しないため） |
| `net_assets_per_unit` | 1口当たり純資産（BPS相当） | `tse-re-t:NetAssetsPerUnitREIT` |
| `distribution_per_unit` | 1口当たり分配金（利益超過分配金を除く） | `tse-re-t:DistributionsPerUnitExcludingDistributionsInExcessOfProfitREIT` |
| `distribution_in_excess_of_profit_per_unit` | 1口当たり利益超過分配金 | `tse-re-t:DistributionsInExcessOfProfitPerUnitREIT` |
| `investment_units_outstanding` | 発行済投資口総数（自己投資口含む） | `tse-re-t:NumberOfInvestmentUnitsIncludingTreasuryInvestmentUnitsIssuedAtEndOfPeriodREIT` |
| `treasury_investment_units` | 自己投資口数 | `tse-re-t:NumberOfTreasuryInvestmentUnitsIssuedAtEndOfPeriodREIT` |
| `operating_revenue` | 営業収益（決算短信、百万円単位） | `tse-re-t:OperatingRevenuesREIT` |
| `forecast_operating_revenue` | 次期の業績予想: 営業収益 | `tse-re-t:` の `NextYear…ForecastMember` コンテキスト |
| `forecast_operating_income` | 次期の業績予想: 営業利益 | `tse-re-t:` の `NextYear…ForecastMember` コンテキスト |
| `forecast_ordinary_income` | 次期の業績予想: 経常利益 | `tse-re-t:` の `NextYear…ForecastMember` コンテキスト |
| `forecast_net_income` | 次期の業績予想: 当期純利益 | `tse-re-t:` の `NextYear…ForecastMember` コンテキスト |
| `forecast_distribution_per_unit` | 次期の業績予想: 1口当たり分配金（利益超過分配金を除く） | `tse-re-t:` の `NextYear…ForecastMember` コンテキスト |
| `forecast_distribution_in_excess_of_profit_per_unit` | 次期の業績予想: 1口当たり利益超過分配金 | `tse-re-t:` の `NextYear…ForecastMember` コンテキスト |

`sec_code`: 書類一覧APIの`secCode`はREITでは常にNULLのため、
`intermediate__edinet__dei_facts.sec_code`（DEI「証券コード、DEI」由来）で補う
（2026-10-13修正、カバレッジ725件中696件=96%）。

### 決算短信だけの期（`source='tanshin'`、#170項目2、2026-12-09）

レイクのEDINET有報は2021-09-22提出分以降のため、それより前の期（約510期・56 REIT、
最古は2016-07）と、有報の提出前の最新期にはEDINET書類が無い。この期は決算短信
iXBRL（`tse-re-t:`タグ）だけで行を作り、`source='tanshin'`とする（それ以外は
`'edinet'`、従来の627行）。

- 金額（総資産・純資産・営業利益・経常利益・純利益）は決算短信の値（百万円単位に
  丸められる）。`income_before_tax`は決算短信にタグが無くNULL。
- `doc_id`は決算短信のdocid（EDINETのdoc_idとは別の空間）、`submit_date_time`は決算短信の
  開示日、`period_type`・`period_start`はNULL。
- 有報の提出後は同じ期にEDINETの行が加わり、既存のlatest-non-null方式で合流する
  （`source`は`'edinet'`になる）。
- 検証: 1,018行（edinet 627・tanshin 391）。既存627行の値・doc_id・提出日は不変、
  キーの重複なし、分割調整後の1口当たり純資産の隣接期30%超の変動は2012年まで広げても0件。

### 欠損の意味づけと決算短信の項目の追加（#170項目7、2026-12-09）

- **利益超過分配・自己投資口の「無し」**: 決算短信のiXBRLは、値が無い（－）項目を`nil`で載せる。
  項目があって`nil`なら**0**とし、項目自体が無い期・決算短信が無い期だけNULLにする
  （以前は`nil`もNULLで、「無し」と「取れていない」の区別がつかなかった）。本番の再抽出後
  1,110期のうち、利益超過分配は値あり552・`nil`546・項目なし12、自己投資口は値あり825（すべて0）・
  `nil`285・項目なし0。
- **営業収益**（`operating_revenue`）と**次期の業績予想**（営業収益・営業利益・経常利益・純利益・
  1口当たり分配金・同利益超過分配金）を追加。予想は`NextYear…ForecastMember`の値で、通期型の
  決算短信（1,116書類）のみ。中間決算短信（11書類）には次期の予想が無くNULL。予想の1口当たり
  分配金は開示時点の口数基準のため、`split_factor_disclosed`で調整した`*_adjusted`を付ける。
  次々期の予想は未追加。

### 元の提出日（`first_submit_date_time`、#170項目8、2026-12-09）

同じ期に元の書類（有報120・半期160）と訂正（130）がある期は74組あり、71期で訂正が最新の
書類になる（`submit_date_time`が訂正の提出日、例: E24347の2021-07は元が2021-10-26、訂正が
2022-12-27）。このうち抽出している項目（総資産・純資産・営業利益・経常利益・税引前利益・純利益）で
元と訂正の値が違うものは0（3組は元の書類が404で取得できず、訂正から値が埋まる）。1口当たり指標は
決算短信由来で影響を受けない。値は変わらないため訂正を採るままにし、`submit_date_time`は最新の
書類の提出日のまま、**元の開示日を`first_submit_date_time`**（その期で最も古い書類の提出日）として
追加した。開示時点を基準にする分析では`first_submit_date_time`を使う。
EDINETの書類がある期は決算短信ではなくEDINETの書類の提出日（決算短信はそれより前に出ている）。

### 同じ期に決算短信が複数ある場合（訂正・再提出、#170項目5、2026-12-09）

同じ`edinet_code`×`period_end`に決算短信が2書類以上ある期（訂正・再提出、本番で24期）は、
項目ごとに**開示日が最新の書類の値**を採る。以前は`max`で、訂正前の大きい値が残っていた
（E31889の2023-01: EPS 2311→2240、1口当たり純資産 126,236→126,165。EDINETの純資産・純利益は
訂正後の値と一致していた）。開示日（`disclosed_date`）は従来どおり最初の開示日。

### 決算短信による金額の補完（`amounts_source`、#170項目3、2026-12-09）

EDINET APIが書類本体を返さない（全形式404、2026-12-09再確認）有報・半期報告書があり、
行はあっても財務項目が全てNULLになっていた（19書類。最初の期18行・訂正有報1行・半期1行）。
EDINETの値が無い金額（総資産・純資産・営業利益・経常利益・純利益）だけを、同じ期の
決算短信iXBRLの値（百万円単位に丸められる）で埋め、`amounts_source`で出所を示す。

- EDINETの値がある行は変えない（`amounts_source='edinet'`）。
- 補完されたのは17行。残る2行（E14273 の2023-06、E26300 の2021-07）は決算短信も
  無く、NULLのまま（`amounts_source`もNULL）。
- `income_before_tax`は決算短信にタグが無く、補完されない。

### REIT決算短信の期末日の取り出し（#170項目4、2026-12-09）

決算短信iXBRLの期末日（`period_end`）はJPXのタイトルから求める。事業会社と共有の解析
（「YYYY年M月期」「令和N年M月期」のみ）では、REITの次のタイトルで期末日が取れず、決算短信
があるのにマートの1口当たり指標が空になっていた（137書類）。REIT専用の解析
（`load_ir_disclosure_reit.compute_reit_period_end`）で次を直した（事業会社の解析は変えない）:

- 平成表記（「平成29年８月期」）、空白入り（「2024年 2月期」）、「月」抜け（「2025年2期」）、
  「期」抜け（「2022年１月決算短信」）。
- 中間決算短信（「2023年12月期 中間決算短信」、年1回決算＋中間のREIT）は決算期末の6ヶ月前。
  中間決算短信の当期は`CurrentAccumulatedQ2…_ResultMember`のcontextで、これも読む。
- タイトルの年の誤記（「2023年1月期」を2024-03-15に開示、「2012年12月期」を2022-02-18に開示）は、
  期末日が開示日より後・300日より前なら、月だけ使って開示日以前で最も近い月末にする。
  誤記のままだと前年同期と期末日が重なり、2書類の値が混ざっていた（E32253の2023-01・2023-07）。

期末日の取り出し方（2026-12-09更新、#170項目4の残り）: iXBRL内の当期contextの終了日
（通期は`CurrentYear…`、中間決算短信は`CurrentAccumulatedQ2…`の`ResultMember`）を優先し、
取れないときだけ上のタイトル解析に戻る（`load_ir_disclosure_reit.resolve_period_end`）。
初回が10ヶ月の変則期（E40695の中間は2025-09-30、タイトルからは2025-07-31になる）も
正しく取れる。本番1,140書類で、contextから取れなかったものは0件、タイトル解析と一致しない
ものはE40695の1件だけ（上の年の誤記の補正がcontextと一致することの裏づけにもなった）。

効果（本番データで検証）: 1口当たり指標が空の行が53→31。既存の値が変わるのは、混ざっていた
E32253の2行だけ。残る31行のうち、決算短信がJPXに無い（合併済み）REITが20行、E33700（レイクの
ファイルが0バイト）が9行、E14207（JPXのタイトルが「決算期」で取得対象外）・E40695（初回が10ヶ月の
変則期）が各1行。既存データは `flows.reextract_ir_disclosure_reit_period_end` で作り直す。

### 投資口分割の調整（#170、2026-12-09）

1口当たり値・口数は開示時点の口数基準のため、分割をまたぐと時系列が連続しない
（例: 3269は2025-02-01の2分割で1口当たり純資産が約15万円→約7.5万円）。生の列は
そのまま残し、現在の口数基準にそろえた`*_adjusted`列と係数
（`split_factor_period_end`・`split_factor_disclosed`）を追加した。分割・併合は
`intermediate__mufg__corporate_actions`（株式と同じkabu.com由来、効力発生日基準）。

- 1口当たり利益・純資産: 会社が期末後の分割を遡及適用するため、元の書類の提出日
  （期ごとの最初の提出日、訂正有報の日付は使わない）より後に効力が出た分割で調整。
- 1口当たり分配金・口数: 期末時点の実績値のため、期末日より後の分割で調整。
- 検証: 1口当たり純資産の隣接期の30%超の変動は、調整前21件→調整後は元の提出日の
  採用で解消する見込みの4件のみ。分割の無い銘柄・sec_codeがNULLの行は係数1.0。
- 既知の制約: 株式と同じ分割データのため網羅性を検証する手段が無い。

EDINET側（絶対額系）とir-disclosure-dl側（1口当たり系）は`edinet_code`×
`period_end`で結合する。両者とも「当該REITの決算期末の月末日」を指すはずだが、
全量での一致率は未検証（既知の制限）。

## mart__edinet__etf_financial_indicators

`mart__edinet__financial_indicators`・`mart__edinet__reit_financial_indicators`
とは完全に独立したモデル（2026-10-18決定）。grain: `(edinet_code, fund_code,
period_end)`（REITと異なりfund_codeが必須。同一edinet_codeで複数ETFを運用する
運用会社が存在し、edinet_codeだけでは銘柄を一意に識別できないため）。訂正報告書
対応は他の2つのmartと同じ「列単位のlatest-non-null」方式。

1口当たり指標（基準価額・分配金）は対象外とした（2026-10-17決定）。TDnet/JPX
決算短信がPDFのみでiXBRL化されておらず取得コストが高い一方、ETFは市場価格が
基準価額とほぼ一致する設計上の性質（アービトラージ機構）があるため、既存の
市場価格データ（`mart__jpx_edinet__daily_valuation_indicators`等）で代替可能と
判断した。

| 列名 | 説明 | ソース |
|---|---|---|
| `total_assets` | 資産 | `jppfs_cor:Assets` |
| `liabilities` | 負債 | `jppfs_cor:Liabilities` |
| `net_assets` | 純資産 | `jppfs_cor:NetAssets` |
| `operating_income` | 営業利益又は営業損失 | `jppfs_cor:OperatingIncome` |
| `ordinary_income` | 経常利益又は経常損失 | `jppfs_cor:OrdinaryIncome` |
| `net_income` | 当期純利益又は当期純損失 | `jppfs_cor:ProfitLoss`。税引前当期純利益に相当するタグはETFの開示に存在しない（REITと異なる、実機確認） |
| `principal` | 元本、投資信託 | `jppfs_cor:PrincipalFND`（投資信託特有の会計項目、REITには無い） |
| `surplus_deficit` | 剰余金又は欠損金（△）、投資信託 | `jppfs_cor:SurplusDeficitFND` |
| `reserve_for_distribution` | 分配準備積立金、投資信託 | `jppfs_cor:ReserveForDistributionFND` |

`sec_code`・`fund_name`: 書類一覧APIの`secCode`はETFでも常にNULL。REIT（DEIタグで
補完）と異なり、ETFはDEIの証券コードタグも運用会社依存で信頼できない（大和・
ブラックロック等の主要運用会社で0%）ため、JPX公式ETF一覧とのファンド名称DEIタグ
照合による確認済みリスト`edinet_etf_fund_issuers`（332件、`finance-lake`
edinet-dl側で保守）から`sec_code`・`fund_name`とも補完する。`fund_code`の判定自体
もform_codeでは一切行えない（国内投資信託全体で共有されるため）、この確認済み
リストが唯一の判定手段になっている（詳細は
`services/edinet-dl/docs/etf_fund_support_design.md`@finance-lake参照）。

## mart__jpx_edinet__disclosed_fundamentals

grain: `(jpx_code, doc_id)`（実質的にはdoc_id単位、jpx_codeは各doc_idに対して一意に
決まる属性）。`mart__jpx_edinet__daily_valuation_indicators`との責務分離のため新設:
株価(`close`)と連動せず開示が変わるまで一定の指標を、日次grainに冗長に持たせず
この開示grainに一元化する。`mart__edinet__financial_indicators`は純粋なEDINET開示
martとして維持し、JPX価格調整の概念を持ち込まない。

銘柄コードは`mart__edinet__financial_indicators.sec_code`（EDINET、5桁）の末尾1桁を
除去して`jpx_code`（JPX、4桁）とする。

| 列名 | 説明 |
|---|---|
| `doc_id` | 根拠となった書類のID（一意） |
| `jpx_code` | 銘柄コード（JPX、4桁） |
| `edinet_code`/`sec_code`/`filer_name`/`fiscal_year`/`period_type`/`period_end`/`submit_date_time` | `mart__edinet__financial_indicators`と同一 |
| `eps`/`bps`/`sales`/`shares_outstanding`/`dividend_per_share` | 開示された値そのまま（分割・併合調整前）。`mart__edinet__financial_indicators`と同一 |
| `eps_ttm`/`sales_ttm`/`dividend_per_share_ttm` | TTM(直近12か月)補正後の値（下記参照） |
| `period_end_cum_adj` | 決算期末日時点（以前で直近の取引日）の累積調整係数。`intermediate__jpx__daily_prices_adjusted.cum_adjustment_factor`をASOF JOINで取得 |

### TTM(直近12か月)補正（2026-11-01追加）

四半期・半期開示の`eps`/`sales`/`dividend_per_share`は**期首からの累積値**のため、
そのまま使うと通期開示が入るたびに値が不連続に跳ねる（実データ検証: ジャパニアス
(9558)でPERが年2回・約3〜4倍の振れ幅で切り替わることを確認）。株価自体は
なだらかに動いているだけで、企業の実態が年2回激変しているわけではない。

| 計算式 |
|---|
| `period_type = 'annual'`の行: `eps_ttm = eps`（12か月分そのもの、補正不要） |
| それ以外の行: `eps_ttm = eps + 直前通期(annual)のeps − 1年前の同時点のeps` |
| `sales_ttm`/`dividend_per_share_ttm`も同じ式（対象列を置き換えるだけ） |

「1年前の同時点」の判定は`period_type`の文字列一致ではなく、`fiscal_year - 1`＋
`period_end`の**月**一致で行う。2024年4月の四半期報告書廃止で呼称が`q2`→`half`等に
変わった銘柄でも、`period_end`の月自体は変わらないことを実データで確認済み
（9558: 旧`q2`(2024-05-31)→新`half`(2025-05-31)、ともに5月）。文字列一致では
制度改正をまたぐ前年比較が欠落する。

前年同期・前年通期のいずれかが無い場合（上場後2年未満等）はNULL（推測で埋めない）。
`bps`（期末時点のスナップショット、累積値ではない）はTTM化の対象外。

**決算期変更企業での多重マッチ対策（実データで発覚、重要）**: 決算期変更で異例の
期間（例: 四半期に加えq4が追加される15か月決算）が挟まると、「fiscal_year-1・
period_endの月が一致する行」が2件以上ヒットする場合がある（実例: E03377の
fiscal_year=29にq1(2022-02-28)とannual(2023-02-28)が両方2月で存在し、
fiscal_year=30のannualから見た前年同期候補が多重マッチ、doc_idが重複して
ユニーク制約テストが落ちた）。`prior_annual`は`(edinet_code, fiscal_year)`ごとに
period_end最新の1件、`prior_same_period`は対象行ごとにperiod_typeが一致する方を
優先した1件に、window関数で事前に一意化してから結合する。

## mart__jpx_edinet__daily_valuation_indicators

grain: `(jpx_code, file_date)`。株価(`close`)と連動して日次で変化する指標のみを持つ
（開示ベースの値は`mart__jpx_edinet__disclosed_fundamentals`へ分離）。`doc_id`で
結合すれば開示メタデータ・無調整値を取得できる。

### 「参照可能な最新の開示」の判定

決算期末日ではなく**開示日**（`submit_date_time`）を基準にする（決算期末日基準だと
未開示の数値を先読みしてしまう。実データで通期ラグ約87〜90日、四半期約42〜43日）。
`submit_date_time <= file_date`を満たす直近1件をASOF JOINで採用する。

### 分割・併合調整

株価は`intermediate__jpx__daily_prices_adjusted`の累積調整係数で調整済みだが、
EPS/BPS/`shares_outstanding`は開示時点の株式数のまま。開示の決算期末日時点の
累積調整係数(`period_end_cum_adj`)と対象取引日自身の係数(`file_date_cum_adj`)の
比で補正する。

| 計算式 |
|---|
| `adj_ratio = period_end_cum_adj / file_date_cum_adj` |
| `eps_adjusted = eps × adj_ratio` |
| `bps_adjusted = bps × adj_ratio` |
| `shares_adj_ratio = shares_period_end_cum_adj / file_date_cum_adj` |
| `shares_outstanding_adjusted = shares_outstanding ÷ shares_adj_ratio`（株数は逆方向） |
| `dividend_per_share_adjusted = dividend_per_share × shares_adj_ratio` |

発行済株式数と1株配当は`adj_ratio`ではなく`shares_adj_ratio`を使う（2026-11-04修正、
issue #83）。決算期末日時点の「実際の」株数・「実際に支払われた」配当は、分割・併合の
**効力発生日**基準（`shares_period_end_cum_adj`）で換算する必要がある一方、取引日側は
`close`と同じ**権利落ち日**基準（`file_date_cum_adj`）で揃える。EPS/BPSは会社が期末後の
分割を遡及適用して開示するため、従来どおり`adj_ratio`（権利落ち日基準）で正しい。

決算期末日が`権利落ち日 ≦ 期末日 ＜ 効力発生日`の隙間に入る開示（全期間で約780件。
多くの企業が期末翌月1日を効力発生日にするため構造的に頻発）で、EPS/BPSは遡及修正済み
（係数1）なのに配当は分割前の実額のまま開示される。例: 京王電鉄(9008)の2026年3月期は
1株配当110円（決算短信注記「株式分割前の実際の配当金の額」）で、旧式では配当利回りが
14.3%（正しくは約2.9%）、権利落ち日〜効力発生日の2日間は時価総額が約960億円（正しくは
約4,700億円）と出ていた。分割をまたがない開示や、期末が隙間の前後に収まる開示では
値は変わらない。

**既知の限界**: 隙間に期末が入る年次開示279件のうち、前期の配当額との比較で配当を
遡及修正して開示していると疑われるのは7件（4439・9368・9780・9223・9107・7071・
4055、いずれも2021〜2025年）。残り272件は分割前の実額で開示されていた。この7件は
修正後も二重に調整されて配当が過小になるが、開示ごとの判定手段が無いため許容する。

分割・併合をまたいでいなければ`adj_ratio = 1`（無調整）。`sales`は株式数に依存しない
ため調整不要（開示値そのまま）。

### 指標一覧

| 列名 | 説明 | 計算式 |
|---|---|---|
| `close` | 当日終値（raw、無調整） | `coalesce(pm_close, am_close)`（後場引け優先） |
| `close_split_adjusted` | 銘柄の最新の取引日の株式数基準にそろえた終値。最新の日は`close`と同じ | `close × (当日の累積調整係数 ÷ 最新の取引日の累積調整係数)` |
| `ma_5` / `ma_25` / `ma_75` | 移動平均（単純）。`close`ではなく`close_split_adjusted`と比べる | 当日を含む、終値のある直近5・25・75日の`close_split_adjusted`の平均。日数が足りない間と終値の無い日はNULL |
| `adj_ratio` | 分割・併合調整比率 | 上表参照 |
| `eps_adjusted` / `bps_adjusted` | 調整後EPS/BPS（累積値そのまま、TTM補正前）。`bps_adjusted`は`pbr`と同じBPS（`pbr_basis`参照） | `eps or bps × adj_ratio` |
| `shares_adj_ratio` | 株数・配当用の調整比率 | 上表参照 |
| `shares_outstanding_adjusted` | 調整後発行済株式数 | `shares_outstanding ÷ shares_adj_ratio` |
| `eps_ttm_adjusted` | TTM補正後・調整後EPS | `eps_ttm × adj_ratio` |
| `dividend_per_share_ttm_adjusted` | TTM補正後・調整後1株配当（出所は`dividend_basis`） | `直近12か月配当 × (配当の期末側の係数 ÷ 取引日の係数)` |
| `pbr` | 株価純資産倍率 | `close / bps_adjusted`（`bps`はTTM対象外。BPSの出所は`pbr_basis`、下記「PBRのBPSと決算短信からの推定」参照） |
| `pbr_basis` / `pbr_bps_period_end` | PBRのBPSの出所（`edinet` / `tanshin_estimated` / `tanshin_direct`）とその期末日 | `pbr`がNULLの行はNULL |
| `per` | 実勢PER | `close / eps_ttm_adjusted`（2026-11-01変更、TTMベース） |
| `market_cap` | 時価総額 | `close × shares_outstanding_adjusted` |
| `psr` | 株価売上高倍率 | `market_cap / sales_ttm`（2026-11-01変更、TTMベース） |
| `earnings_yield` | 株式益回り | `eps_ttm_adjusted / close`（2026-11-01変更、TTMベース） |
| `dividend_per_share_adjusted` | 調整後1株当たり配当額（累積値そのまま、TTM補正前） | `dividend_per_share × shares_adj_ratio` |
| `dividend_yield` | 配当利回り（実績） | `dividend_per_share_ttm_adjusted / close`（2026-11-01変更、TTMベース。2026-11-12から決算短信由来の配当を含む） |
| `dividend_basis` / `dividend_ttm_period_end` | 配当の出所（`edinet`または`tanshin`）とその期末日。実績の直近12か月配当÷終値が100%を超える行は`dividend_basis='out_of_range'`で、配当の列（`dividend_per_share_ttm_adjusted`・`dividend_yield`・`dividend_ttm_period_end`）はNULL（#166。下記） | `dividend_yield`がNULLの行はNULL |
| `forecast_dividend_per_share_adjusted` / `forecast_dividend_yield` | 予想配当（調整後）と予想配当利回り | `予想年間配当 × (開示日の係数 ÷ 取引日の係数)` / `÷ close` |
| `forecast_dividend_period_end` | 予想配当の対象期間の期末日 | 年度表記の会社はNULLのことがある |
| `forecast_dividend_basis` | 予想配当の出所（`tanshin` / `revision` / `revision_undetermined` / `revision_unknown`。2026-12-20追加、#165） | 下記「予想配当の出所」参照。`revision_undetermined`・`revision_unknown`の間は予想配当の列がNULL |
| `disclosure_period_end` | その日に可視（開示済み）な、期末が最も新しい期の期末日 | `intermediate__disclosure_events`（EDINETと決算短信を合わせ、期ごとに早いほうの開示で可視になる） |
| `fiscal_quarter` | `disclosure_period_end` の会計期（`1Q` / `2Q` / `3Q` / `4Q`、通期は`4Q`） | 期種から機械的に決まる（q1→1Q、q2/half→2Q、q3→3Q、annual→4Q）。期種が取れない決算短信の期（約15件）はNULL |
| `is_first_day_after_disclosure` | その期が最初に反映される営業日だけ `true` | 直前の取引日と `disclosure_period_end` が違う日 |

分母が0またはNULLの場合は該当指標もNULLになる。`per`/`psr`/`dividend_yield`/
`earnings_yield`のTTM補正の詳細は`mart__jpx_edinet__disclosed_fundamentals`の
「TTM(直近12か月)補正」節参照。

### 調整済み生値の逆算

無調整値そのものはこのモデルには無いが、`close`と各比率から代数的に逆算できる
（`close`≠0・各比率が非NULLの場合）。

| 逆算式 |
|---|
| `eps_ttm_adjusted = close / per` |
| `bps_adjusted = close / pbr` |
| `shares_outstanding_adjusted = market_cap / close` |
| `dividend_per_share_ttm_adjusted = dividend_yield × close` |

無調整の`adj_ratio`自体は`mart__jpx_edinet__disclosed_fundamentals`のraw `eps`と
`eps_adjusted / eps`で求められる。TTM補正前の累積値そのもの（`eps_adjusted`等）は
このモデルの列として直接公開されている（2026-11-01以降、`per`等からは逆算できない
点に注意。`per`は`eps_ttm_adjusted`基準）。

### 配当の時系列と決算短信からの算出（2026-11-12追加、#108）

EDINETの半期報告書には1株当たり配当額が載らないため、通期開示の約5か月後から次の通期開示まで
`dividend_per_share_ttm`がNULLになり、`dividend_yield`が全銘柄で空になっていた（直近日で
値が入るのは約42%）。決算短信の「配当の状況」には前期実績・当期実績（経過分のみ）・予想の各行が
（Q1末・Q2末・Q3末・期末・合計）の5スロットで載るため、どの決算短信からも直近12か月の配当を
組み立てられる（`intermediate__ir_disclosure__dividend_ttm`）。

| 決算短信 | 直近12か月の配当 |
|---|---|
| 第1四半期 | 前期Q2 + 前期Q3 + 前期期末 + 当期Q1 |
| 中間（第2四半期） | 前期Q3 + 前期期末 + 当期Q1 + 当期Q2 |
| 第3四半期 | 前期期末 + 当期Q1 + Q2 + Q3 |
| 通期 | 当期の合計 |

- 「－」は0（無配）。必要なスロットが1つでも欠ける、またはスロットの合計が「合計」列と一致しない
  行（空欄が詰められてスロットがずれた行、約2%）は値を出さない（`estimate_status`相当の
  `dividend_ttm_status`に理由を残す）。
- 各日で、その日までに開示された**期末が最も新しい**配当を使う。期末が同じ場合は
  EDINETのTTM配当 > 決算短信 > TTM配当がNULLのEDINET行。決算短信は開示日の翌日から参照できる。
  最新の期末の配当が取れない場合は、古い配当を繰り越さず`dividend_yield`をNULLにする
  （PBRと同じ方針）。
- **予想配当利回り**（`forecast_dividend_yield`）は、直近の開示（決算短信、または業績予想修正）の
  予想年間配当を、次の開示まで持ち越す。決算短信は予想行の合計を使う（四半期・中間は経過済み
  スロットと合算して合計列と一致を確認）。通期決算短信は次期、四半期・中間は今期の予想。合計だけ予想して内訳が「－」の会社
  （任天堂等）は合計をそのまま使う。予想が未定・抽出できない決算短信は採用せず、直前の予想を
  持ち越す。
- **株式数の基準**: 実績は決算短信の期末日時点の効力発生日基準の係数、予想は開示日時点の係数
  （予想は開示時点の株式数で載るため）。

**予想配当の出所**（`forecast_dividend_basis`、2026-12-20追加、#165）:

| 値 | 予想年間配当 | 例 |
|---|---|---|
| `tanshin` | 決算短信の予想行の合計 | 通常 |
| `tanshin`（合計が「－」） | 期中の分割をまたぐ中間・期末を、分割一覧の比率で開示日時点の基準に換算して合算（`ok_split_adjusted`） | 1:5の分割、中間110円・期末22円 → 110÷5＋22＝44円 |
| `revision` | 業績予想修正のお知らせ（PDF）の修正後の合計 | 検算（合計＝中間＋期末等）が合い、対象期が分かるものだけ |
| `revision_undetermined` / `revision_unknown` | NULL（修正後が未定 / 修正はあるが読めない） | 修正前の予想はもう有効でないため、持ち越さない |

| 競合 | 採るもの |
|---|---|
| 同じ日に決算短信と修正 | 決算短信 |
| 同じ日に修正が複数 | 時刻が最も遅いもの |
| 既に出ている予想より古い期の修正 | 使わない（`is_superseded_period`） |
| 業績だけの修正・子会社の予想・訂正・REIT | 使わない（直前の予想を持ち越す） |

決算短信の合計が「－」で、期末が未定・分割一覧に該当なしの場合は`total_undetermined`とし、値を出さない
（それまで0円になっていた）。

既知の限界:

- 合計が「－」で中間・期末に額が無い行は、無配と「未定」を区別できない（予想配当0と出る可能性がある）。
- 効力発生前の分割を織り込んだ額で予想を書く会社は、効力発生後に二重に換算される（2026-12時点で内外テック等）。
- 終わった期の予想が、次の予想が出るまで残る銘柄がある（`forecast_dividend_period_end`で見分ける）。
- 記念配当・特別配当は直近12か月にそのまま入り、利回りが一時的に跳ねる（EDINETベースのTTMと同じ）。
- 分割をまたぐ年は、スロット間で株式数の基準が異なる可能性がある（注記で「分割前の実際の
  配当金の額を記載」とする会社と、遡及修正する会社が混在し、機械的な判定はできない）。
- 種類株（優先株）の配当が配当表に載る会社（8303等）は、利回りが異常値になることがある
  （dbtの警告テストで検知）。
- 配当の時系列は期末が最も新しい行を採るため、有価証券報告書を大幅に遅れて提出した会社
  （期末の新しい四半期報告書が先に出ている場合）は、遅れて出た古い期の配当が使われず
  `dividend_yield`がNULLになる（従来は直近に提出された開示をそのまま使っていた）。
- テキストが空・文字化けの決算短信（約1.2%、#109）は配当が取れない。

### 開示の目印と会計期（2026-11-16追加、#129）

バリュエーション履歴を四半期ごとに取得するための列（`disclosure_period_end`・`fiscal_quarter`・
`is_first_day_after_disclosure`）。`is_first_day_after_disclosure` が `true` の行だけを取ると、
決算ごとの「開示後の最初の営業日」の行が、会計期（1Q〜4Q）付きで得られる。

- **開示の定義**: 同じ期の決算短信とEDINETの報告書のうち、**早いほうが可視になる日**を、その期が
  最初に反映される起点とする（決算短信は開示日の翌日、EDINETは提出日の翌日。既存の可視ルールと同じ）。
  後から届くEDINETの確定値は、別のイベントにしない（値は各指標の時系列が置き換える）。
- **可視な最新の期**: その日までに可視になった期のうち、期末が最も新しい期（`intermediate__
  disclosure_events` の時系列）。
- **会計期**: `1Q` / `2Q` / `3Q` / `4Q`（通期は`4Q`）。期種が取れない決算短信（タイトルが「第4四半期」
  等の変則、約15件）は、同じ期にEDINETのラベルがあればそれを使い、無ければNULL。
- **既知の限界**:
  - 決算短信の開示日に更新されるのは `pbr`（BPS）と配当で、**`per` のEPSは当面EDINETのみ**。そのため
    最初の営業日の行は、`per` だけ前の期のままになる（#130 で、決算短信を先にする方針で解消する）。
  - 決算短信は2024-03以降のデータしかない。それ以前は、EDINETの提出日（四半期報告書・通期）が起点で、
    BPSが取れないため `pbr` はNULLになる期がある（ジャパニアス(9558)の2023年の1Q〜3Qなど）。
  - 純資産が前期比0.8倍未満・1.25倍超動いた期は、`pbr` を推定せずNULLにする（下記「PBRのBPSと決算短信からの推定」）。

### PBRのBPSと決算短信からの推定（2026-11-05追加）

BPS（1株当たり純資産）は有価証券報告書（年次）にしか載らない（EDINETの四半期報告書は
2024年に廃止、半期報告書にもほぼ無い）。このため、直近の開示が四半期・半期の間は日次の
`pbr`がNULLになっていた（直近日で全銘柄の約4割）。決算短信には当期末と前期末の純資産が
載るので、前期末（年次）のBPSに純資産の比を掛けて最新期末のBPSを推定し、`pbr`に使う
（`intermediate__ir_disclosure__bps_estimates`）。

| 計算式 |
|---|
| `bps_estimated = 前期末の年次BPS × 調整比(分割) × (当期末の純資産 ÷ 前期末の純資産)` |

- 純資産の比は同じ決算短信の中の2値なので、純資産の定義（自己資本か純資産合計か）が
  分子・分母で揃って相殺される。株数は不要（前期末と同じと仮定）。
- 各日で、その日までに開示された**期末が最も新しい**BPS（EDINETの年次BPS、または決算短信の
  推定）を使う。決算短信は開示日の翌日から参照できる。`pbr_basis`は`edinet`または
  `tanshin_estimated`。
- **直接値**（`pbr_basis='tanshin_direct'`、通期は#134、四半期・半期は#152）: 決算短信の財政状態の表に
  「1株当たり純資産」が載る文書は、推定せず、その値を使う（`estimate_status='direct'`）。株数の変化も
  反映済みで、下の安全装置（0.8〜1.25倍）は掛からない（成長企業の通期が利益だけで+10%を超えて
  PBRが空になっていた）。EDINETの同期の年次BPSとの照合（8,656件）で、中央値の誤差0.000%・
  1%以内98.7%・5%以内99.4%（通期）。四半期・半期は、J-Quantsの四半期BPSとの照合（4,089件）で5%以内99.95%
  （同じ文書の従来の推定は5%以内96.4%）。表にBPSが載らない文書（通期約1割、四半期・半期の約8割）は、
  下の推定を使う。
  会計基準（日本基準・IFRS・US GAAP）と期種を問わず使う（#139、#152）: IFRS・US GAAPの表は5列（4列目が比率、
  BPSは5列目）のため、抽出器は表の単位行（`百万円 … ％ 円 銭`）で比率とBPSの列を決める。
  直接値が推定（年次BPS×調整比×純資産比）と大きくずれても直接値を使う（#139 パート3）: ずれの原因は
  増資・自己株式取得などの株数の変化で、推定（株数が同じと仮定）のほうが外れる。J-Quantsとの照合で、
  推定と2倍を超えてずれた61行のうち短信のBPSが一致したのは60行、推定が一致したのは0行だった。
  期末〜開示日の間に分割があった文書は全体で9件だけ。誤抽出の再発に備え、直接値が推定と5倍超
  ずれる行を警告のdbtテスト（`assert_intermediate__ir_disclosure__bps_estimates_direct_plausible`）で数える。
- **安全装置**: 自己株式の取得・増資などの株数の変化は反映できないため、純資産が前期比
  0.8倍未満・1.25倍超に動いた決算短信は推定しない（`estimate_status='ratio_out_of_range'`）。
  かつては±10%だったが、J-Quantsの四半期の純資産÷発行株数との照合（2026-11-29、四半期・半期）で
  0.8〜0.9倍（536行）と1.1〜1.25倍（1,381行）は5%以内62〜66%・10%以内79〜84%と、±10%内
  （13,864行、65%・83%）と同等だったため広げた（#106）。1.25〜1.5倍は46%・66%、1.5倍超は
  23%以下・38%以下に落ちる。その場合、
  最新の期末のBPSが無いので、古い年次のBPSを繰り越さず`pbr`はNULLにする（古い純資産で
  値が歪むため）。純資産が取れない・前期の年次が無い等、データ不足で推定できない決算短信は
  無視し、従来どおり（その時点の最新のEDINET開示）で判定する。
- 期末が同じ行が複数ある場合の優先順位: EDINETのBPS > 決算短信の推定 > BPSのないEDINET行
  > 推定できなかった決算短信。同順位なら開示日が新しいもの（過去の年次をまとめて再提出した
  銘柄で、古い期末のBPSが使われていた問題も同時に解消）。

**精度**（2026-11-05、Mac Miniの実データ）: J-Quantsの四半期BPS（照合にのみ使用、推定には不使用）
229件との比較で、安全装置内の209件は絶対誤差の中央値0.20%・5%以内95%・10%以内99%・最大12%
（第1四半期0.03%・中間0.18%・第3四半期0.81%）。JT(2914)の2026年9月期第3四半期は推定2,321.4円
・J-Quants 2,321.1円・株探の逆算約2,323円で一致。通期の決算短信55件での検証は中央値0.6%。
効果: 2026-11-02の`pbr`充足率が57.5% → 65.8%（398銘柄が埋まり、純資産が大きく動いた54銘柄が
空になる）。`per`・`market_cap`等は変わらない。

### `per`・`earnings_yield`は「実績EPS」ベース

`eps`（延いては`per`・`earnings_yield`）はEDINET開示に基づく**確定済み実績値**で、
証券会社サイトでデフォルト表示される「予想PER」（会社予想EPS基準）とは異なる。

実機検証（3087 ドトール・日レスHD、株価3,210円時点）:

| サイト | 表示PER | 使用EPS（逆算） | 実際の値 | 基準 |
|---|---:|---:|---:|---|
| かぶたん | 17.9倍 | 179.3円 | 179.6円（会社予想） | 予想EPS |
| Yahoo!ファイナンス | 17.85倍 | 179.8円 | 179.6円（会社予想、UI明記） | 予想EPS |
| みんかぶ | 18.8倍 | 170.7円 | 170.7円（直近確定期実績） | **実績EPS** |

みんかぶの実績PER表示と一致（3210÷170.7≒18.81）。会社予想EPSはEDINET開示に
通常含まれないため、現状のデータソースからは予想PERを算出できない（未対応）。

## 検証テスト

| テスト | 検証内容 |
|---|---|
| `unique`/`not_null` on `mart__jpx_edinet__disclosed_fundamentals.doc_id` | 開示grainの一意性 |
| `assert_mart__jpx_edinet__daily_valuation_indicators_deduplicated` | `(jpx_code, file_date)`の一意性 |
| `assert_mart__jpx_edinet__daily_valuation_indicators_per_matches_disclosed`（warn、相対誤差2%） | 企業自己申告PER（決算期末日終値基準、TTM補正とは無関係）との整合性。結合キー・調整係数ロジックの健全性チェック |
| `assert_mart__jpx_edinet__disclosed_fundamentals_ttm_sane`（2026-11-01追加） | `period_type='annual'`の行で`eps_ttm`等が生の`eps`等と完全一致することを確認（CASE文の実装ミス検出） |
| `assert_mart__edinet__financial_indicators_*`（詳細は`docs/mart_validation.md`） | eps/bpsの逆算検証、salesのYTD単調性、`total_assets >= net_assets`等 |
| `not_null` on `mart__edinet__reit_financial_indicators`/`mart__edinet__etf_financial_indicators`の`doc_id`/`edinet_code`/`period_end`（ETFは`fund_code`も） | grainキー列の健全性 |

## 今後の拡張候補（未実装）

- ~~通期のみを「最新開示」の基準にするか、四半期・半期も含めるかは、現状は問わず
  直近の開示を採用する設計（四半期EPSは期首からの累計値のため、Q1時点のPERが
  通期基準より高く出る等の性質を前提とする）。~~ → ✅ 2026-11-01対応済み（上記
  「TTM(直近12か月)補正」参照）。開示の採用基準（通期/四半期/半期いずれも直近を
  採用）自体は変更せず、分母側をTTM補正することで不連続を解消した。
- 現状のTTM補正は`mart__jpx_edinet__disclosed_fundamentals`（EDINET開示のみ）が
  対象。`mart__jpx_edinet__quarterly_fundamentals`（ir-disclosure-dl決算短信を
  含む）側にも同様の補正を広げれば、2024年4月の四半期報告書廃止後もQ1/Q3相当の
  タッチポイントが増え、開示から開示までの間隔がさらに滑らかになる可能性がある
  （未検討、別途判断）。

### 配当利回りの外れ値（`dividend_basis='out_of_range'`、#166、2026-12-10）

実績の直近12か月配当÷終値が100%を超える行は、配当の基準が株価とずれている。原因は次の3つで、
本番のマートでは4銘柄・240行だった。

| 原因 | 銘柄 | 内容 |
|---|---|---|
| 決算短信の前期の合計が、分割前の実額 | 8303（1株を14,000,000株に分割、前期末配当40,000,000円）、300A（300分割、6,000円）、410A（666分割、22,392.77円） | 注記が「分割前の実際の配当金の額を記載」。8303の2025年の分割は分割一覧に無く、300A・410Aは上場前の分割で一覧に出ない。調整係数が掛からない。 |
| EDINETの1株当たり配当額が種類株の配当 | 3223（FY2024-02、32,000円。普通株の配当は決算短信で0） | 剰余金の配当 -32,000,000円で、1,000株の種類株の配当と見られる。 |

機械的に原因を判定できない（注記の文言が会社ごとに違い、分割一覧との突き合わせも一意でない）ため、
利回りが100%を超える行は`dividend_basis='out_of_range'`とし、配当の列をNULLにする
（警告テスト`..._dividend_yield_sane`が銘柄を一覧する）。外れ値の閾値（100%）は維持。
次の通期の開示で配当の基準がそろえば、その期の行は`tanshin`・`edinet`に戻る。

## mart__jpx_edinet__reit_daily_valuation_indicators（REITの日次バリュエーション、2026-12-13新設、#107）

REIT（投資法人）の銘柄×取引日ごとのバリュエーション指標。`mart__edinet__reit_financial_indicators`
（決算期ごとの指標）と日次の株価を結ぶ。株の日次マートとは別モデル。

| 列 | 内容 | 分母・分子 |
|---|---|---|
| `pbr` | 終値 ÷ 1口当たり純資産 | 簿価の純資産。J-REITのNAV倍率（鑑定評価額ベース）ではない |
| `distribution_yield_ttm` | 直近12か月の分配金（利益超過分配を含む） ÷ 終値 | 市場で使われる分配金利回りの定義 |
| `distribution_yield_ttm_excl_excess` | 同上（利益超過分配を除く） | |
| `forecast_distribution_yield` | 次期の予想分配金を12か月に直した値 ÷ 終値 | 最新の期の月数が6か月か12か月のときだけ。直近12か月の分配金の1/3〜3倍の外はNULL（分割の効力発生前の開示で予想が分割後の基準で載る場合の除外。4銘柄・約480日） |
| `earnings_yield_ttm` | 直近12か月の1口当たり利益 ÷ 終値 | 売却益を含む |
| `market_cap` | 終値 × 投資口数（自己投資口を除く） | 期末後の増資・自己投資口の取得は反映されない |

- **開示済みの判定**: 最初の提出日（`first_submit_date_time`）の翌日から。各取引日で期末が最も新しい期を使い、
  最新の期に値が無ければ古い期は持ち越さずNULL。
- **直近12か月**: 期末が（最新の期末の12か月前, 最新の期末]の期を足す。期の月数は同じ銘柄の前の期の期末からの
  月数で、合計が12か月ちょうど・全ての期に値があるときだけ値を出す（欠けた期を飛ばして合算しない。最初の期は
  月数が不明でNULL）。
- **中間期の行**: 1年決算の投資法人（8985）は、半期報告書（`period_type='half'`）や分配金の無い中間の決算短信の行を
  持つ。通期に含まれる期なので、直近12か月と予想の計算（期の月数を含む）から外し、直前の決算期の値を引き継ぐ。
  `pbr`と口数は中間期の行の値を使い、`financial_period_end`はその中間期の期末になる（2026-12-16修正。修正前は
  予想分配金利回りが2倍、利益利回りが中間と通期の二重計上だった）。
- **分割調整**: 1口当たりの値・口数はREITマートの`*_adjusted`（現在の口数基準）、株価は取引日の累積調整係数
  （`close × cum_adjustment_factor`）。比は分割をまたいでも連続する。
- **発行体のタグの誤り**: 利益超過分配が分配金の10倍を超える期（3296の2021-12期、1口131,869円）は、利益超過分配を
  含む分配金利回りをNULLにする（除く列は出る）。
- **実データ（2026-12-13）**: 62銘柄・100,400行（2020-01-06〜2026-12-11）。分割（8976の2026-11-27権利落ち、
  12-01効力発生）の前後で`pbr`・`market_cap`が連続。値が入る行数: pbr・時価総額 95,901、分配金利回り（含む）88,434、予想 92,831、利益利回り 90,373。
- **検証テスト**: `..._unique`（銘柄×日付が一意）、`..._price_days`（行数が株価のあるREITの日数と一致）、
  `..._sane`（警告、pbrが0.2〜5の外・利回りが30%超の銘柄を一覧）、`..._interim`（中間期の行を持つ投資法人の
  直近12か月の値が、いずれかの決算期の値と一致）。


## 同じ日時の開示が複数あるとき

訂正の一括提出などで、1銘柄に同じ日時の書類が複数期分あることがある（決算短信も同じ日に複数期が出る）。
日次マートは**期末が最も新しいもの**を使い、期末も同じなら`doc_id`などの決まった順で1つに絞る。
行の並び順に任せると、ビルドのたびに値が変わる。
