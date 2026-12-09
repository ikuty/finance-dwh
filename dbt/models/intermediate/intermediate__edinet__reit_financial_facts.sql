-- 書類(doc_id)単位のREIT(投資法人)財務指標。他の3つの会計基準別intermediateモデル
-- （J-GAAP/IFRS/US GAAP）とは全く別の設計が必要（REITは経営指標等(5期比較)の
-- 構造化タグを持たず、1口当たり指標はEDINET側に一切存在しないため。詳細は
-- services/ir-disclosure-dl/docs/reit_support_design.md@finance-lake参照）。
--
-- 絶対額系（純資産・当期純利益等）: EDINETの生タグ（jppfs_cor:、通常企業の非
-- 経営指標等ファクトと共通の名前空間）から取得する。REITは常に非連結
-- （実機確認: 連結・個別列が{'個別','その他'}のみ、filer_category='reit'の
-- 全書類で'連結'が一度も出現しない）のため、他モデルのhas_consolidated判定・
-- 個別値フォールバックは不要。
--
-- 1口当たり系（EPS/BPS/分配金相当）・発行済投資口総数: EDINET側に構造化タグが
-- 存在しないため、ir-disclosure-dl経由のTDnet/JPX決算短信iXBRL（`tse-re-t:`
-- タクソノミ）から取得する。EDINETのdoc_id空間とは異なるため、edinet_code×
-- period_endで結合する（両者とも「当該REITの決算期末の月末日」を指すため同じ値に
-- なるはずだが、全量での一致率は未検証。既知の制限）。
--
-- context_idパターン（実機確認、2026-10-12、REIT全書類で検証済み）:
--   EDINET側: doc_type_code 120/130(有報/訂正有報)は'CurrentYearInstant/Duration_
--   NonConsolidatedMember'(当期)・'Prior1Year...'(前期)。160/170(半期報告書/訂正)は
--   'InterimInstant/Duration_NonConsolidatedMember'(当期)・'Prior1Interim...'
--   （前期同期）・'Prior1Year...'（前期末/前期通期）。通常企業向け3モデルの
--   Interim/CurrentQuarter/CurrentYTD判定と同根だが、REITは常に非連結のため
--   _NonConsolidatedMemberサフィックスを必須とする点が異なる。
--   ir_disclosure側: 'CurrentYear{Instant,Duration}_NonConsolidatedMember_
--   ResultMember'固定（REITの決算短信には四半期相当が無く、タイトルの「期」が
--   開示対象期間そのものを指すため、半期報告書相当のラベル分岐は不要）。

-- 決算短信だけにある期の行（2026-12-09、#170項目2）: EDINET有報がレイクに無い期
-- （2021-09-22提出分より前の約510期・56 REIT、最古は2016-07。および有報の提出前の最新期）も
-- 決算短信iXBRLには存在する。そこで、edinet_code×period_endに対応するEDINET書類が
-- 無い決算短信の期を、doc_id=決算短信のdocid・doc_type_code=NULLの行として追加する
-- （絶対額は決算短信のtse-re-t:タグ、百万円単位に丸められている。税引前当期純利益に
-- 相当するタグは決算短信に無くNULL）。sec_code・disclosed_date(決算短信の開示日)は
-- この行だけの列で、EDINET由来の行ではNULL。
--
-- 決算短信による金額の補完（2026-12-09、#170項目3）: EDINET APIが書類本体を返さない
-- （全形式404、2026-12-09再確認）書類があり、有報・半期報告書の行があっても財務項目が
-- 全てNULLになる（19書類）。EDINETの値が無い金額（総資産・純資産・営業利益・経常利益・
-- 純利益）だけを、同じ期の決算短信の値（百万円単位に丸められる）で埋め、どちらの値かを
-- amounts_source('edinet'/'tanshin')で示す。EDINETの値がある行は変えない。

