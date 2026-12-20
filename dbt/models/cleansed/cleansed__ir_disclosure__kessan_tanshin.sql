-- ir-disclosure-dlが取得する決算短信PDFのサマリー情報の型付け版。
-- landing.ir_disclosure_kessan_facts(Parquet、日付ごとにload_ir_disclosure_kessan_
-- recent/backlogタスクが更新)を型付けするだけのexternal materialization
-- (jpx_stq_prices等と同じ理由で常に全量rebuildする)。
--
-- 数値の正規化(△による負数表記・カンマ・「－」による未開示表記)はlanding層
-- (ir_disclosure_kessan_facts.py)側で既に完了しているため、ここは単純な
-- try_castのみで良い(jpx_stqのカンマ除去とは異なる役割分担、理由は
-- ir_disclosure_kessan_facts.pyのモジュールdocstring参照)。
--
-- extraction_status != 'ok' の行(訂正・補足説明資料・期中レビュー完了notice・
-- 開示予定日に関するお知らせ)は財務数値列が全てNULLのまま残る。本体以外を
-- 除外せず残しているのは、後段で「このdocidは訂正として処理済み」等の存在
-- 確認に使えるようにするため(レイク層・landing層と同じ「解釈しすぎない」方針)。
--
-- edinet_code/sec_code・period_end(2026-10-03追加): EDINET由来のmart
-- （mart__jpx_edinet__disclosed_fundamentals等）と企業・期間単位で結合できる
-- ようにするための列。period_endはタイトルの決算期末月とperiod_typeから逆算した
-- 実日付(ir_disclosure_kessan_facts.compute_period_end参照、実データ3件で検証済み)。
-- 「2026年5月8日期」のような月末以外が期末日の変則決算はparse_fiscal_year_endが
-- Noneを返しperiod_endもNULLになる(既知の制限)。
--
-- docidの重複(2026-12-17追加): レイク側が同じPDFを別の日付の配下にもう一度保存する
-- ことがある(ir-disclosure-dlが取得済みのPDFを別のTDnetイベントへ割り当てる、
-- 実例: 140120261215597072が12/15と12/16の両方)。docidごとに最初の日付の
-- 1行だけを残す。

{{ config(
    materialized='external',
    location=env_var('CLEANSED_ROOT', '/data/cleansed') ~ '/ir_disclosure_kessan_tanshin.parquet',
    format='parquet'
) }}

