-- REIT(投資法人)の日次バリュエーション指標（銘柄(jpx_code)×取引日、毎回フル rebuild、Parquet。
-- 2026-12-13新設、#107）。株式向けのmart__jpx_edinet__daily_valuation_indicatorsと同じ考え方で、
-- REITの決算期ごとの指標（mart__edinet__reit_financial_indicators）と日次の株価を結ぶ。
--
-- 各取引日で「その日までに開示済みの決算期のうち、期末が最も新しい期」を使う（ASOF JOIN）。
-- 開示済みの判定は最初の提出日（first_submit_date_time）の翌日から。訂正報告書の先読みを避け、
-- 決算短信（開示日の0時）も当日に先読みしない。最新の期に値が無ければ、古い期の値は持ち越さず
-- NULLにする。
--
-- 指標:
--   pbr                          終値 ÷ 1口当たり純資産(調整後)。J-REITで一般にいうNAV倍率は
--                                鑑定評価額ベースの純資産（含み益込み）で割るが、決算書・決算短信に
--                                載る簿価の純資産で割るため、NAV倍率とは別の値（pbrとして出す）。
--   distribution_yield_ttm       直近12か月の1口当たり分配金（利益超過分配を含む） ÷ 終値
--   distribution_yield_ttm_excl_excess  同上（利益超過分配を除く）
--   forecast_distribution_yield  次期の予想分配金（利益超過分配を含む）を12か月に直した値 ÷ 終値
--   earnings_yield_ttm           直近12か月の1口当たり利益 ÷ 終値（売却益を含む）
--   market_cap                   終値 × 投資口数(自己投資口を除く、期末の口数)
--
-- 直近12か月: 期末が（最新の期末の12か月前, 最新の期末]の期を足す。各期の月数は同じ銘柄の前の期の
-- 期末からの月数で、合計が12か月ちょうど・全ての期に値があるときだけ値を出す（取得できない期
-- を飛ばして合算しない。最初の期は月数が不明のためNULL）。予想の年換算は、最新の期の月数
-- （6か月か12か月のときだけ）で12か月に直す。
--
-- 中間期の行: 1年決算の投資法人（8985）は、半期報告書(period_type='half')や分配金の無い中間の
-- 決算短信の行を持つ。通期の利益に含まれる期なので、直近12か月と予想の計算（期の月数を含む）から
-- 外し、直前の決算期の値を引き継ぐ。1口当たり純資産と口数は中間期の行の値を使う。
--
-- 分割調整: 1口当たりの値・口数は、REITマートの`*_adjusted`（現在の口数基準）を使い、株価は
-- 取引日の累積調整係数で現在の基準にそろえる。比は分割をまたいでも連続する。
--   pbr = (close × cum_adjustment_factor) / net_assets_per_unit_adjusted
-- 銘柄コードは、REITマートで同じedinet_codeの他の期のsec_codeで補う。株価の無い期・銘柄コードが
-- 取れない期は出ない。

{{ config(
    materialized='external',
    location=env_var('MART_ROOT', '/data/mart') ~ '/jpx_edinet_reit_daily_valuation_indicators.parquet',
    format='parquet'
) }}

with all_periods as (
    select
        edinet_code,
        coalesce(period_type = 'half'
                 or (source = 'tanshin' and distribution_per_unit_adjusted is null), false) as is_interim,
        left(coalesce(sec_code, max(sec_code) over (partition by edinet_code)), 4) as jpx_code,
        period_end,
        source,
        cast(first_submit_date_time as date) + 1 as visible_from,
        net_assets_per_unit_adjusted,
        net_income_per_unit_adjusted,
        distribution_per_unit_adjusted,
        coalesce(distribution_in_excess_of_profit_per_unit_adjusted, 0.0) as excess_adjusted,
        -- 利益超過分配が分配金の10倍を超える値は、発行体のタグの誤りと見られる（3296の2021-12期は
        -- 1口131,869円で分配金11,665円の約11倍、純資産293,089円の45%）。分配金に足さない。
        not (coalesce(distribution_in_excess_of_profit_per_unit_adjusted, 0.0) > 10 * distribution_per_unit_adjusted
             and distribution_per_unit_adjusted > 0) as excess_plausible,
        forecast_distribution_per_unit_adjusted,
        coalesce(forecast_distribution_in_excess_of_profit_per_unit_adjusted, 0.0) as forecast_excess_adjusted,
        investment_units_outstanding_adjusted
            - coalesce(treasury_investment_units_adjusted, 0.0) as units_net_adjusted
    from {{ ref('mart__edinet__reit_financial_indicators') }}
),

-- 決算期（中間期を除く）。monthsは前の決算期の期末からの月数。
periods as (
    select
        *,
        date_diff('month', lag(period_end) over (partition by edinet_code order by period_end), period_end)
            as months
    from all_periods
    where not is_interim
),

