-- 業績予想修正の行が、銘柄×開示日で一意で、okの行だけが値・対象期を持つこと。行が返れば失敗。

select jpx_code, disclosed_at, status, dividend_forecast_annual, forecast_period_end, count(*) over w as n
from {{ ref('intermediate__ir_disclosure__dividend_forecast_revisions') }}
window w as (partition by jpx_code, disclosed_at)
qualify count(*) over w > 1
    or (status = 'ok' and (dividend_forecast_annual is null or dividend_forecast_annual < 0 or forecast_period_end is null))
    or (status != 'ok' and dividend_forecast_annual is not null)