select
    cast(file_date as date)                                   as file_date,
    docid,
    edinet_code,
    sec_code,
    extraction_status,
    period_type,
    consolidation,
    accounting_standard,
    fiscal_period_label,
    try_cast(period_end as date)                              as period_end,

    try_cast(sales as decimal(20, 4))                         as sales,
    try_cast(sales_prior as decimal(20, 4))                   as sales_prior,
    try_cast(sales_yoy_pct as decimal(10, 4))                 as sales_yoy_pct,
    try_cast(operating_income as decimal(20, 4))               as operating_income,
    try_cast(operating_income_prior as decimal(20, 4))         as operating_income_prior,
    try_cast(operating_income_yoy_pct as decimal(10, 4))       as operating_income_yoy_pct,
    try_cast(ordinary_income as decimal(20, 4))                 as ordinary_income,
    try_cast(ordinary_income_prior as decimal(20, 4))           as ordinary_income_prior,
    try_cast(ordinary_income_yoy_pct as decimal(10, 4))         as ordinary_income_yoy_pct,
    try_cast(income_before_tax as decimal(20, 4))                as income_before_tax,
    try_cast(income_before_tax_prior as decimal(20, 4))          as income_before_tax_prior,
    try_cast(income_before_tax_yoy_pct as decimal(10, 4))        as income_before_tax_yoy_pct,
    try_cast(net_income as decimal(20, 4))                      as net_income,
    try_cast(net_income_prior as decimal(20, 4))                as net_income_prior,
    try_cast(net_income_yoy_pct as decimal(10, 4))              as net_income_yoy_pct,

    try_cast(eps_actual as decimal(18, 4))                     as eps_actual,
    try_cast(eps_actual_prior as decimal(18, 4))               as eps_actual_prior,
    try_cast(eps_diluted_actual as decimal(18, 4))             as eps_diluted_actual,
    try_cast(eps_diluted_actual_prior as decimal(18, 4))       as eps_diluted_actual_prior,

    try_cast(total_assets as decimal(20, 4))                   as total_assets,
    try_cast(total_assets_prior as decimal(20, 4))             as total_assets_prior,
    try_cast(net_assets as decimal(20, 4))                     as net_assets,
    try_cast(net_assets_prior as decimal(20, 4))               as net_assets_prior,
    try_cast(equity_ratio as decimal(10, 4))                   as equity_ratio,
    try_cast(equity_ratio_prior as decimal(10, 4))             as equity_ratio_prior,
    try_cast(bps_actual as decimal(18, 4))                     as bps_actual,
    try_cast(bps_actual_prior as decimal(18, 4))               as bps_actual_prior,

    try_cast(cf_operating as decimal(20, 4))                   as cf_operating,
    try_cast(cf_investing as decimal(20, 4))                   as cf_investing,
    try_cast(cf_financing as decimal(20, 4))                   as cf_financing,
    try_cast(cf_cash_end as decimal(20, 4))                    as cf_cash_end,

    try_cast(forecast_sales as decimal(20, 4))                  as forecast_sales,
    try_cast(forecast_sales_yoy_pct as decimal(10, 4))          as forecast_sales_yoy_pct,
    try_cast(forecast_operating_income as decimal(20, 4))        as forecast_operating_income,
    try_cast(forecast_operating_income_yoy_pct as decimal(10, 4)) as forecast_operating_income_yoy_pct,
    try_cast(forecast_ordinary_income as decimal(20, 4))          as forecast_ordinary_income,
    try_cast(forecast_ordinary_income_yoy_pct as decimal(10, 4))  as forecast_ordinary_income_yoy_pct,
    try_cast(forecast_income_before_tax as decimal(20, 4))         as forecast_income_before_tax,
    try_cast(forecast_income_before_tax_yoy_pct as decimal(10, 4)) as forecast_income_before_tax_yoy_pct,
    try_cast(forecast_net_income as decimal(20, 4))              as forecast_net_income,
    try_cast(forecast_net_income_yoy_pct as decimal(10, 4))      as forecast_net_income_yoy_pct,
    try_cast(forecast_eps as decimal(18, 4))                    as forecast_eps,
    -- forecast_epsの対象期間(当該開示自身のperiod_endとは異なる。四半期は今期
    -- 通期・本決算は次期通期を指す。ir_disclosure_kessan_facts.run参照、2026-10-03追加)。
    try_cast(forecast_period_end as date)                       as forecast_period_end,

    -- 配当表(「配当の状況」)の前期実績・当期実績(経過分のみ)・予想の各行×5スロット
    -- (Q1末・Q2末・Q3末・期末・合計、2026-11-12追加、#108)。landing側で「－」は0、
    -- 空欄・解釈できない行はNULLに正規化済み。スロットの合計と「合計」の整合性判定や
    -- 直近12か月の配当の算出はintermediate層で行う。
    -- 四半期の値があるのに合計が0の行は、合計欄が「－」（期中の株式分割で単純合算できない、
    -- または未定）なので、合計をNULLにする（2026-12-20）。抽出器（_drop_dash_totals）も同じ扱いだが、
    -- それより前に書いたlandingのパーティションには0が残っているため、ここでも直す。
    try_cast(dividend_prior_q1 as decimal(18, 4))                  as dividend_prior_q1,
    try_cast(dividend_prior_q2 as decimal(18, 4))                  as dividend_prior_q2,
    try_cast(dividend_prior_q3 as decimal(18, 4))                  as dividend_prior_q3,
    try_cast(dividend_prior_q4 as decimal(18, 4))                  as dividend_prior_q4,
    case when try_cast(dividend_prior_total as decimal(18, 4)) = 0
            and coalesce(try_cast(dividend_prior_q1 as decimal(18, 4)), 0) + coalesce(try_cast(dividend_prior_q2 as decimal(18, 4)), 0) + coalesce(try_cast(dividend_prior_q3 as decimal(18, 4)), 0) + coalesce(try_cast(dividend_prior_q4 as decimal(18, 4)), 0) > 0
        then null
        else try_cast(dividend_prior_total as decimal(18, 4))
    end                                                            as dividend_prior_total,
    try_cast(dividend_cur_q1 as decimal(18, 4))                    as dividend_cur_q1,
    try_cast(dividend_cur_q2 as decimal(18, 4))                    as dividend_cur_q2,
    try_cast(dividend_cur_q3 as decimal(18, 4))                    as dividend_cur_q3,
    try_cast(dividend_cur_q4 as decimal(18, 4))                    as dividend_cur_q4,
    case when try_cast(dividend_cur_total as decimal(18, 4)) = 0
            and coalesce(try_cast(dividend_cur_q1 as decimal(18, 4)), 0) + coalesce(try_cast(dividend_cur_q2 as decimal(18, 4)), 0) + coalesce(try_cast(dividend_cur_q3 as decimal(18, 4)), 0) + coalesce(try_cast(dividend_cur_q4 as decimal(18, 4)), 0) > 0
        then null
        else try_cast(dividend_cur_total as decimal(18, 4))
    end                                                            as dividend_cur_total,
    try_cast(dividend_fcst_q1 as decimal(18, 4))                   as dividend_fcst_q1,
    try_cast(dividend_fcst_q2 as decimal(18, 4))                   as dividend_fcst_q2,
    try_cast(dividend_fcst_q3 as decimal(18, 4))                   as dividend_fcst_q3,
    try_cast(dividend_fcst_q4 as decimal(18, 4))                   as dividend_fcst_q4,
    case when try_cast(dividend_fcst_total as decimal(18, 4)) = 0
            and coalesce(try_cast(dividend_fcst_q1 as decimal(18, 4)), 0) + coalesce(try_cast(dividend_fcst_q2 as decimal(18, 4)), 0) + coalesce(try_cast(dividend_fcst_q3 as decimal(18, 4)), 0) + coalesce(try_cast(dividend_fcst_q4 as decimal(18, 4)), 0)
                + case when dividend_fcst_q1 is null then coalesce(try_cast(dividend_cur_q1 as decimal(18, 4)), 0) + coalesce(try_cast(dividend_cur_q2 as decimal(18, 4)), 0) + coalesce(try_cast(dividend_cur_q3 as decimal(18, 4)), 0) else 0 end > 0
        then null
        else try_cast(dividend_fcst_total as decimal(18, 4))
    end                                                            as dividend_fcst_total,

    try_cast(_loaded_at as timestamptz)                         as _loaded_at
from {{ source('landing', 'ir_disclosure_kessan_facts') }}
qualify row_number() over (partition by docid order by file_date, _loaded_at) = 1