{{ config(
    materialized='external',
    location=env_var('INTERMEDIATE_ROOT', '/data/intermediate') ~ '/edinet_reit_financial_facts.parquet',
    format='parquet'
) }}

with target_docs as (
    select doc_id, edinet_code, doc_type_code, period_end
    from {{ ref('cleansed__edinet__report_periods') }}
    where filer_category = 'reit'
),

edinet_relevant_facts as (
    select f.doc_id, f.item_name, f.context_id, f.value_num, td.doc_type_code
    from {{ ref('cleansed__edinet__facts') }} f
    inner join target_docs td on td.doc_id = f.doc_id
    where f.item_name in (
        '資産',
        '負債純資産',
        '純資産',
        '営業利益又は営業損失（△）',
        '経常利益又は経常損失（△）',
        '税引前当期純利益又は税引前当期純損失（△）',
        '当期純利益又は当期純損失（△）（平成26年3月28日財規等改正後）'
    )
),

edinet_current_period_facts as (
    select
        doc_id, item_name, value_num,
        case
            when doc_type_code in ('120', '130') then context_id = 'CurrentYearInstant_NonConsolidatedMember'
                or context_id = 'CurrentYearDuration_NonConsolidatedMember'
            when doc_type_code in ('160', '170') then context_id = 'InterimInstant_NonConsolidatedMember'
                or context_id = 'InterimDuration_NonConsolidatedMember'
            else false
        end as is_current_period
    from edinet_relevant_facts
),

edinet_aggregated as (
    select
        doc_id,
        max(case when item_name = '資産' and is_current_period then value_num end) as total_assets,
        max(case when item_name = '純資産' and is_current_period then value_num end) as net_assets,
        max(case when item_name = '営業利益又は営業損失（△）' and is_current_period then value_num end) as operating_income,
        max(case when item_name = '経常利益又は経常損失（△）' and is_current_period then value_num end) as ordinary_income,
        max(case when item_name = '税引前当期純利益又は税引前当期純損失（△）' and is_current_period then value_num end) as income_before_tax,
        max(case when item_name = '当期純利益又は当期純損失（△）（平成26年3月28日財規等改正後）' and is_current_period then value_num end) as net_income
    from edinet_current_period_facts
    where is_current_period
    group by doc_id
),

reit_ixbrl_relevant_facts as (
    select docid, sec_code, file_date, edinet_code, period_end, element_id, value_num,
        context_id like 'Next%' as is_forecast
    from {{ ref('cleansed__ir_disclosure__reit_ixbrl_facts') }}
    where element_id in (
        'tse-re-t:NetIncomePerUnitREIT',
        'tse-re-t:NetAssetsPerUnitREIT',
        'tse-re-t:DistributionsPerUnitExcludingDistributionsInExcessOfProfitREIT',
        'tse-re-t:DistributionsInExcessOfProfitPerUnitREIT',
        'tse-re-t:NumberOfInvestmentUnitsIncludingTreasuryInvestmentUnitsIssuedAtEndOfPeriodREIT',
        'tse-re-t:NumberOfTreasuryInvestmentUnitsIssuedAtEndOfPeriodREIT',
        'tse-re-t:TotalAssets',
        'tse-re-t:NetAssets',
        'tse-re-t:OperatingIncome',
        'tse-re-t:OrdinaryIncome',
        'tse-re-t:NetIncome',
        'tse-re-t:OperatingRevenuesREIT'
    )
    and context_id in (
        'CurrentYearInstant_NonConsolidatedMember_ResultMember',
        'CurrentYearDuration_NonConsolidatedMember_ResultMember',
        -- 中間決算短信（年1回決算+中間のREIT、ジャパン・ホテル・リート等11書類）の当期。
        -- 期末日は決算期末の6ヶ月前（load_ir_disclosure_reit.compute_reit_period_end）で、
        -- 通期の期とは別の期になる。この書類のCurrentYear...はForecastMemberのみ。
        'CurrentAccumulatedQ2Instant_NonConsolidatedMember_ResultMember',
        'CurrentAccumulatedQ2Duration_NonConsolidatedMember_ResultMember',
        -- 次期の業績予想（通期型の決算短信のみ。中間決算短信にはNextYear...が無い）
        'NextYearDuration_NonConsolidatedMember_ForecastMember'
    )
    and edinet_code is not null
    and period_end is not null
),

