-- 業績予想・配当予想の修正のお知らせ（ir-disclosure-dl、disclosure_kind=forecast_revision）から
-- 取り出した修正後の年間配当予想の型付け版（毎回フル rebuild、Parquet、2026-12-20新設、#165）。
--
-- 1行=1PDF。値の解釈はlanding層（ir_disclosure_forecast_revision_facts.py）で済んでおり、
-- ここは型付けと、同じdocidが2つの日付にある場合の名寄せ（cleansed__ir_disclosure__
-- kessan_tanshinと同じ理由、最初の日付の1行）だけを行う。dividend_forecast_annualは
-- status='ok'（中間・期末・合計の検算が合い、対象期が分かる）の行だけが持つ。

{{ config(
    materialized='external',
    location=env_var('CLEANSED_ROOT', '/data/cleansed') ~ '/ir_disclosure_forecast_revisions.parquet',
    format='parquet'
) }}

select
    cast(file_date as date)                              as file_date,
    docid,
    edinet_code,
    sec_code,
    company_name,
    try_cast(disclosed_date as date)                     as disclosed_date,
    try_cast(disclosed_time as time)                     as disclosed_time,
    title,
    status,
    reason,
    try_cast(forecast_period_end as date)                as forecast_period_end,
    try_cast(dividend_forecast_annual as decimal(18, 4)) as dividend_forecast_annual,
    try_cast(_loaded_at as timestamptz)                  as _loaded_at
from {{ source('landing', 'ir_disclosure_forecast_revision_facts') }}
qualify row_number() over (partition by docid order by file_date, _loaded_at) = 1
