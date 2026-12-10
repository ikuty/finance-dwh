-- 配当利回りが現実的な範囲に収まっていること（警告）。実績の直近12か月配当÷終値が100%を超える行は、
-- 配当の基準が株価とずれている（分割前の実額、種類株の配当、上場前の配当）ため、マートが配当の列を
-- NULLにして dividend_basis='out_of_range' を付ける（#166）。値は隠さず、銘柄を警告で可視化する。
-- 実データ2026-12-10: 8303・300A・410A・3223。行が返れば警告（失敗にはしない）。

{{ config(severity='warn') }}

select
    jpx_code,
    dividend_basis,
    count(*)                 as days,
    max(dividend_yield)      as max_dividend_yield,
    max(forecast_dividend_yield) as max_forecast_dividend_yield
from {{ ref('mart__jpx_edinet__daily_valuation_indicators') }}
where dividend_basis = 'out_of_range' or dividend_yield > 1 or forecast_dividend_yield > 1
group by 1, 2
