-- 推定BPSが「年次BPS × 調整比 × 純資産比」と一致し、純資産比が0.8〜1.25倍以内であること。
-- 推定式や安全装置（0.8〜1.25倍）を変更したときの取りこぼしを検知する。行が返れば失敗。

select
    edinet_code,
    period_end,
    bps_estimated,
    annual_bps * (annual_cum_adj / period_end_cum_adj) * net_assets_ratio as expected,
    net_assets_ratio
from {{ ref('intermediate__ir_disclosure__bps_estimates') }}
where estimate_status = 'ok'
  and (
      bps_estimated is null
      or abs(bps_estimated / (annual_bps * (annual_cum_adj / period_end_cum_adj) * net_assets_ratio) - 1) > 1e-9
      or net_assets_ratio not between 0.8 and 1.25
  )

union all

-- 直接値(direct、通期・四半期・半期)は、決算短信のbps_actualと一致し、正の値であること。
select
    edinet_code,
    period_end,
    bps_estimated,
    bps_actual as expected,
    net_assets_ratio
from {{ ref('intermediate__ir_disclosure__bps_estimates') }}
where estimate_status = 'direct'
  and (
      bps_estimated is null or bps_estimated <= 0 or bps_estimated <> bps_actual
  )
