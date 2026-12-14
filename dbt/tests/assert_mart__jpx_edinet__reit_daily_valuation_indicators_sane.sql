-- REITの日次バリュエーション指標が現実的な範囲に収まっていること（警告）。pbrが0.2〜5の外、
-- 分配金利回り・予想分配金利回り・利益利回りが30%超（利益利回りは-30%未満も）の行がある銘柄を
-- 一覧にする（値は隠さず可視化する）。行が返れば警告（失敗にはしない）。

{{ config(severity='warn') }}

select
    jpx_code,
    count(*)                              as days,
    min(pbr)                              as min_pbr,
    max(pbr)                              as max_pbr,
    max(distribution_yield_ttm)           as max_distribution_yield_ttm,
    max(forecast_distribution_yield)      as max_forecast_distribution_yield,
    max(earnings_yield_ttm)               as max_earnings_yield_ttm
from {{ ref('mart__jpx_edinet__reit_daily_valuation_indicators') }}
where pbr < 0.2 or pbr > 5
   or distribution_yield_ttm > 0.3
   or forecast_distribution_yield > 0.3
   or earnings_yield_ttm > 0.3 or earnings_yield_ttm < -0.3
group by 1