-- 各期を最新の期として、直近12か月の分配金・利益を足す。
ttm as (
    select
        p.edinet_code,
        p.period_end,
        case when sum(q.months) = 12 and count(q.distribution_per_unit_adjusted) = count(*)
                  and bool_and(q.excess_plausible)
            then sum(q.distribution_per_unit_adjusted + q.excess_adjusted) end as dist_ttm_incl,
        case when sum(q.months) = 12 and count(q.distribution_per_unit_adjusted) = count(*)
            then sum(q.distribution_per_unit_adjusted) end as dist_ttm_excl,
        case when sum(q.months) = 12 and count(q.net_income_per_unit_adjusted) = count(*)
            then sum(q.net_income_per_unit_adjusted) end as ni_ttm
    from periods p
    join periods q
        on q.edinet_code = p.edinet_code
        and q.period_end <= p.period_end
        and q.period_end > p.period_end - interval 12 month
    group by p.edinet_code, p.period_end
),

-- 決算期ごとの直近12か月の値と、次期の予想の年換算。
fiscal as (
    select
        p.edinet_code,
        p.period_end,
        t.dist_ttm_incl,
        t.dist_ttm_excl,
        t.ni_ttm,
        -- 予想の年換算。直近12か月の分配金の1/3〜3倍の外は、予想の口数基準が分割とずれている可能性が高く
        -- （分割の効力発生前に開示された決算で、予想が分割後の基準で載る。8951の2024-06期）、出さない。
        case when p.months in (6, 12) and p.forecast_distribution_per_unit_adjusted is not null
                  and (coalesce(t.dist_ttm_incl, t.dist_ttm_excl) is null
                       or (p.forecast_distribution_per_unit_adjusted + p.forecast_excess_adjusted) * 12.0 / p.months
                          between coalesce(t.dist_ttm_incl, t.dist_ttm_excl) / 3.0
                              and coalesce(t.dist_ttm_incl, t.dist_ttm_excl) * 3.0)
            then (p.forecast_distribution_per_unit_adjusted + p.forecast_excess_adjusted) * 12.0 / p.months
        end as forecast_dist_annual
    from periods p
    join ttm t using (edinet_code, period_end)
),

events as (
    select
        p.jpx_code,
        p.edinet_code,
        p.visible_from,
        p.period_end,
        p.source,
        p.net_assets_per_unit_adjusted,
        f.dist_ttm_incl,
        f.dist_ttm_excl,
        f.ni_ttm,
        f.forecast_dist_annual,
        p.units_net_adjusted
    from all_periods p
    -- 決算期の行は自身、中間期の行は直前の決算期の値になる。
    asof left join fiscal f
        on p.edinet_code = f.edinet_code
        and p.period_end >= f.period_end
    where p.jpx_code is not null and p.visible_from is not null
),

-- 開示日順に、その時点までで期末が最も新しい期を持ち越す。同じvisible_fromに複数の期があれば、
-- 期末が最も新しい行（その時点の累積の結果）に絞る。
timeline as (
    select jpx_code, visible_from, best
    from (
        select
            jpx_code,
            visible_from,
            period_end,
            arg_max(
                struct_pack(
                    edinet_code := edinet_code, period_end := period_end, source := source,
                    nav := net_assets_per_unit_adjusted,
                    dist_incl := dist_ttm_incl, dist_excl := dist_ttm_excl, ni := ni_ttm,
                    fc := forecast_dist_annual, units := units_net_adjusted
                ),
                date_diff('day', date '1970-01-01', period_end)
            ) over (
                partition by jpx_code
                order by visible_from, period_end
                rows between unbounded preceding and current row
            ) as best
        from events
    )
    qualify row_number() over (partition by jpx_code, visible_from order by period_end desc) = 1
),

prices as (
    select
        code as jpx_code,
        file_date,
        coalesce(pm_close, am_close) as close,
        cum_adjustment_factor
    from {{ ref('intermediate__jpx__daily_prices_adjusted') }}
    where code in (select jpx_code from events)
),

daily as (
    select
        p.jpx_code,
        p.file_date,
        p.close,
        p.close * p.cum_adjustment_factor as close_adjusted,
        t.best as b
    from prices p
    asof left join timeline t
        on p.jpx_code = t.jpx_code
        and t.visible_from <= p.file_date
)

select
    jpx_code,
    b.edinet_code as edinet_code,
    file_date,
    close,
    case when b.nav is not null and b.nav != 0 and close_adjusted is not null
        then close_adjusted / b.nav end as pbr,
    case when b.dist_incl is not null and close_adjusted is not null and close_adjusted != 0
        then b.dist_incl / close_adjusted end as distribution_yield_ttm,
    case when b.dist_excl is not null and close_adjusted is not null and close_adjusted != 0
        then b.dist_excl / close_adjusted end as distribution_yield_ttm_excl_excess,
    case when b.fc is not null and close_adjusted is not null and close_adjusted != 0
        then b.fc / close_adjusted end as forecast_distribution_yield,
    case when b.ni is not null and close_adjusted is not null and close_adjusted != 0
        then b.ni / close_adjusted end as earnings_yield_ttm,
    case when b.units is not null and close_adjusted is not null
        then close_adjusted * b.units end as market_cap,
    b.nav as net_assets_per_unit_adjusted,
    b.dist_incl as distribution_per_unit_ttm_adjusted,
    b.dist_excl as distribution_per_unit_ttm_excl_excess_adjusted,
    b.fc as forecast_distribution_per_unit_annual_adjusted,
    b.ni as net_income_per_unit_ttm_adjusted,
    b.period_end as financial_period_end,
    b.source as financial_source
from daily
