-- 中間期の行を持つ投資法人（1年決算）の直近12か月の値が、いずれかの決算期の値と一致すること。
-- 中間期を通期に足し合わせたり、中間期の値を12か月分として使ったりすると一致しなくなる。
with fin as (
    select
        edinet_code,
        net_income_per_unit_adjusted,
        distribution_per_unit_adjusted,
        coalesce(period_type = 'half'
                 or (source = 'tanshin' and distribution_per_unit_adjusted is null), false) as is_interim
    from {{ ref('mart__edinet__reit_financial_indicators') }}
),

targets as (select distinct edinet_code from fin where is_interim)

select
    d.jpx_code,
    d.file_date,
    d.net_income_per_unit_ttm_adjusted,
    d.distribution_per_unit_ttm_excl_excess_adjusted
from {{ ref('mart__jpx_edinet__reit_daily_valuation_indicators') }} d
join targets using (edinet_code)
where (d.net_income_per_unit_ttm_adjusted is not null and not exists (
        select 1 from fin f where f.edinet_code = d.edinet_code and not f.is_interim
            and abs(f.net_income_per_unit_adjusted - d.net_income_per_unit_ttm_adjusted) < 0.5))
   or (d.distribution_per_unit_ttm_excl_excess_adjusted is not null and not exists (
        select 1 from fin f where f.edinet_code = d.edinet_code and not f.is_interim
            and abs(f.distribution_per_unit_adjusted - d.distribution_per_unit_ttm_excl_excess_adjusted) < 0.5))
