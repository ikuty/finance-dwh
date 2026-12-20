-- 予想配当の出所と値の有無が合っていること。値があれば出所は tanshin / revision、修正後が未定・
-- 読めない（revision_undetermined / revision_unknown）なら値は無い（#165）。行が返れば失敗。

select jpx_code, file_date, forecast_dividend_per_share_adjusted, forecast_dividend_basis
from {{ ref('mart__jpx_edinet__daily_valuation_indicators') }}
where (forecast_dividend_per_share_adjusted is not null
        and coalesce(forecast_dividend_basis, '') not in ('tanshin', 'revision'))
   or (forecast_dividend_per_share_adjusted is null and forecast_dividend_basis in ('tanshin', 'revision'))
