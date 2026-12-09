-- 銘柄(edinet_code)×期(period_end)ごとのREIT(投資法人)主要財務指標（毎回フル
-- rebuild、Parquet）。intermediate__edinet__reit_financial_facts（doc_id単位）を
-- 期（edinet_code×period_end）単位に集約する薄い層。
--
-- mart__edinet__financial_indicators（事業会社向け）とは別モデルにした理由（案B、
-- 2026-10-12決定）: REITは会計基準の混在（J-GAAP/IFRS/US GAAP）・fiscal_year/
-- regime（四半期報告書制度変更）の概念を持たず、事業会社向けmartの大半のロジック
-- （accounting_standard別coalesce等）がそもそも適用対象外になる。両者を1モデルに
-- 混在させるとNULL列ばかりの行が増え、事業会社向けの既存ロジックに手を入れる
-- リスクも生まれるため、既存モデルは一切変更せず完全に独立したモデルとする。
--
-- 訂正報告書対応: mart__edinet__financial_indicatorsと同じ「列単位のlatest-non-null」
-- 方式（doc_id/submit_date_time等のメタデータ列は最新書類を代表値とするが、個々の
-- 指標列はその書類に値が無ければ古い書類から遡る）。REITも訂正有報(130)・訂正半期
-- 報告書(170)が存在するため同じ問題が起きうる（実機確認、130が621件中68件程度）。
--
-- grainはedinet_code×period_end（事業会社のfiscal_year×period_typeに相当。REITは
-- 四半期の概念が無く、period_end自体が一意な「期」を表すため、period_typeを
-- grainに含める必要はない）。
--
-- 投資口分割の調整(2026-12-09、#170): 1口当たり値・口数は決算短信の開示時点の
-- 口数基準のため、分割をまたぐと時系列が連続しない（3269の2分割: 1口当たり純資産
-- 約15万円→約7.5万円）。生の列は残し、現在の口数基準にそろえた`*_adjusted`列と
-- 係数を追加する（係数は分割・併合の調整係数adj_factorの積、
-- intermediate__mufg__corporate_actionsの効力発生日(effective_date)基準）。
--   - 1口当たり利益・純資産: 会社が期末後の分割を遡及適用するため、開示時点の基準
--     とみなし、元の書類(訂正前)の提出日より後に効力が出た分割で調整する
--     (split_factor_disclosed)。訂正有報の提出日では、訂正前の値が誤って調整される
--     ため、期ごとの最初の提出日を使う。
--   - 1口当たり分配金・口数: 期末時点の実績値のため、期末日より後に効力が出た
--     分割で調整する(split_factor_period_end)。
--   実データ(627行)で、1口当たり純資産の隣接期の30%超の変動が21件→訂正有報起因の
--   4件(元の提出日の採用で解消)になることを確認済み。sec_codeがNULLの行・分割の
--   無い銘柄は係数1.0。ETFと異なりREITの分割一覧(mufg_stock_splits)は株式と同じ
--   データソースのため、網羅性の制約も同じ（kabu.com由来、検証手段なし）。
--
-- 決算短信だけの期（2026-12-09、#170項目2）: レイクのEDINET有報は2021-09-22提出分以降
-- のため、それより前の期（約510期・56 REIT、最古は2016-07）と、有報の提出前の最新期は
-- EDINET書類が無い。この期は決算短信iXBRL（intermediate__edinet__reit_financial_
-- factsのdoc_type_code IS NULLの行）だけで行を作り、source='tanshin'とする。
--   - doc_id: 決算短信のdocid（EDINETのdoc_idとは別の空間）。
--   - submit_date_time: 決算短信の開示日（0時）。period_type・period_startはNULL。
--   - 金額は決算短信の百万円単位に丸められ、income_before_taxは決算短信に無くNULL。
--   - 有報の提出後は、同じ期にEDINETの行が加わり、source='edinet'・最新の書類を代表値
--     とする既存のlatest-non-null方式でそのまま合流する。
--
-- sec_code(2026-10-13修正): REITは書類一覧APIのsecCodeが常にnullのため、
-- cleansed__edinet__report_periods経由のsec_code（periods.sec_code）が全件NULLに
-- なっていた不具合を修正（事業会社のsec_codeはこの経路で問題なく取得できている
-- ため、このバグはREIT限定）。intermediate__edinet__dei_facts.sec_code
-- （証券コード、DEI由来、カバレッジ725件中696件=96%）で補う。

{{ config(
    materialized='external',
    location=env_var('MART_ROOT', '/data/mart') ~ '/edinet_reit_financial_indicators.parquet',
    format='parquet'
) }}

with periods as (
    select
        doc_id, edinet_code, sec_code, filer_name, period_type,
        period_start, period_end, submit_date_time
    from {{ ref('cleansed__edinet__report_periods') }}
    where filer_category = 'reit' and period_end is not null
),

-- REITのsec_code(書類一覧APIのsecCode経由、上のperiods.sec_code)は常にNULL
-- (実機確認、2026-10-12発見)。DEIの証券コードタグ(intermediate__edinet__dei_facts.
-- sec_code)で補う(詳細はそちらのコメント参照)。
dei as (
    select doc_id, sec_code from {{ ref('intermediate__edinet__dei_facts') }}
),

latest_names as (
    select edinet_code, arg_max(filer_name, submit_date_time) as filer_name
    from periods
    where filer_name is not null
    group by edinet_code
),

per_doc as (
    select
        p.doc_id,
        p.edinet_code,
        coalesce(p.sec_code, d.sec_code) as sec_code,
        p.filer_name,
        p.period_type,
        p.period_start,
        p.period_end,
        p.submit_date_time,
        true as has_edinet_doc,
        rf.total_assets,
        rf.net_assets,
        rf.operating_income,
        rf.ordinary_income,
        rf.income_before_tax,
        rf.net_income,
        rf.amounts_source,
        rf.net_income_per_unit,
        rf.net_assets_per_unit,
        rf.distribution_per_unit,
        rf.distribution_in_excess_of_profit_per_unit,
        rf.investment_units_outstanding,
        rf.treasury_investment_units,
        rf.operating_revenue,
        rf.forecast_operating_revenue,
        rf.forecast_operating_income,
        rf.forecast_ordinary_income,
        rf.forecast_net_income,
        rf.forecast_distribution_per_unit,
        rf.forecast_distribution_in_excess_of_profit_per_unit
    from periods p
    left join dei d on d.doc_id = p.doc_id
    left join {{ ref('intermediate__edinet__reit_financial_facts') }} rf on rf.doc_id = p.doc_id

    union all by name

    select
        rf.doc_id,
        rf.edinet_code,
        rf.sec_code,
        n.filer_name,
        cast(null as varchar) as period_type,
        cast(null as date) as period_start,
        rf.period_end,
        cast(rf.disclosed_date as timestamp) as submit_date_time,
        false as has_edinet_doc,
        rf.total_assets,
        rf.net_assets,
        rf.operating_income,
        rf.ordinary_income,
        rf.income_before_tax,
        rf.net_income,
        rf.amounts_source,
        rf.net_income_per_unit,
        rf.net_assets_per_unit,
        rf.distribution_per_unit,
        rf.distribution_in_excess_of_profit_per_unit,
        rf.investment_units_outstanding,
        rf.treasury_investment_units,
        rf.operating_revenue,
        rf.forecast_operating_revenue,
        rf.forecast_operating_income,
        rf.forecast_ordinary_income,
        rf.forecast_net_income,
        rf.forecast_distribution_per_unit,
        rf.forecast_distribution_in_excess_of_profit_per_unit
    from {{ ref('intermediate__edinet__reit_financial_facts') }} rf
    left join latest_names n on n.edinet_code = rf.edinet_code
    where rf.doc_type_code is null
),

agg as (
select
    edinet_code,
    period_end,
    min(submit_date_time) as first_submit_date_time,
    case when bool_or(has_edinet_doc) then 'edinet' else 'tanshin' end as source,
    (list(doc_id order by submit_date_time desc))[1] as doc_id,
    (list(sec_code order by submit_date_time desc) filter (where sec_code is not null))[1] as sec_code,
    (list(filer_name order by submit_date_time desc) filter (where filer_name is not null))[1] as filer_name,
    (list(period_type order by submit_date_time desc) filter (where period_type is not null))[1] as period_type,
    (list(period_start order by submit_date_time desc) filter (where period_start is not null))[1] as period_start,
    (list(submit_date_time order by submit_date_time desc))[1] as submit_date_time,
    (list(total_assets order by submit_date_time desc) filter (where total_assets is not null))[1] as total_assets,
    (list(net_assets order by submit_date_time desc) filter (where net_assets is not null))[1] as net_assets,
    (list(operating_income order by submit_date_time desc) filter (where operating_income is not null))[1] as operating_income,
    (list(ordinary_income order by submit_date_time desc) filter (where ordinary_income is not null))[1] as ordinary_income,
    (list(income_before_tax order by submit_date_time desc) filter (where income_before_tax is not null))[1] as income_before_tax,
    (list(net_income order by submit_date_time desc) filter (where net_income is not null))[1] as net_income,
    (list(amounts_source order by submit_date_time desc) filter (where total_assets is not null))[1] as amounts_source,
    (list(net_income_per_unit order by submit_date_time desc) filter (where net_income_per_unit is not null))[1] as net_income_per_unit,
    (list(net_assets_per_unit order by submit_date_time desc) filter (where net_assets_per_unit is not null))[1] as net_assets_per_unit,
    (list(distribution_per_unit order by submit_date_time desc) filter (where distribution_per_unit is not null))[1] as distribution_per_unit,
    (list(distribution_in_excess_of_profit_per_unit order by submit_date_time desc) filter (where distribution_in_excess_of_profit_per_unit is not null))[1] as distribution_in_excess_of_profit_per_unit,
    (list(investment_units_outstanding order by submit_date_time desc) filter (where investment_units_outstanding is not null))[1] as investment_units_outstanding,
    (list(treasury_investment_units order by submit_date_time desc) filter (where treasury_investment_units is not null))[1] as treasury_investment_units,
    (list(operating_revenue order by submit_date_time desc) filter (where operating_revenue is not null))[1] as operating_revenue,
    (list(forecast_operating_revenue order by submit_date_time desc) filter (where forecast_operating_revenue is not null))[1] as forecast_operating_revenue,
    (list(forecast_operating_income order by submit_date_time desc) filter (where forecast_operating_income is not null))[1] as forecast_operating_income,
    (list(forecast_ordinary_income order by submit_date_time desc) filter (where forecast_ordinary_income is not null))[1] as forecast_ordinary_income,
    (list(forecast_net_income order by submit_date_time desc) filter (where forecast_net_income is not null))[1] as forecast_net_income,
    (list(forecast_distribution_per_unit order by submit_date_time desc) filter (where forecast_distribution_per_unit is not null))[1] as forecast_distribution_per_unit,
    (list(forecast_distribution_in_excess_of_profit_per_unit order by submit_date_time desc) filter (where forecast_distribution_in_excess_of_profit_per_unit is not null))[1] as forecast_distribution_in_excess_of_profit_per_unit
from per_doc
group by edinet_code, period_end
),

splits as (
    select code, effective_date, adj_factor
    from {{ ref('intermediate__mufg__corporate_actions') }}
    where effective_date is not null
),

factors as (
    select
        a.edinet_code,
        a.period_end,
        coalesce(exp(sum(ln(s.adj_factor)) filter (where s.effective_date > a.period_end)), 1.0)
            as split_factor_period_end,
        coalesce(exp(sum(ln(s.adj_factor)) filter (where s.effective_date > cast(a.first_submit_date_time as date))), 1.0)
            as split_factor_disclosed
    from (
        -- 初期(2021-06〜08提出)の書類はDEIにsec_codeが無くNULLのため、同一
        -- edinet_codeの他の期のsec_codeで補って分割を引く（補わないと最初の期だけ
        -- 分割前の基準のままになる）。
        select *, coalesce(sec_code, max(sec_code) over (partition by edinet_code)) as split_sec_code
        from agg
    ) a
    left join splits s on s.code = left(a.split_sec_code, 4)
    group by a.edinet_code, a.period_end
)

select
    a.* exclude (first_submit_date_time),
    a.first_submit_date_time,
    f.split_factor_period_end,
    f.split_factor_disclosed,
    a.net_income_per_unit * f.split_factor_disclosed as net_income_per_unit_adjusted,
    a.net_assets_per_unit * f.split_factor_disclosed as net_assets_per_unit_adjusted,
    a.distribution_per_unit * f.split_factor_period_end as distribution_per_unit_adjusted,
    a.distribution_in_excess_of_profit_per_unit * f.split_factor_period_end
        as distribution_in_excess_of_profit_per_unit_adjusted,
    a.investment_units_outstanding / f.split_factor_period_end as investment_units_outstanding_adjusted,
    a.treasury_investment_units / f.split_factor_period_end as treasury_investment_units_adjusted,
    a.forecast_distribution_per_unit * f.split_factor_disclosed as forecast_distribution_per_unit_adjusted,
    a.forecast_distribution_in_excess_of_profit_per_unit * f.split_factor_disclosed
        as forecast_distribution_in_excess_of_profit_per_unit_adjusted
from agg a
join factors f using (edinet_code, period_end)
