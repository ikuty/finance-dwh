-- 業績予想修正のお知らせにある修正後の年間配当予想を、銘柄×開示日で1行にしたもの
-- （毎回フル rebuild、Parquet、2026-12-20新設、#165）。日次マートの予想配当の時系列に、
-- 決算短信の予想（intermediate__ir_disclosure__dividend_ttm）と並べて使う。
--
-- 対象: 配当予想の修正と分かる開示（status = ok / undetermined / unknown）。業績予想だけの修正・
-- 子会社の予想・訂正は含めない。okの行だけが値を持つ。
--
-- 古い期の修正（is_superseded_period）: 対象期が、その開示までに出ている予想の対象期より古い修正は
-- 使わない（通期の決算短信で次期の予想が出た後に、終わった期の期末配当を修正した場合など）。
-- 「それまでの対象期」は、同じ日以前で最も新しい決算短信のforecast_period_end（決算期がタイトルから
-- 取れない会社はperiod_end。通期ならその翌日以降の期だけを新しいとみなす）と、それまでの修正の
-- 対象期の、新しいほう。
--
-- 株式数の基準: 開示日時点の効力発生日基準の累積調整係数（決算短信の予想と同じ）。
-- 既知の限界: 効力発生前の分割を織り込んだ額で予想を書く会社は、効力発生後に二重に換算される
-- （決算短信の予想と同じ限界）。

{{ config(
    materialized='external',
    location=env_var('INTERMEDIATE_ROOT', '/data/intermediate') ~ '/ir_disclosure_dividend_forecast_revisions.parquet',
    format='parquet'
) }}

with revisions as (
    select
        edinet_code,
        left(sec_code, 4) as jpx_code,
        docid,
        file_date         as disclosed_at,
        disclosed_time,
        status,
        reason,
        forecast_period_end,
        dividend_forecast_annual
    from {{ ref('cleansed__ir_disclosure__forecast_revisions') }}
    where status in ('ok', 'undetermined', 'unknown')
      and sec_code is not null
    -- 同じ日に複数あれば、時刻が最も遅い開示を採る
    qualify row_number() over (
        partition by left(sec_code, 4), file_date
        order by disclosed_time desc nulls last, (status = 'ok') desc, docid desc
    ) = 1
),

-- 決算短信ごとの「これより古い対象期の修正は使わない」境目
tanshin as (
    select
        left(sec_code, 4) as jpx_code,
        file_date         as disclosed_at,
        max(coalesce(
            forecast_period_end,
            case when period_type = 'annual' then period_end + interval 1 day else period_end end
        ))::date          as oldest_valid_period_end
    from {{ ref('cleansed__ir_disclosure__kessan_tanshin') }}
    where extraction_status = 'ok'
      and sec_code is not null
      and coalesce(forecast_period_end, period_end) is not null
    group by 1, 2
),

with_tanshin as (
    select
        r.*,
        t.oldest_valid_period_end,
        max(r.forecast_period_end) over (
            partition by r.jpx_code
            order by r.disclosed_at
            rows between unbounded preceding and 1 preceding
        ) as previous_revision_period_end
    from revisions r
    asof left join tanshin t
        on r.jpx_code = t.jpx_code
        and t.disclosed_at <= r.disclosed_at
)

select
    w.edinet_code,
    w.jpx_code,
    w.docid,
    w.disclosed_at,
    w.disclosed_time,
    w.status,
    w.reason,
    w.forecast_period_end,
    w.dividend_forecast_annual,
    p.shares_cum_adjustment_factor as shares_disclosed_cum_adj,
    coalesce(w.forecast_period_end < w.oldest_valid_period_end, false)
        or coalesce(w.forecast_period_end < w.previous_revision_period_end, false) as is_superseded_period
from with_tanshin w
asof left join {{ ref('intermediate__jpx__daily_prices_adjusted') }} p
    on p.code = w.jpx_code
    and p.file_date <= w.disclosed_at