-- 同じ期に決算短信が複数ある場合（訂正・再提出）は、項目ごとに最新の書類の値を採る
-- （max だと訂正前の大きい値が残る。E31889 の 2023-01 は 2311 と 2240）。
reit_ixbrl_aggregated as (
    select
        edinet_code,
        period_end,
        arg_max(value_num, (file_date, docid)) filter (where not is_forecast and element_id = 'tse-re-t:NetIncomePerUnitREIT' and value_num is not null) as net_income_per_unit,
        arg_max(value_num, (file_date, docid)) filter (where not is_forecast and element_id = 'tse-re-t:NetAssetsPerUnitREIT' and value_num is not null) as net_assets_per_unit,
        arg_max(value_num, (file_date, docid)) filter (where not is_forecast and element_id = 'tse-re-t:DistributionsPerUnitExcludingDistributionsInExcessOfProfitREIT' and value_num is not null) as distribution_per_unit,
        coalesce(
            arg_max(value_num, (file_date, docid)) filter (where not is_forecast and element_id = 'tse-re-t:DistributionsInExcessOfProfitPerUnitREIT' and value_num is not null),
            case when bool_or(not is_forecast and element_id = 'tse-re-t:DistributionsInExcessOfProfitPerUnitREIT') then 0.0 end
        ) as distribution_in_excess_of_profit_per_unit,
        arg_max(value_num, (file_date, docid)) filter (where not is_forecast and element_id = 'tse-re-t:NumberOfInvestmentUnitsIncludingTreasuryInvestmentUnitsIssuedAtEndOfPeriodREIT' and value_num is not null) as investment_units_outstanding,
        coalesce(
            arg_max(value_num, (file_date, docid)) filter (where not is_forecast and element_id = 'tse-re-t:NumberOfTreasuryInvestmentUnitsIssuedAtEndOfPeriodREIT' and value_num is not null),
            case when bool_or(not is_forecast and element_id = 'tse-re-t:NumberOfTreasuryInvestmentUnitsIssuedAtEndOfPeriodREIT') then 0.0 end
        ) as treasury_investment_units,
        arg_max(value_num, (file_date, docid)) filter (where not is_forecast and element_id = 'tse-re-t:TotalAssets' and value_num is not null) as total_assets,
        arg_max(value_num, (file_date, docid)) filter (where not is_forecast and element_id = 'tse-re-t:NetAssets' and value_num is not null) as net_assets,
        arg_max(value_num, (file_date, docid)) filter (where not is_forecast and element_id = 'tse-re-t:OperatingIncome' and value_num is not null) as operating_income,
        arg_max(value_num, (file_date, docid)) filter (where not is_forecast and element_id = 'tse-re-t:OrdinaryIncome' and value_num is not null) as ordinary_income,
        arg_max(value_num, (file_date, docid)) filter (where not is_forecast and element_id = 'tse-re-t:NetIncome' and value_num is not null) as net_income,
        arg_max(value_num, (file_date, docid)) filter (where not is_forecast and element_id = 'tse-re-t:OperatingRevenuesREIT' and value_num is not null) as operating_revenue,
        arg_max(value_num, (file_date, docid)) filter (where is_forecast and element_id = 'tse-re-t:OperatingRevenuesREIT' and value_num is not null) as forecast_operating_revenue,
        arg_max(value_num, (file_date, docid)) filter (where is_forecast and element_id = 'tse-re-t:OperatingIncome' and value_num is not null) as forecast_operating_income,
        arg_max(value_num, (file_date, docid)) filter (where is_forecast and element_id = 'tse-re-t:OrdinaryIncome' and value_num is not null) as forecast_ordinary_income,
        arg_max(value_num, (file_date, docid)) filter (where is_forecast and element_id = 'tse-re-t:NetIncome' and value_num is not null) as forecast_net_income,
        arg_max(value_num, (file_date, docid)) filter (where is_forecast and element_id = 'tse-re-t:DistributionsPerUnitExcludingDistributionsInExcessOfProfitREIT' and value_num is not null) as forecast_distribution_per_unit,
        coalesce(
            arg_max(value_num, (file_date, docid)) filter (where is_forecast and element_id = 'tse-re-t:DistributionsInExcessOfProfitPerUnitREIT' and value_num is not null),
            case when bool_or(is_forecast and element_id = 'tse-re-t:DistributionsInExcessOfProfitPerUnitREIT') then 0.0 end
        ) as forecast_distribution_in_excess_of_profit_per_unit,
        arg_max(docid, file_date) as tanshin_docid,
        max(sec_code) as sec_code,
        min(file_date) as disclosed_date
    from reit_ixbrl_relevant_facts
    group by edinet_code, period_end
)

