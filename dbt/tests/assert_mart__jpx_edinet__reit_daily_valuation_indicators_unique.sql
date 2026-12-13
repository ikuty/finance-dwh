-- mart__jpx_edinet__reit_daily_valuation_indicators は (jpx_code, file_date) で一意であること。
-- 同じ銘柄コードに複数のedinet_codeが結び付くと重複する。行が返れば失敗。

select
    jpx_code,
    file_date,
    count(*) as n
from {{ ref('mart__jpx_edinet__reit_daily_valuation_indicators') }}
group by 1, 2
having count(*) > 1
