-- 銘柄(jpx_code)×取引日(file_date)ごとの株価評価指標（毎回フル rebuild、Parquet）。
-- mart__jpx_edinet__valuation_indicators（銘柄×期grain、決算期末日/直近営業日の
-- 2基準が1行に同居し解釈が難しいと判明）を置き換える（2026-09-25、ユーザー判断）。
-- 日次grainにすることで「最新」は単に最終行になり、決算期末日時点のスナップショット
-- も日次系列から該当日を1行引くだけで得られる。任意日の推移も取得できる。
--
-- 責務分離(2026-09-26、ユーザー判断): 株価(close)と連動して日次で変化する指標
-- （pbr/per/market_cap/psr/earnings_yield/dividend_yield、および分割・併合調整
-- 済みの*_adjusted列）だけをこのモデルに残す。eps/bps/sales/shares_outstanding/
-- dividend_per_share等の開示値そのものや、fiscal_year/period_type/period_end/
-- submit_date_time等の開示メタデータは、決算期・分割イベントが起きない限り値が
-- 変わらず日次grainでは冗長なため、開示grainのmart__jpx_edinet__disclosed_
-- fundamentalsへ切り出した。それらが必要な場合はdoc_idで結合する。
--
-- 「その取引日時点で参照可能な最新の開示」の判定(重要、docs/mart_indicators.md
-- 「今後の拡張候補」で事前検討済み):
--   決算期末日ではなく submit_date_time（開示日）を基準にする。決算期末日を基準に
--   すると、実際にはまだ開示されていない数値を先読みしてしまう（実データで通期は
--   約87〜90日、四半期でも約42〜43日のディスクロージャーラグを確認済み）。
--   ASOF JOIN（submit_date_time <= file_date、直近1件）で判定する。
--
-- 分割・併合をまたぐ期間のEPS/BPS/発行済株式数の調整(重要):
--   株価はintermediate__jpx__daily_prices_adjustedの累積調整係数
--   （cum_adjustment_factor、対象日より後の分割・併合の影響を織り込んだ係数）で
--   既に調整済みだが、EPS/BPS/shares_outstandingは開示時点の株式数のまま。
--   ある開示の後（period_end後）に分割・併合が起きると、次の開示までの間は
--   「調整後株価 ÷ 未調整EPS」で計算が歪む（分割比率の分だけPERが不自然に
--   高く/低く出る）。
--
--   開示の権利落ち日基準の累積調整係数(period_end_cum_adj、mart__jpx_edinet__
--   disclosed_fundamentalsで開示grainとして事前計算済み)と、対象取引日自身の
--   累積調整係数(file_date_cum_adj)の比を使い、EPS/BPSを対象取引日の株式数基準へ
--   変換する:
--     adj_ratio = period_end_cum_adj / file_date_cum_adj
--     eps_adjusted = eps × adj_ratio
--     bps_adjusted = bps × adj_ratio
--
--   発行済株式数と1株配当は別の係数を使う(2026-10-04修正、2026-11-04再修正、重要):
--   上のperiod_end_cum_adj/file_date_cum_adjはex_rights_date（権利落ち日、株価が
--   調整後水準になる日）基準だが、決算期末日時点の「実際の」発行済株式数・「実際に
--   支払われた」1株配当は、分割・併合の効力発生日(effective_date、実際に株式数が
--   変わる日)基準で換算する必要がある。この2つの基準日は通常1〜3日ズレ、決算期末日が
--   ちょうどこの隙間（ex_rights_date ≦ period_end ＜ effective_date）に入る開示が
--   全期間で約780件ある（NTT 2023年6月期・KDDI 2025年3月期・京王電鉄2026年3月期ほか。
--   多くの企業が決算期末の翌月1日を分割の効力発生日に設定するため構造的に頻発する）。
--
--   - 決算期末日側: shares_period_end_cum_adj（効力発生日基準。期末時点の株数・配当は
--     期末後の分割をまだ織り込んでいない実額のため）。
--   - 取引日側: file_date_cum_adj（権利落ち日基準。close自体がこの係数で調整済みの
--     水準のため、同じ基準で揃える。効力発生日基準を使うと、権利落ち日〜効力発生日の
--     数日間は「分割後の株価 × 分割前の株数」になり時価総額が分割比分だけ過小になる）。
--     shares_adj_ratio = shares_period_end_cum_adj / file_date_cum_adj
--     shares_outstanding_adjusted = shares_outstanding / shares_adj_ratio
--     dividend_per_share_adjusted  = dividend_per_share × shares_adj_ratio
--   （market_cap/psrはshares_outstanding_adjusted、dividend_yieldは配当側を使う。
--   分割・併合が無ければshares_adj_ratio=1で無調整。変わるのは上記の隙間に期末が
--   入る開示と、権利落ち日〜効力発生日の取引日のみ。検証: 1:2分割(adj_factor=0.5)
--   で期末が効力発生日より前なら、shares_adj_ratio=0.5、株数は2倍・配当は半分と、
--   符号・方向とも整合する。）
--
--   EPS/BPSはadj_ratio（権利落ち日基準）のまま: 会社が期末後の分割をEPS/BPSには
--   決算短信・有報で遡及適用して開示するため、期末が隙間に入る場合も係数1で正しい。
--   一方1株配当は「実際に支払った額」が開示される（京王電鉄の決算短信注記: 「株式
--   分割前の実際の配当金の額を記載」）ため、EPS/BPSと同じadj_ratioで調整すると分割前の
--   額のまま残り、配当利回りが分割比分だけ過大になっていた（京王電鉄9008: 2.9%のところ
--   14.3%）。隙間に期末が入る年次開示279件のうち、前期の配当額と比べて遡及修正の疑い
--   があるのは7件のみ（4439・9368・9780・9223・9107・7071・4055、いずれも2021〜2025年。
--   272件は分割前の実額で開示）。この7件は二重に調整され配当が過小になるが、
--   個別判定の手段が無く既知の限界とする。
--
-- sales（売上高）・trading_value等、企業単位の総額指標は株式数に依存しないため
-- 調整不要（disclosed値をそのまま使う）。
--
-- per・earnings_yieldは「実績EPS」ベース(重要、2026-09-25実データ検証):
--   ここでのeps（延いてはper・earnings_yield）は、EDINET開示（有価証券報告書・
--   四半期報告書）に基づく確定済み実績値であり、証券会社サイト等で一般的に
--   デフォルト表示される「予想PER」（会社が発表した進行期の業績予想EPSを使う）
--   とは異なる。実機で3087（ドトール・日レスホールディングス）を例に、株価3,210円
--   時点の各サイトの表示を突合した:
--     - かぶたん(17.9倍)・Yahoo!ファイナンス(17.85倍、UI上に「会社予想」と明記):
--       進行期（2027.02期）の会社予想EPS(179.6円)を使用。3210/179.6≒17.88で一致。
--     - みんかぶ(18.8倍): 直近確定期（2026.02期）の実績EPS(170.7円)を使用。
--       3210/170.7≒18.81で一致。このmartの計算方式と同じ。
--   会社予想EPSは決算短信・適時開示の「業績予想」欄に記載される情報で、EDINETの
--   有価証券報告書・四半期報告書には通常含まれないため、現状のデータソースからは
--   予想PERを算出できない（別データソースが必要、未対応）。
--
-- dividend_per_share_adjusted・dividend_yield(2026-09-25追加): EDINETの１株当たり
-- 配当額（経営指標等表由来、開示時点の株式数基準）を、shares_adj_ratio（上の
-- 「発行済株式数と1株配当は別の係数を使う」参照、2026-11-04変更）で対象取引日の
-- 株式数基準へ変換した上でdividend_per_share_adjustedとし、
-- dividend_yield = dividend_per_share_adjusted / closeとする。
--
-- dividend_yield・dividend_per_share_ttm_adjustedの配当は、2026-11-12から決算短信の配当表由来の
-- 直近12か月配当を含む時系列（dividend_timeline、出所はdividend_basis）を使う。半期報告書に
-- 1株配当が載らず、半期開示が最新の期間に全銘柄でNULLになっていた問題への対応(#108)。
-- 予想ベースの配当利回り（forecast_dividend_yield）も別列で持つ（決算短信または業績予想修正の
-- 予想年間配当÷close、出所はforecast_dividend_basis）。
--
-- disclosure_period_end・fiscal_quarter・is_first_day_after_disclosure(2026-11-16追加、#129):
-- バリュエーション履歴を四半期ごとに取得するための列。intermediate__disclosure_events
-- （EDINETと決算短信を合わせ、期ごとに最初に可視になる日時）から、各日で「可視な最新の期」
-- （期末が最も新しい期）とその会計期（1Q〜4Q）を出し、その期が最初に反映される営業日だけ
-- is_first_day_after_disclosureをtrueにする。既存の指標の値は変えない。注意: 決算短信の開示日に
-- 更新されるのはpbr（BPS）と配当で、perのEPSは当面EDINETのみ（#130で決算短信を先にする）。
-- そのため最初の営業日の行は、perだけ前の期のままになる。
--
-- per/psr/dividend_yield/earnings_yieldはTTM（直近12か月）ベース(2026-11-01変更、
-- 重要): 四半期・半期開示のeps/sales/dividend_per_shareは期首からの累積値のため、
-- これらをそのまま分母にすると通期開示の度に値が不連続に跳ねる（実データ検証:
-- ジャパニアス(9558)でPERが年2回切り替わることを確認、詳細はmart__jpx_edinet__
-- disclosed_fundamentalsのコメント参照）。disclosed_fundamentals側で事前計算した
-- eps_ttm/sales_ttm/dividend_per_share_ttmを使う。bps（期末時点のスナップショット、
-- 累積値ではない）はTTM化の対象外のためpbrは変更なし。
-- eps_ttm_adjustedはeps_adjusted等と同じadj_ratio、dividend_per_share_ttm_adjusted
-- はshares_adj_ratioで対象取引日の株式数基準へ変換した値（透明性のため列として公開する）。

{{ config(
    materialized='external',
    location=env_var('MART_ROOT', '/data/mart') ~ '/jpx_edinet_daily_valuation_indicators.parquet',
    format='parquet'
) }}

with prices as (
    select
        code,
        file_date,
        coalesce(pm_close, am_close) as close,
        cum_adjustment_factor as file_date_cum_adj
    from {{ ref('intermediate__jpx__daily_prices_adjusted') }}
),

-- 移動平均（5・25・75日）。分割・併合をまたいでも段差が出ないよう、銘柄の最新の取引日の株式数
-- 基準にそろえた終値（close_split_adjusted。最新の日はcloseと同じ）で計算する。累積調整係数を
-- 最新の日の係数で割るのは、公表済みでまだ権利落ち日が来ていない分割を最新の値に掛けないため。
-- 日数は終値のある日だけを数え、足りない間はNULL。終値の無い日の行もNULL。
split_adjusted_closes as (
    select
        code,
        file_date,
        close * (file_date_cum_adj / first_value(file_date_cum_adj) over (
            partition by code order by file_date desc
        )) as close_split_adjusted
    from prices
),

moving_averages as (
    select
        code as ma_code,
        file_date as ma_date,
        close_split_adjusted,
        case when count(*) over w5 = 5 then avg(close_split_adjusted) over w5 end as ma_5,
        case when count(*) over w25 = 25 then avg(close_split_adjusted) over w25 end as ma_25,
        case when count(*) over w75 = 75 then avg(close_split_adjusted) over w75 end as ma_75
    from split_adjusted_closes
    where close_split_adjusted is not null
    window
        w5 as (partition by code order by file_date rows between 4 preceding and current row),
        w25 as (partition by code order by file_date rows between 24 preceding and current row),
        w75 as (partition by code order by file_date rows between 74 preceding and current row)
),

fundamentals as (
    select
        jpx_code, doc_id, submit_date_time,
        eps, bps, sales, shares_outstanding, dividend_per_share,
        eps_ttm, sales_ttm,
        period_end_cum_adj, shares_period_end_cum_adj
    from {{ ref('mart__jpx_edinet__disclosed_fundamentals') }}
    -- 同じ日時に複数の期の書類が出ることがある（訂正の一括提出など）。期末が最も新しい書類に
    -- 絞る（ASOF JOINが同じキーの行から任意の1行を選ばないようにするため）。
    qualify row_number() over (
        partition by jpx_code, submit_date_time order by period_end desc nulls last, doc_id desc
    ) = 1
),

-- PBR用のBPSの時系列（2026-11-05追加）: BPSは年次にしか載らないため、直近の開示が
-- 半期・四半期だとPBRがNULLになっていた。決算短信の純資産から推定したBPS
-- （intermediate__ir_disclosure__bps_estimates）を加え、各日で「期末が最も新しい」BPSを
-- 採用する。期末が同じ場合の優先順位: EDINETのBPS(3) > 決算短信の推定(2) > BPSのないEDINET
-- 行(1) > 推定できなかった決算短信(0)。最新の期末の行にBPSが無い（推定も不可）場合は、
-- 古い年次のBPSを繰り越さずPBRをNULLにする（古い純資産で値が歪むため）。
-- 決算短信は開示日の翌日から参照可能（EDINETのsubmit_date_timeを日付と比較する既存の
-- 扱いに合わせ、当日の引け後の開示を先読みしない）。
bps_events as (
    select
        jpx_code,
        submit_date_time                             as disclosed_at,
        period_end,
        case when bps is not null then 3 else 1 end  as prio,
        bps                                          as bps_pe,
        period_end_cum_adj                           as pe_cum_adj,
        'edinet'                                     as basis,
        doc_id                                       as tie_key
    from {{ ref('mart__jpx_edinet__disclosed_fundamentals') }}
    union all
    select
        jpx_code,
        cast(disclosed_at as timestamp) + interval 1 day as disclosed_at,
        period_end,
        case when bps_estimated is not null then 2 else 0 end as prio,
        bps_estimated                                as bps_pe,
        period_end_cum_adj                           as pe_cum_adj,
        case when estimate_status = 'direct' then 'tanshin_direct' else 'tanshin_estimated' end as basis,
        null                                         as tie_key
    from {{ ref('intermediate__ir_disclosure__bps_estimates') }}
    -- 推定できなかった理由が「純資産が大きく動いた」(ratio_out_of_range)なら、古い年次のBPSは
    -- 当てにならないのでNULLの行として採用する。純資産が取れない・前期の年次が無い等の
    -- 抽出・データ不足の場合は決算短信を無視し、従来どおり（その時点の最新の開示で判定）にする。
    where estimate_status in ('direct', 'ok', 'ratio_out_of_range')
),

-- 開示日順に、その時点までで「期末が最も新しい（同点なら優先順位が高く、それも同じなら
-- 開示日が新しい）」行を持ち越す（訂正報告書などで同じ期末の行が複数ある場合に、直近の開示を採る）。
bps_timeline as (
    select
        jpx_code,
        disclosed_at,
        arg_max(
            struct_pack(period_end := period_end, bps_pe := bps_pe, pe_cum_adj := pe_cum_adj, basis := basis),
            (date_diff('day', date '1970-01-01', period_end) * 10 + prio) * 10000000000
                + cast(epoch(disclosed_at) as bigint)
        ) over (
            partition by jpx_code
            order by disclosed_at, period_end, prio
            rows between unbounded preceding and current row
        ) as best
    -- 同じ日時の行は、期末と優先順位が最も高い1行に絞ってから持ち越す（残すと、ASOF JOINが
    -- 持ち越しの途中の行を選びうる）。他の行は後の日にも勝たないので、値は変わらない。
    from (
        select * from bps_events
        where period_end is not null
        qualify row_number() over (
            partition by jpx_code, disclosed_at
            order by period_end desc, prio desc, tie_key desc nulls last, bps_pe desc nulls last
        ) = 1
    )
),

-- 配当（実績・直近12か月）の時系列（2026-11-12追加、#108）: 半期報告書に1株当たり配当額が
-- 載らず、半期開示が最新の期間はEDINETのdividend_per_share_ttmがNULLになり、配当利回りが
-- 全銘柄で空になっていた。決算短信の配当表から算出した直近12か月配当
-- （intermediate__ir_disclosure__dividend_ttm、status='ok'の行のみ）を加え、bps_timelineと
-- 同じく各日で「期末が最も新しい」配当を採用する。期末が同じ場合の優先順位: EDINETの
-- TTM配当（通期・値のある行）(3) > 決算短信(2) > TTM配当がNULLのEDINET行(1)。最新の期末の行
-- に配当が無い（決算短信も取れていない）場合は、古い期末の配当を繰り越さず利回りをNULLにする。
-- 決算短信は開示日の翌日から参照可能（当日引け後の開示を先読みしない、bps_eventsと同じ）。
-- 株式数の基準は各行の期末日時点（div_cum_adj、効力発生日基準のshares_period_end_cum_adj）。
dividend_events as (
    select
        jpx_code,
        submit_date_time                                          as disclosed_at,
        period_end,
        case when dividend_per_share_ttm is not null then 3 else 1 end as prio,
        dividend_per_share_ttm                                    as div_ttm,
        shares_period_end_cum_adj                                 as div_cum_adj,
        'edinet'                                                  as basis,
        doc_id                                                    as tie_key
    from {{ ref('mart__jpx_edinet__disclosed_fundamentals') }}
    union all
    select
        jpx_code,
        cast(disclosed_at as timestamp) + interval 1 day          as disclosed_at,
        period_end,
        2                                                         as prio,
        dividend_ttm                                              as div_ttm,
        shares_period_end_cum_adj                                 as div_cum_adj,
        'tanshin'                                                 as basis,
        null                                                      as tie_key
    from {{ ref('intermediate__ir_disclosure__dividend_ttm') }}
    where dividend_ttm_status = 'ok'
),

dividend_timeline as (
    select
        jpx_code,
        disclosed_at,
        arg_max(
            struct_pack(period_end := period_end, div_ttm := div_ttm, div_cum_adj := div_cum_adj, basis := basis),
            (date_diff('day', date '1970-01-01', period_end) * 10 + prio) * 10000000000
                + cast(epoch(disclosed_at) as bigint)
        ) over (
            partition by jpx_code
            order by disclosed_at, period_end, prio
            rows between unbounded preceding and current row
        ) as best
    -- bps_timelineと同じく、同じ日時の行は1行に絞ってから持ち越す。
    from (
        select * from dividend_events
        where period_end is not null
        qualify row_number() over (
            partition by jpx_code, disclosed_at
            order by period_end desc, prio desc, tie_key desc nulls last, div_ttm desc nulls last
        ) = 1
    )
),

-- 配当（予想・当期の年間配当）の時系列（#108、2026-12-20に業績予想修正を追加 #165）: 会社が直近に
-- 開示した予想を、次の開示まで持ち越す（期末ではなく開示日の新しいものを採る）。出所は2つ:
--   tanshin  : 決算短信の予想行（合計、または分割をまたぐ中間・期末の換算）。算出できない決算短信
--              （予想が未定・抽出できない等）は事象に含めず、直前の予想を持ち越す。
--   revision : 業績予想・配当予想の修正のお知らせ。修正後の額が未定・読めない場合は、修正前の予想が
--              もう有効でないため、値をNULLにする（出所は revision_undetermined / revision_unknown）。
-- 対象期が既に出ている予想より古い修正（is_superseded_period）は使わない。同じ日に両方あれば決算短信を
-- 採る（修正後の予想が載っているため）。株式数の基準は開示日時点（fc_cum_adj）。
forecast_events as (
    select jpx_code, visible_from, fc_period_end, fc_value, fc_cum_adj, fc_basis
    from (
        select
            jpx_code,
            cast(disclosed_at as timestamp) + interval 1 day as visible_from,
            forecast_period_end                              as fc_period_end,
            dividend_forecast_annual                         as fc_value,
            shares_disclosed_cum_adj                         as fc_cum_adj,
            'tanshin'                                        as fc_basis,
            2                                                as prio,
            period_end                                       as order_key
        from {{ ref('intermediate__ir_disclosure__dividend_ttm') }}
        where dividend_forecast_status in ('ok', 'ok_total_only', 'ok_split_adjusted')
        union all
        select
            jpx_code,
            cast(disclosed_at as timestamp) + interval 1 day as visible_from,
            forecast_period_end                              as fc_period_end,
            dividend_forecast_annual                         as fc_value,
            shares_disclosed_cum_adj                         as fc_cum_adj,
            case status when 'ok' then 'revision' else 'revision_' || status end as fc_basis,
            1                                                as prio,
            forecast_period_end                              as order_key
        from {{ ref('intermediate__ir_disclosure__dividend_forecast_revisions') }}
        where not is_superseded_period
          and (status != 'ok' or shares_disclosed_cum_adj is not null)
    )
    qualify row_number() over (
        partition by jpx_code, visible_from order by prio desc, order_key desc nulls last
    ) = 1
),

-- 開示イベントの時系列（#129）: その日までに可視になった期のうち、期末が最も新しい期を持ち越す。
-- 同じvisible_fromに複数の期があれば、期末が最も新しい行（その時点の累積の結果）に絞る
-- （ASOF JOINが同じキーの行から任意の1行を選ばないようにするため）。
disclosure_timeline as (
    select jpx_code, visible_from, best
    from (
        select
            jpx_code,
            visible_from,
            period_end,
            arg_max(
                struct_pack(period_end := period_end, fiscal_quarter := fiscal_quarter),
                date_diff('day', date '1970-01-01', period_end)
            ) over (
                partition by jpx_code
                order by visible_from, period_end
                rows between unbounded preceding and current row
            ) as best
        from {{ ref('intermediate__disclosure_events') }}
    )
    qualify row_number() over (partition by jpx_code, visible_from order by period_end desc) = 1
),

-- 各取引日について、その日「時点で開示済み」の直近の開示をASOF JOINで判定する。
daily as (
    select
        p.code as jpx_code,
        p.file_date,
        p.close,
        p.file_date_cum_adj,
        m.close_split_adjusted, m.ma_5, m.ma_25, m.ma_75,
        f.doc_id,
        f.eps, f.bps, f.sales, f.shares_outstanding, f.dividend_per_share,
        f.eps_ttm, f.sales_ttm,
        f.period_end_cum_adj, f.shares_period_end_cum_adj,
        b.best.bps_pe as bps_timeline_bps, b.best.pe_cum_adj as bps_timeline_cum_adj,
        b.best.basis as bps_timeline_basis, b.best.period_end as bps_timeline_period_end,
        d.best.div_ttm as div_timeline_ttm, d.best.div_cum_adj as div_timeline_cum_adj,
        d.best.basis as div_timeline_basis, d.best.period_end as div_timeline_period_end,
        fe.fc_value, fe.fc_cum_adj, fe.fc_period_end, fe.fc_basis,
        dt.best.period_end as disc_period_end, dt.best.fiscal_quarter as disc_fiscal_quarter
    from prices p
    left join moving_averages m
        on p.code = m.ma_code
        and p.file_date = m.ma_date
    asof left join fundamentals f
        on p.code = f.jpx_code
        and f.submit_date_time <= p.file_date
    asof left join bps_timeline b
        on p.code = b.jpx_code
        and b.disclosed_at <= p.file_date
    asof left join dividend_timeline d
        on p.code = d.jpx_code
        and d.disclosed_at <= p.file_date
    asof left join forecast_events fe
        on p.code = fe.jpx_code
        and fe.visible_from <= p.file_date
    asof left join disclosure_timeline dt
        on p.code = dt.jpx_code
        and dt.visible_from <= p.file_date
),

-- 配当利回りの外れ値の除外（#166）: 実績の直近12か月配当÷終値が100%を超える行は、配当の基準が
-- 株価とずれている（分割前の実額、種類株の配当、上場前の配当）ため、配当の列を出さない。
-- dividend_basis に 'out_of_range' を残して可視化する（警告テストが銘柄を一覧する）。
daily_y as (
    select
        *,
        case when div_timeline_ttm is not null and close is not null and close != 0
                  and div_timeline_cum_adj is not null and file_date_cum_adj is not null and file_date_cum_adj != 0
            then (div_timeline_ttm * div_timeline_cum_adj / file_date_cum_adj) / close end as div_yield_raw
    from daily
)

select
    jpx_code,
    file_date,
    close,
    close_split_adjusted,
    ma_5,
    ma_25,
    ma_75,
    doc_id,
    case when period_end_cum_adj is not null and file_date_cum_adj is not null and file_date_cum_adj != 0
        then period_end_cum_adj / file_date_cum_adj end as adj_ratio,
    case when shares_period_end_cum_adj is not null and file_date_cum_adj is not null and file_date_cum_adj != 0
        then shares_period_end_cum_adj / file_date_cum_adj end as shares_adj_ratio,
    case when period_end_cum_adj is not null and file_date_cum_adj is not null and file_date_cum_adj != 0
        then eps * period_end_cum_adj / file_date_cum_adj end as eps_adjusted,
    case when bps_timeline_bps is not null and bps_timeline_cum_adj is not null and file_date_cum_adj is not null and file_date_cum_adj != 0
        then bps_timeline_bps * bps_timeline_cum_adj / file_date_cum_adj end as bps_adjusted,
    case when shares_period_end_cum_adj is not null and shares_period_end_cum_adj != 0 and file_date_cum_adj is not null
        then shares_outstanding * file_date_cum_adj / shares_period_end_cum_adj end as shares_outstanding_adjusted,
    case when shares_period_end_cum_adj is not null and file_date_cum_adj is not null and file_date_cum_adj != 0
        then dividend_per_share * shares_period_end_cum_adj / file_date_cum_adj end as dividend_per_share_adjusted,
    case when eps_ttm is not null and period_end_cum_adj is not null and file_date_cum_adj is not null and file_date_cum_adj != 0
        then eps_ttm * period_end_cum_adj / file_date_cum_adj end as eps_ttm_adjusted,
    case when div_timeline_ttm is not null and div_timeline_cum_adj is not null and file_date_cum_adj is not null and file_date_cum_adj != 0
        and not coalesce(div_yield_raw > 1, false)
        then div_timeline_ttm * div_timeline_cum_adj / file_date_cum_adj end as dividend_per_share_ttm_adjusted,
    case when div_timeline_ttm is not null and div_timeline_cum_adj is not null and file_date_cum_adj is not null and file_date_cum_adj != 0
        then case when coalesce(div_yield_raw > 1, false) then 'out_of_range' else div_timeline_basis end end as dividend_basis,
    case when div_timeline_ttm is not null and div_timeline_cum_adj is not null and file_date_cum_adj is not null and file_date_cum_adj != 0
        and not coalesce(div_yield_raw > 1, false)
        then div_timeline_period_end end as dividend_ttm_period_end,
    case when fc_value is not null and fc_cum_adj is not null and file_date_cum_adj is not null and file_date_cum_adj != 0
        then fc_value * fc_cum_adj / file_date_cum_adj end as forecast_dividend_per_share_adjusted,
    case when fc_value is not null and fc_cum_adj is not null and file_date_cum_adj is not null and file_date_cum_adj != 0
        then fc_period_end end as forecast_dividend_period_end,
    case when fc_value is null or (fc_cum_adj is not null and file_date_cum_adj is not null and file_date_cum_adj != 0)
        then fc_basis end as forecast_dividend_basis,
    case when bps_timeline_bps is not null and bps_timeline_bps != 0 and bps_timeline_cum_adj is not null and file_date_cum_adj is not null and file_date_cum_adj != 0
        then close / (bps_timeline_bps * bps_timeline_cum_adj / file_date_cum_adj) end as pbr,
    case when bps_timeline_bps is not null and bps_timeline_bps != 0 and bps_timeline_cum_adj is not null and file_date_cum_adj is not null and file_date_cum_adj != 0
        then bps_timeline_basis end as pbr_basis,
    case when bps_timeline_bps is not null and bps_timeline_bps != 0 and bps_timeline_cum_adj is not null and file_date_cum_adj is not null and file_date_cum_adj != 0
        then bps_timeline_period_end end as pbr_bps_period_end,
    case when eps_ttm is not null and eps_ttm != 0 and period_end_cum_adj is not null and file_date_cum_adj is not null and file_date_cum_adj != 0
        then close / (eps_ttm * period_end_cum_adj / file_date_cum_adj) end as per,
    case when shares_outstanding is not null and shares_period_end_cum_adj is not null and shares_period_end_cum_adj != 0 and file_date_cum_adj is not null
        then close * (shares_outstanding * file_date_cum_adj / shares_period_end_cum_adj) end as market_cap,
    case when sales_ttm is not null and sales_ttm != 0 and shares_outstanding is not null and shares_period_end_cum_adj is not null and shares_period_end_cum_adj != 0 and file_date_cum_adj is not null
        then (close * (shares_outstanding * file_date_cum_adj / shares_period_end_cum_adj)) / sales_ttm end as psr,
    case when eps_ttm is not null and close is not null and close != 0 and period_end_cum_adj is not null and file_date_cum_adj is not null and file_date_cum_adj != 0
        then (eps_ttm * period_end_cum_adj / file_date_cum_adj) / close end as earnings_yield,
    case when div_timeline_ttm is not null and close is not null and close != 0 and div_timeline_cum_adj is not null and file_date_cum_adj is not null and file_date_cum_adj != 0
        and not coalesce(div_yield_raw > 1, false)
        then (div_timeline_ttm * div_timeline_cum_adj / file_date_cum_adj) / close end as dividend_yield,
    case when fc_value is not null and close is not null and close != 0 and fc_cum_adj is not null and file_date_cum_adj is not null and file_date_cum_adj != 0
        then (fc_value * fc_cum_adj / file_date_cum_adj) / close end as forecast_dividend_yield,
    disc_period_end as disclosure_period_end,
    disc_fiscal_quarter as fiscal_quarter,
    -- その期が最初に反映される営業日。直前の取引日と可視な最新の期が違う日（銘柄の最初の日で
    -- 開示済みの期があれば、その日も true）。
    disc_period_end is not null
        and disc_period_end is distinct from lag(disc_period_end) over (partition by jpx_code order by file_date)
        as is_first_day_after_disclosure
from daily_y