select
    td.doc_id,
    td.edinet_code,
    td.doc_type_code,
    td.period_end,
    coalesce(ea.total_assets, ria.total_assets) as total_assets,
    coalesce(ea.net_assets, ria.net_assets) as net_assets,
    coalesce(ea.operating_income, ria.operating_income) as operating_income,
    coalesce(ea.ordinary_income, ria.ordinary_income) as ordinary_income,
    ea.income_before_tax,
    coalesce(ea.net_income, ria.net_income) as net_income,
    case
        when ea.total_assets is not null then 'edinet'
        when ria.total_assets is not null then 'tanshin'
    end as amounts_source,
    ria.net_income_per_unit,
    ria.net_assets_per_unit,
    ria.distribution_per_unit,
    ria.distribution_in_excess_of_profit_per_unit,
    ria.investment_units_outstanding,
    ria.treasury_investment_units,
    ria.operating_revenue,
    ria.forecast_operating_revenue,
    ria.forecast_operating_income,
    ria.forecast_ordinary_income,
    ria.forecast_net_income,
    ria.forecast_distribution_per_unit,
    ria.forecast_distribution_in_excess_of_profit_per_unit,
    cast(null as varchar) as sec_code,
    cast(null as date) as disclosed_date
from target_docs td
left join edinet_aggregated ea on ea.doc_id = td.doc_id
left join reit_ixbrl_aggregated ria
    on ria.edinet_code = td.edinet_code and ria.period_end = td.period_end

union all by name

select
    ria.tanshin_docid as doc_id,
    ria.edinet_code,
    cast(null as varchar) as doc_type_code,
    ria.period_end,
    ria.total_assets,
    ria.net_assets,
    ria.operating_income,
    ria.ordinary_income,
    cast(null as double) as income_before_tax,
    ria.net_income,
    'tanshin' as amounts_source,
    ria.net_income_per_unit,
    ria.net_assets_per_unit,
    ria.distribution_per_unit,
    ria.distribution_in_excess_of_profit_per_unit,
    ria.investment_units_outstanding,
    ria.treasury_investment_units,
    ria.operating_revenue,
    ria.forecast_operating_revenue,
    ria.forecast_operating_income,
    ria.forecast_ordinary_income,
    ria.forecast_net_income,
    ria.forecast_distribution_per_unit,
    ria.forecast_distribution_in_excess_of_profit_per_unit,
    ria.sec_code,
    ria.disclosed_date
from reit_ixbrl_aggregated ria
where not exists (
    select 1 from target_docs td
    where td.edinet_code = ria.edinet_code and td.period_end = ria.period_end
)
