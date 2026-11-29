-- 決算短信(四半期・半期・通期)の純資産から、その期末時点の1株当たり純資産(BPS)を推定する
-- (毎回フル rebuild、Parquet。2026-11-05新設、PBRが空になる問題への対応)。
--
-- 背景: BPSは有価証券報告書(年次)にしか載らず(EDINETの四半期報告書は2024年に廃止、
-- 半期報告書にもほぼ無い)、直近の開示が四半期・半期だと日次のPBRがNULLになっていた
-- (全銘柄の約4割)。決算短信には当期末と前期末の純資産が載るため、前期末(年次)の
-- BPSに純資産の比を掛けて、最新期末のBPSを推定する:
--
--   bps_estimated = annual_bps × (net_assets ÷ net_assets_prior) [× 分割調整]
--
-- - 純資産の比は同じ決算短信の中の2値(当期末・前期末)で、純資産の定義(自己資本か
--   純資産合計か、非支配株主持分を含むか)が分子・分母で揃うため相殺される。株数は
--   不要(前期末と同じと仮定する)。
-- - 前期末のBPSは、EDINETの直近の年次(period_endが決算短信の期末より前)のもの。
-- - 株数の変化(自己株式の取得・消却・増資)は反映できない。そのため純資産が前期比
--   前期比が0.8倍未満または1.25倍超(-20%〜+25%の外)の行は推定せずNULL
--   (estimate_status='ratio_out_of_range')にする。かつては±10%だったが、#106で幅を広げた
--   (下記【#106】)。
-- - 決算短信の財政状態の表に「1株当たり純資産」が載る(bps_actual)文書は、推定せずその値を
--   直接使う(estimate_status='direct')。通期は#134、四半期・半期は#152。株数の変化も反映済み
--   で、±10%の安全装置は不要(成長企業の通期が利益だけで+10%を超えて空になっていた)。
--   精度(通期、2026-11-16、保存済みテキスト): EDINETの同期の年次BPSと突合できた8,656件で
--   中央値の誤差0.000%、1%以内98.7%、5%以内99.4%。四半期・半期(2026-11-22、本番parquet):
--   J-Quantsの四半期BPSと突合できた4,089件のうち5%以内4,087件(99.95%)。同じ文書の従来の推定は
--   3,611件で5%以内96.4%、直接値のほうが近いのが3,602件中3,600件。BPSが載らない文書(通期約1割、
--   四半期・半期の約8割)は、従来どおり推定する。
-- - 【#139】直接値は会計基準を問わず使う(日本基準・IFRS・US GAAP)。IFRS・US GAAPの表は
--   5列(4列目が比率(%)、BPSは5列目)で、かつて抽出器が4列目を取っていたためPBRが桁違い
--   に大きくなっていた(KDDI等)が、抽出器を単位行で列を決める方式に直した(再抽出済み)。
-- - 【#139 パート3】直接値が推定(年次BPS×調整比×純資産比)と大きくずれても、直接値を使う。
--   応急処置として推定との0.5〜2倍の安全弁を入れていたが、J-Quantsとの照合(2026-11-23)で、
--   安全弁に掛かった61行のうち短信のBPSが一致したのは60行(98%)、推定が一致したのは0行
--   だった。ずれの原因は、増資・自己株式取得などの株数の変化(推定は株数が同じと仮定)で、
--   期末〜開示日の間に分割があった文書は全体で9件だけだった。誤抽出の再発に備え、直接値が
--   推定と5倍超ずれる行を、警告のdbtテスト(assert_..._direct_plausible)で数える。
-- - 【#106】安全装置を±10%から0.8〜1.25倍に広げた。J-Quantsの四半期の純資産÷発行株数を
--   基準に、安全装置なしの推定値(bps_raw_estimate)の誤差を純資産比の帯ごとに見た(2026-11-29、
--   本番parquet、四半期・半期の行)。現行のok(0.9〜1.1)は13,864行で5%以内65%・10%以内83%
--   (基準が自己株式・少数株主持分を含むため、基準自体の誤差が大きい)。0.8〜0.9は536行で62%・79%、
--   1.1〜1.25は1,381行で66%・84%と、okと同等。1.25〜1.5は291行で46%・66%、1.5〜2は23%・38%、
--   2超は15%・20%と急に悪化する(増資等で株数が変わるため)。0.8未満(<0.7は62%・74%、
--   0.7〜0.8は55%・67%)は帯が分かれ件数が少ないため、下限は0.8とした。
--
-- 精度の検証(2026-11-05、Mac Miniの実データ): J-Quantsの四半期BPS(正解として照合のみに
-- 使用、推定には使っていない)229件との比較で、±10%内の209件は絶対誤差の中央値0.20%、
-- 5%以内95%、10%以内99%、最大12%。期間別の中央値: 第1四半期0.03%・中間0.18%・
-- 第3四半期0.81%。JT(2914)の2026年9月期第3四半期は推定2,321.4円・J-Quants 2,321.1円・
-- 株探の逆算約2,323円で一致。通期の決算短信(55件)での検証は中央値0.6%(1年分の株数変化が
-- 全て誤差になる厳しい条件)。
--
-- bps_estimatedは決算短信の期末(period_end)時点の株式数基準(period_end_cum_adj
-- は同日の累積調整係数)。mart__jpx_edinet__disclosed_fundamentalsのbps/period_end_cum_adj
-- と同じ扱いで、日次モデルが取引日の基準へ換算する。年次BPSの基準日と決算短信の期末の間に
-- 分割があれば、annual_cum_adj / period_end_cum_adj で調整済み。
--
-- 同じ(edinet_code, period_end)の決算短信が複数ある場合は、連結を優先し、開示日が新しい
-- ものを採用する(訂正等)。

{{ config(
    materialized='external',
    location=env_var('INTERMEDIATE_ROOT', '/data/intermediate') ~ '/ir_disclosure_bps_estimates.parquet',
    format='parquet'
) }}

with tanshin as (
    select
        edinet_code,
        left(sec_code, 4)  as jpx_code,
        docid,
        period_type,
        period_end,
        file_date          as disclosed_at,
        consolidation,
        accounting_standard,
        net_assets,
        net_assets_prior,
        bps_actual,
        row_number() over (
            partition by edinet_code, period_end
            order by case when consolidation = 'consolidated' then 0 else 1 end,
                     file_date desc, docid desc
        ) as rn
    from {{ ref('cleansed__ir_disclosure__kessan_tanshin') }}
    where extraction_status = 'ok'
      and edinet_code is not null
      and sec_code is not null
      and period_end is not null
),

annual as (
    select
        edinet_code,
        period_end          as annual_period_end,
        doc_id              as annual_doc_id,
        bps                 as annual_bps,
        period_end_cum_adj  as annual_cum_adj
    from {{ ref('mart__jpx_edinet__disclosed_fundamentals') }}
    where period_type = 'annual' and bps is not null and bps > 0
),

with_annual as (
    select
        t.*,
        a.annual_period_end,
        a.annual_doc_id,
        a.annual_bps,
        a.annual_cum_adj
    from (select * from tanshin where rn = 1) t
    asof left join annual a
        on a.edinet_code = t.edinet_code
        and t.period_end > a.annual_period_end
),

with_price as (
    select
        w.*,
        p.cum_adjustment_factor as period_end_cum_adj
    from with_annual w
    asof left join {{ ref('intermediate__jpx__daily_prices_adjusted') }} p
        on p.code = w.jpx_code
        and p.file_date <= w.period_end
),

-- 直接値の健全性チェック用に、±10%の安全装置を掛けない推定値(raw_estimate)を求める
-- (bps_raw_estimate列。推定には使わない。直接値が推定と大きくずれる行を警告のdbtテストで数える)。
with_raw as (
    select
        *,
        case
            when net_assets > 0 and net_assets_prior > 0
                and annual_bps is not null
                and datediff('day', annual_period_end, period_end) between 80 and 400
                and annual_cum_adj is not null
                and period_end_cum_adj is not null and period_end_cum_adj <> 0
            then annual_bps * (annual_cum_adj / period_end_cum_adj) * (net_assets / net_assets_prior)
        end as raw_estimate
    from with_price
),

with_direct_flag as (
    select
        *,
        coalesce(bps_actual > 0, false) as use_direct
    from with_raw
)

select
    edinet_code,
    jpx_code,
    docid,
    period_type,
    period_end,
    disclosed_at,
    consolidation,
    accounting_standard,
    net_assets,
    net_assets_prior,
    bps_actual,
    raw_estimate as bps_raw_estimate,
    net_assets / nullif(net_assets_prior, 0) as net_assets_ratio,
    annual_doc_id,
    annual_period_end,
    annual_bps,
    annual_cum_adj,
    period_end_cum_adj,
    case
        when use_direct
            then case when period_end_cum_adj is null or period_end_cum_adj = 0 then null else bps_actual end
        when net_assets is null or net_assets_prior is null or net_assets <= 0 or net_assets_prior <= 0
            then null
        when annual_bps is null or datediff('day', annual_period_end, period_end) not between 80 and 400
            then null
        when net_assets / net_assets_prior not between 0.8 and 1.25
            then null
        when annual_cum_adj is null or period_end_cum_adj is null or period_end_cum_adj = 0
            then null
        else annual_bps * (annual_cum_adj / period_end_cum_adj) * (net_assets / net_assets_prior)
    end as bps_estimated,
    case
        when use_direct
            then case when period_end_cum_adj is null or period_end_cum_adj = 0 then 'no_adjustment_factor' else 'direct' end
        when net_assets is null or net_assets_prior is null or net_assets <= 0 or net_assets_prior <= 0
            then 'net_assets_missing'
        when annual_bps is null or datediff('day', annual_period_end, period_end) not between 80 and 400
            then 'no_prior_annual'
        when net_assets / net_assets_prior not between 0.8 and 1.25
            then 'ratio_out_of_range'
        when annual_cum_adj is null or period_end_cum_adj is null or period_end_cum_adj = 0
            then 'no_adjustment_factor'
        else 'ok'
    end as estimate_status
from with_direct_flag
