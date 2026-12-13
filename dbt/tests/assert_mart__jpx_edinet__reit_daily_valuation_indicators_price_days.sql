-- REITの日次バリュエーションの行数が、株価のあるREITの取引日の数と一致すること。
-- 銘柄コードがREITマートにある銘柄の株価の日が、マートから落ちていないことを確認する。
-- 行が返れば失敗。

with reit_codes as (
    select distinct left(coalesce(sec_code, max(sec_code) over (partition by edinet_code)), 4) as jpx_code
    from {{ ref('mart__edinet__reit_financial_indicators') }}
),

expected as (
    select count(*) as n
    from {{ ref('intermediate__jpx__daily_prices_adjusted') }}
    where code in (select jpx_code from reit_codes where jpx_code is not null)
),

actual as (
    select count(*) as n from {{ ref('mart__jpx_edinet__reit_daily_valuation_indicators') }}
)

select expected.n as expected_rows, actual.n as actual_rows
from expected, actual
where expected.n != actual.n
