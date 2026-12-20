"""ir_disclosure_kessan_facts.py の単体テスト。

実機確認済み(2026-09-30、ir-disclosure-dlが保有する323件のkessan_tanshin PDF全件)の
テキストをフィクスチャとして使う。決算短信は上場規則に基づく法定開示文書であり、
テキスト自体はjpx_stq_facts.pyの実測座標値と同じ扱い(事実データ、PDFファイル自体は
コミットしない)。
"""

from __future__ import annotations

import ir_disclosure_kessan_facts as m

# --- classify_title ---------------------------------------------------------------------


def test_classify_title_correction() -> None:
    assert m.classify_title(
        "（訂正・数値データ訂正）「2026年６月期決算短信〔日本基準〕（連結）」の一部訂正について"
    ) == "correction"


def test_classify_title_supplementary() -> None:
    assert m.classify_title(
        "2027年１月期　第２四半期(中間期)決算短信〔日本基準〕(連結)　補足説明資料"
    ) == "supplementary"


def test_classify_title_review_notice() -> None:
    assert m.classify_title(
        "2027年３月期第１四半期決算短信〔日本基準〕（連結）（公認会計士等による期中レビューの完了）"
    ) == "review_notice"


def test_classify_title_schedule_notice_has_no_accounting_standard_bracket() -> None:
    # 実機確認(2026-09-30): 事務連絡系のタイトルは「〔日本基準〕」等の会計基準括弧を
    # 持たない。これが本体との機械的な判別点。
    assert m.classify_title(
        "2027年４月期第１四半期決算短信の開示が四半期末後45日を超えることに関するお知らせ"
    ) == "schedule_notice"
    assert m.classify_title(
        "2026年３月期決算短信の開示が期末後50日を超えたことに関するお知らせ"
    ) == "schedule_notice"


def test_classify_title_genuine() -> None:
    assert m.classify_title("2027年５月期第１四半期決算短信〔日本基準〕（連結）") == "genuine"
    assert m.classify_title("2026年10月期　第3四半期決算短信〔日本基準〕（非連結）") == "genuine"


# --- parse_period_type / parse_consolidation / parse_accounting_standard ----------------


def test_parse_period_type() -> None:
    assert m.parse_period_type("2027年５月期第１四半期決算短信〔日本基準〕（連結）") == "q1"
    assert m.parse_period_type("2027年１月期 第２四半期（中間期）決算短信〔日本基準〕(非連結)") == "q2_half"
    assert m.parse_period_type("2027年１月期　第２四半期（中間期）決算短信〔日本基準〕(連結)") == "q2_half"
    assert m.parse_period_type("2026年10月期 第3四半期決算短信〔日本基準〕（連結）") == "q3"
    assert m.parse_period_type("2026年8月期 決算短信〔日本基準〕（連結）") == "annual"


def test_parse_consolidation() -> None:
    assert m.parse_consolidation("2026年8月期 決算短信〔日本基準〕（連結）") == "consolidated"
    assert m.parse_consolidation("2026年７月期決算短信〔日本基準〕(非連結)") == "non_consolidated"


def test_parse_accounting_standard() -> None:
    assert m.parse_accounting_standard("2026年５月期  決算短信〔ＩＦＲＳ〕（連結）") == "ifrs"
    assert m.parse_accounting_standard("2026年8月期 決算短信〔日本基準〕（連結）") == "jgaap"


# --- parse_fiscal_year_end / compute_period_end -------------------------------------------


def test_parse_fiscal_year_end_western_year() -> None:
    assert m.parse_fiscal_year_end("2027年５月期第１四半期決算短信〔日本基準〕（連結）") == (2027, 5)


def test_parse_fiscal_year_end_half_width_year_full_width_month() -> None:
    # 実機確認(2026-09-30): 年が半角・月が全角の混在表記がある
    assert m.parse_fiscal_year_end("2026年５月期  決算短信〔ＩＦＲＳ〕（連結）") == (2026, 5)


def test_parse_fiscal_year_end_era_year() -> None:
    # 令和1年=2019年。令和8年10月期 -> 2026年10月
    assert m.parse_fiscal_year_end("令和８年10月期第３四半期決算短信〔日本基準〕(連結)") == (2026, 10)


def test_parse_fiscal_year_end_returns_none_for_irregular_fiscal_date() -> None:
    # 実機確認(2026-09-30、トーシンHD): 月末以外が期末日の変則決算は対象外
    assert m.parse_fiscal_year_end("2026年5月8日期 決算短信〔日本基準〕（連結）") is None


def test_compute_period_end_q1_counts_back_nine_months_from_fye() -> None:
    # 実機確認済み(2026-09-30、ニイタカ): 5月期Q1 = 2026年６月１日～2026年８月31日
    assert m.compute_period_end(2027, 5, "q1") == "2026-08-31"


def test_compute_period_end_q2_half_counts_back_six_months_from_fye() -> None:
    # 実機確認済み(2026-09-30、coly): 1月期中間期 = 2026年２月１日～2026年７月31日
    assert m.compute_period_end(2027, 1, "q2_half") == "2026-07-31"


def test_compute_period_end_annual_equals_fye_itself() -> None:
    # 実機確認済み(2026-09-30、クラウディアHD): 8月期本決算 = 2025年9月1日～2026年8月31日
    assert m.compute_period_end(2026, 8, "annual") == "2026-08-31"


def test_compute_period_end_handles_year_rollunder() -> None:
    # 1月期Q1: 期首は前年2月、Q1末は前年4月末
    assert m.compute_period_end(2027, 1, "q1") == "2026-04-30"


def test_compute_period_end_returns_none_for_unknown_period_type() -> None:
    assert m.compute_period_end(2027, 5, None) is None


# --- _normalize_number -------------------------------------------------------------------


def test_normalize_number_handles_comma_triangle_and_dash() -> None:
    assert m._normalize_number("6,334") == "6334"
    assert m._normalize_number("△1.2") == "-1.2"
    assert m._normalize_number("△124,710") == "-124710"
    assert m._normalize_number("－") is None
    assert m._normalize_number("―") is None
    assert m._normalize_number("71.00") == "71.00"


# --- run(): 四半期(連結・日本基準)、実機確認済みテキスト(ニイタカ、2026-09-30) -----------

_NIITAKA_Q1_TEXT = """\
１．2027年５月期第１四半期の連結業績（2026年６月１日～2026年８月31日）
（１）連結経営成績（累計） （％表示は、対前年同四半期増減率）
親会社株主に帰属する
売上高 営業利益 経常利益
四半期純利益
百万円 ％ 百万円 ％ 百万円 ％ 百万円 ％
2027年５月期第１四半期 6,334 5.5 585 0.5 608 △1.2 415 △0.8
2026年５月期第１四半期 6,006 4.8 582 36.6 616 40.0 419 41.3
（注）包括利益 2027年５月期第１四半期 467百万円 （△2.4％） 2026年５月期第１四半期 479百万円 （31.7％）
潜在株式調整後
１株当たり
１株当たり
四半期純利益
四半期純利益
円 銭 円 銭
2027年５月期第１四半期 71.00 －
2026年５月期第１四半期 70.99 －
（２）連結財政状態
総資産 純資産 自己資本比率
百万円 百万円 ％
2027年５月期第１四半期 23,181 16,219 70.0
2026年５月期 23,840 16,268 68.2
（参考）自己資本 2027年５月期第１四半期 16,219百万円 2026年５月期 16,268百万円
２．配当の状況
年間配当金
第１四半期末 第２四半期末 第３四半期末 期末 合計
円 銭 円 銭 円 銭 円 銭 円 銭
2026年５月期 － 38.00 － 39.00 77.00
2027年５月期 －
2027年５月期（予想） 42.00 － 42.00 84.00
（注）直近に公表されている配当予想からの修正の有無：無
３．2027年５月期の連結業績予想（2026年６月１日～2027年５月31日）
（％表示は、対前期増減率）
親会社株主に帰属 １株当たり
売上高 営業利益 経常利益
する当期純利益 当期純利益
百万円 ％ 百万円 ％ 百万円 ％ 百万円 ％ 円 銭
通期 27,500 11.7 1,800 △15.0 1,850 △16.6 1,285 △32.4 222.38
（注）直近に公表されている業績予想からの修正の有無：無"""


def test_run_niitaka_q1_consolidated_jgaap() -> None:
    row = m.run(
        _NIITAKA_Q1_TEXT, "docid001", "2027年５月期第１四半期決算短信〔日本基準〕（連結）",
        edinet_code="E12345", sec_code="43650",
    )
    assert row.extraction_status == "ok"
    assert row.edinet_code == "E12345"
    assert row.sec_code == "43650"
    assert row.period_end == "2026-08-31"
    assert row.period_type == "q1"
    assert row.consolidation == "consolidated"
    assert row.accounting_standard == "jgaap"
    assert row.fiscal_period_label == "2027年５月期第１四半期"
    assert row.sales == "6334"
    assert row.sales_prior == "6006"
    assert row.sales_yoy_pct == "5.5"
    assert row.operating_income == "585"
    assert row.ordinary_income == "608"
    assert row.ordinary_income_yoy_pct == "-1.2"
    assert row.net_income == "415"
    assert row.eps_actual == "71.00"
    assert row.eps_actual_prior == "70.99"
    assert row.eps_diluted_actual is None
    assert row.total_assets == "23181"
    assert row.net_assets == "16219"
    assert row.equity_ratio == "70.0"
    # 四半期の決算短信には1株当たり純資産が載らない
    assert row.bps_actual is None
    assert row.bps_actual_prior is None
    assert row.forecast_sales == "27500"
    assert row.forecast_operating_income == "1800"
    assert row.forecast_ordinary_income == "1850"
    assert row.forecast_net_income == "1285"
    assert row.forecast_eps == "222.38"
    # 四半期の予想対象は今期進行中の通期(タイトルと同じFYE)。実データ確認済み
    # （「３．2027年５月期の連結業績予想」、タイトルも「2027年５月期」）。
    assert row.forecast_period_end == "2027-05-31"


# --- run(): 本決算(連結・日本基準・CF含む)、実機確認済みテキスト(クラウディアHD) --------

_KURAUDIA_ANNUAL_TEXT = """\
１．2026年8月期の連結業績（2025年9月1日～2026年8月31日）
（１）連結経営成績 （％表示は対前期増減率）
親会社株主に帰属する
売上高 営業利益 経常利益
当期純利益
百万円 ％ 百万円 ％ 百万円 ％ 百万円 ％
2026年8月期 13,880 2.1 632 57.2 668 60.4 423 35.7
2025年8月期 13,591 2.8 402 17.7 416 7.4 312 62.2
１株当たり 潜在株式調整後 自己資本 総資産 売上高
当期純利益 １株当たり当期純利益 当期純利益率 経常利益率 営業利益率
円 銭 円 銭 ％ ％ ％
2026年8月期 46.84 － 10.2 5.2 4.6
2025年8月期 34.72 － 8.0 3.3 3.0
（２）連結財政状態
総資産 純資産 自己資本比率 １株当たり純資産
百万円 百万円 ％ 円 銭
2026年8月期 12,972 4,374 33.7 482.62
2025年8月期 12,625 3,967 31.4 440.28
（３）連結キャッシュ・フローの状況
営業活動による 投資活動による 財務活動による 現金及び現金同等物
キャッシュ・フロー キャッシュ・フロー キャッシュ・フロー 期末残高
百万円 百万円 百万円 百万円
2026年8月期 999 △391 △687 1,800
2025年8月期 859 △463 △193 1,860
２．配当の状況
年間配当金 配当金総額 配当性向 純資産配当率
第１四半期末 第２四半期末 第３四半期末 期末 合計 (合計) （連結） （連結）
円 銭 円 銭 円 銭 円 銭 円 銭 百万円 ％ ％
2025年8月期 － 5.00 － 5.00 10.00 90 28.8 2.3
2026年8月期 － 5.00 － 7.00 12.00 108 25.6 2.6
2027年8月期（予想） － 5.00 － 5.00 10.00 16.5
３．2027年8月期の連結業績予想（2026年9月1日～2027年8月31日）
（％表示は対前期増減率）
親会社株主に帰属する １株当たり
売上高 営業利益 経常利益
当期純利益 当期純利益
百万円 ％ 百万円 ％ 百万円 ％ 百万円 ％ 円 銭
通期 14,700 5.9 750 18.6 750 12.2 550 29.8 60.45"""


def test_run_kuraudia_annual_consolidated_jgaap_with_cf_and_combined_eps_header() -> None:
    row = m.run(_KURAUDIA_ANNUAL_TEXT, "docid002", "2026年8月期 決算短信〔日本基準〕（連結）")
    assert row.extraction_status == "ok"
    assert row.period_end == "2026-08-31"
    assert row.period_type == "annual"
    assert row.sales == "13880"
    assert row.operating_income == "632"
    assert row.net_income == "423"
    # EPS見出しが「１株当たり 潜在株式調整後 自己資本 総資産 売上高」のように
    # ROE等と結合した1行でも、先頭2トークンだけEPS実績・潜在株式調整後として拾う
    # (実機確認、2026-09-30、内田洋行で発見したのと同じ形式)。
    assert row.eps_actual == "46.84"
    assert row.eps_diluted_actual is None
    assert row.total_assets == "12972"
    # 通期は財政状態の表の4列目に「１株当たり純資産」が載る(#134)
    assert row.bps_actual == "482.62"
    assert row.bps_actual_prior == "440.28"
    assert row.cf_operating == "999"
    assert row.cf_investing == "-391"
    assert row.cf_financing == "-687"
    assert row.cf_cash_end == "1800"
    assert row.forecast_eps == "60.45"
    # 本決算の予想対象は次期の通期(FYE+1年)。実データ確認済み
    # （「３．2027年8月期の連結業績予想」、本体タイトルは「2026年8月期」）。
    assert row.forecast_period_end == "2027-08-31"


# --- run(): 半角の節番号(「1.」「(2)」等)を使う企業、実機確認済みテキスト(ハイレックス) -


_HALF_WIDTH_SECTION_TEXT = """\
1.2026年10月期第3四半期の連結業績（2025年11月1日～2026年7月31日）
(1)連結経営成績（累計） （％表示は、対前年同四半期増減率）
親会社株主に帰属する
売上高 営業利益 経常利益
四半期純利益
百万円 ％ 百万円 ％ 百万円 ％ 百万円 ％
2026年10月期第3四半期 320,556 40.8 3,882 23.1 8,032 36.9 40,842 －
2025年10月期第3四半期 227,679 △3.3 3,152 141.5 5,866 93.0 3,401 △13.5
潜在株式調整後
1株当たり
1株当たり
四半期純利益
四半期純利益
円 銭 円 銭
2026年10月期第3四半期 1,105.08 1,104.73
2025年10月期第3四半期 90.67 90.64
(2)連結財政状態
総資産 純資産 自己資本比率
百万円 百万円 ％
2026年10月期第3四半期 363,495 236,117 59.5
2025年10月期 276,997 191,692 63.2
2.配当の状況
年間配当金
第1四半期末 第2四半期末 第3四半期末 期末 合計
円 銭 円 銭 円 銭 円 銭 円 銭
2025年10月期 － 23.00 － 23.00 46.00
2026年10月期 － 53.50 －
2026年10月期（予想） 26.50 80.00
3.2026年10月期の連結業績予想（2025年11月１日～2026年10月31日）
（％表示は、対前期増減率）
親会社株主に帰属 1株当たり
売上高 営業利益 経常利益
する当期純利益 当期純利益
百万円 ％ 百万円 ％ 百万円 ％ 百万円 ％ 円 銭
通期 401,000 31.9 5,400 50.0 9,900 23.3 41,300 1.1 996.89"""


def test_run_handles_half_width_section_markers() -> None:
    # 実機確認(2026-09-30、株式会社ハイレックスコーポレーション): 節番号が
    # 全角(「１．」「（２）」)ではなく半角(「1.」「(2)」)の企業がある。
    row = m.run(
        _HALF_WIDTH_SECTION_TEXT, "docid003", "2026年10月期 第3四半期決算短信〔日本基準〕（連結）"
    )
    assert row.extraction_status == "ok"
    assert row.period_end == "2026-07-31"
    assert row.sales == "320556"
    assert row.operating_income == "3882"
    assert row.net_income == "40842"
    assert row.total_assets == "363495"
    assert row.eps_actual == "1105.08"
    assert row.forecast_eps == "996.89"


# --- run(): 元号年のデータ行は「令和」を省略した短縮形になる ------------------------------


def test_run_handles_era_year_abbreviated_in_data_rows() -> None:
    # 実機確認(2026-09-30、株式会社キタック): タイトルでは「令和８年10月期」でも、
    # 本文データ行では「令和」を省略した「８年10月期...」になる。
    text = """\
１．令和８年10月期第３四半期の連結業績（令和７年10月21日～令和８年７月20日）
（１）連結経営成績(累計) (％表示は、対前年同四半期増減率)
親会社株主に帰属
売上高 営業利益 経常利益
する四半期純利益
百万円 ％ 百万円 ％ 百万円 ％ 百万円 ％
８年10月期第３四半期 2,424 △4.9 158 △4.9 174 △7.3 141 △33.7
７年10月期第３四半期 2,549 9.5 166 △33.1 188 △33.4 213 11.2
潜在株式調整後
１株当たり
１株当たり
四半期純利益
四半期純利益
円 銭 円 銭
８年10月期第３四半期 25.34 ―
７年10月期第３四半期 38.20 ―
（２）連結財政状態
総資産 純資産 自己資本比率
百万円 百万円 ％
８年10月期第３四半期 6,074 3,691 60.8
７年10月期 6,354 3,532 55.6"""
    row = m.run(text, "docid004", "令和８年10月期第３四半期決算短信〔日本基準〕(連結)")
    assert row.extraction_status == "ok"
    assert row.period_end == "2026-07-31"
    assert row.sales == "2424"
    assert row.operating_income == "158"
    assert row.net_income == "141"
    assert row.total_assets == "6074"


# --- run(): IFRSの業績予想セクションは実績セクションと列数が異なる -----------------------


def test_run_ifrs_forecast_section_has_fewer_columns_than_actuals() -> None:
    # 実機確認(2026-09-30): IFRSの実績セクションは6列(当期利益・当期包括利益含む)だが
    # 業績予想セクションは4列(売上収益・営業利益・税引前利益・親会社の所有者に帰属する
    # 当期利益)のみ。実績用の列マッピングをそのまま使うとforecast_epsまでずれて
    # 取れなくなっていたバグの再現テスト。
    text = """\
１．2027年４月期第１四半期の連結業績（2026年５月１日～2026年７月31日）
（１）連結経営成績（累計） （％表示は、対前年同四半期増減率）
売上収益 営業利益 税引前利益 当期利益 親会社の所有者に帰属する当期利益 当期包括利益合計額
百万円 ％ 百万円 ％ 百万円 ％ 百万円 ％ 百万円 ％ 百万円 ％
2027年４月期第１四半期 12,000 3.0 900 5.0 850 4.0 600 2.0 580 1.5 590 1.6
2026年４月期第１四半期 11,650 2.0 857 3.0 817 3.0 588 1.0 571 1.0 581 1.0
基本的１株当たり四半期利益
円 銭
2027年４月期第１四半期 48.00
2026年４月期第１四半期 47.00
（２）連結財政状態
総資産 資本合計 親会社の所有者に帰属する持分 親会社所有者帰属持分比率 １株当たり親会社所有者帰属持分
百万円 百万円 百万円 ％ 円 銭
2027年４月期第１四半期 50,000 20,000 19,500 39.0 1,560.00
2026年４月期 48,000 19,000 18,500 38.5 1,480.00
２．配当の状況
年間配当金
第１四半期末 第２四半期末 第３四半期末 期末 合計
円 銭 円 銭 円 銭 円 銭 円 銭
2026年４月期 － － － 20.00 20.00
2027年４月期（予想） － 20.00 － 20.00 40.00
３．2027年４月期の連結業績予想（2026年５月１日～2027年４月30日）
(％表示は、対前期増減率)
売上収益 営業利益 税引前利益 親会社の所有者に帰属する当期利益 基本的１株当たり当期利益
百万円 ％ 百万円 ％ 百万円 ％ 百万円 ％ 円 銭
通期 51,000 0.8 3,000 △17.8 2,900 △19.8 1,900 △19.3 152.53"""
    row = m.run(text, "docid005", "2027年４月期第１四半期決算短信〔ＩＦＲＳ〕(連結)")
    assert row.extraction_status == "ok"
    assert row.period_end == "2026-07-31"
    assert row.accounting_standard == "ifrs"
    assert row.sales == "12000"
    assert row.operating_income == "900"
    assert row.income_before_tax == "850"
    assert row.net_income == "580"  # 親会社の所有者に帰属する当期利益(当期利益全体ではない)
    assert row.forecast_sales == "51000"
    assert row.forecast_operating_income == "3000"
    assert row.forecast_income_before_tax == "2900"
    assert row.forecast_net_income == "1900"
    assert row.forecast_eps == "152.53"


# --- run(): 業績予想行が「通 期」のように字間が空くレイアウト --------------------------


def test_run_handles_spaced_forecast_row_label() -> None:
    # 実機確認(2026-09-30、株式会社カラダノート): 「通期」ではなく「通 期」と
    # 字間が空くレイアウトがある。
    text = """\
１．2027年１月期の連結業績（2026年２月１日～2027年１月31日）
（１）連結経営成績 （％表示は対前期増減率）
親会社株主に帰属する
売上高 営業利益 経常利益
当期純利益
百万円 ％ 百万円 ％ 百万円 ％ 百万円 ％
2027年１月期 10,000 1.0 500 1.0 480 1.0 300 1.0
2026年１月期 9,900 1.0 495 1.0 475 1.0 297 1.0
１株当たり
当期純利益
円 銭
2027年１月期 30.00
2026年１月期 29.70
（２）連結財政状態
総資産 純資産 自己資本比率
百万円 百万円 ％
2027年１月期 20,000 8,000 40.0
2026年１月期 19,000 7,800 41.0
３．2028年１月期の連結業績予想（2027年２月１日～2028年１月31日）
(％表示は、対前期増減率)
親会社株主に帰
１株当たり当期
売上高 調整後EBITDA 営業利益 経常利益 属する当期純利
純利益
益
百万円 ％ 百万円 ％ 百万円 ％ 百万円 ％ 百万円 ％ 円 銭
通 期 1,500 41.6 400 70.5 350 59.9 307 56.6 277 8.1 41.43"""
    row = m.run(text, "docid006", "2027年１月期決算短信〔日本基準〕（連結）")
    assert row.extraction_status == "ok"
    assert row.period_end == "2027-01-31"
    # EPSは常に行末のトークンのため、列が標準(4メトリクス)より多い場合でも
    # forecast_epsだけは正しく取れる(個別の予想利益列は非標準フォーマットのため
    # ずれる可能性があることは許容する、既知の制約)。
    assert row.forecast_eps == "41.43"


# --- run(): 業績予想セクションが存在しない(会社が非開示を選んでいる) --------------------


def test_run_without_forecast_section_leaves_forecast_fields_none() -> None:
    text = """\
１．2026年５月期の連結業績（2025年６月１日～2026年５月31日）
（１）連結経営成績 （％表示は対前期増減率）
売上高 営業利益 経常利益 当期純利益
百万円 ％ 百万円 ％ 百万円 ％ 百万円 ％
2026年５月期 9,000 1.0 500 1.0 480 1.0 300 1.0
2025年５月期 8,900 1.0 495 1.0 475 1.0 297 1.0
１株当たり当期純利益
円 銭
2026年５月期 30.00
2025年５月期 29.70
（２）連結財政状態
総資産 純資産 自己資本比率
百万円 百万円 ％
2026年５月期 15,000 6,000 40.0
2025年５月期 14,500 5,800 40.0
通期業績予想につきましては、合理的な算定が困難であるため記載しておりません。"""
    row = m.run(text, "docid007", "2026年５月期決算短信〔日本基準〕（連結）")
    assert row.extraction_status == "ok"
    assert row.period_end == "2026-05-31"
    assert row.sales == "9000"
    assert row.forecast_eps is None
    assert row.forecast_sales is None


# --- run(): 本体以外のサブタイプはテーブル解析を試みず空のFactRowを返す ------------------


def test_run_correction_returns_empty_row_without_parsing() -> None:
    row = m.run(
        "本文は自由記述で財務数値テーブルを持たない", "docid008", "（訂正）「決算短信」の一部訂正について",
        edinet_code="E99999", sec_code="99990",
    )
    assert row.extraction_status == "correction"
    # 企業識別子は本体以外のサブタイプでも保持する(「このdocidは訂正として処理
    # 済み」等の存在確認に使えるようにするため)。
    assert row.edinet_code == "E99999"
    assert row.sec_code == "99990"
    assert row.period_end is None
    assert row.sales is None
    assert row.forecast_eps is None


# --- 配当表(#108) ---------------------------------------------------------------
# 実機確認(2026-11-12)のレイアウトに基づく。空欄セルは行から消え、「－」は残る。


def _div(text: str, period_type: str) -> dict[str, str | None]:
    return m.parse_dividend_table(text.strip().split("\n"), period_type)


def test_parse_dividend_table_q1_current_has_one_slot_and_forecast_right_aligned() -> None:
    out = _div(
        """
２．配当の状況
年間配当金
第１四半期末 第２四半期末 第３四半期末 期末 合計
円 銭 円 銭 円 銭 円 銭 円 銭
2026年５月期 － 38.00 － 39.00 77.00
2027年５月期 －
2027年５月期（予想） 42.00 － 42.00 84.00
（注）直近に公表されている配当予想からの修正の有無：無
３．2027年５月期の連結業績予想
""",
        "q1",
    )
    assert [out[f"dividend_prior_{s}"] for s in ("q1", "q2", "q3", "q4", "total")] == [
        "0", "38.00", "0", "39.00", "77.00",
    ]
    assert out["dividend_cur_q1"] == "0"
    assert "dividend_cur_q2" not in out
    # 予想はQ1が空欄(行から消える)ので右詰めでQ2〜合計に割り当てる
    assert "dividend_fcst_q1" not in out
    assert [out[f"dividend_fcst_{s}"] for s in ("q2", "q3", "q4", "total")] == [
        "42.00", "0", "42.00", "84.00",
    ]


def test_parse_dividend_table_annual_ignores_trailing_total_amount_and_payout_columns() -> None:
    out = _div(
        """
２．配当の状況
年間配当金 配当金総額 配当性向 純資産配当率
第１四半期末 第２四半期末 第３四半期末 期末 合計 (合計) （連結） （連結）
円 銭 円 銭 円 銭 円 銭 円 銭 百万円 ％ ％
2025年8月期 － 5.00 － 5.00 10.00 90 28.8 2.3
2026年8月期 － 5.00 － 7.00 12.00 108 25.6 2.6
2027年8月期（予想） － 5.00 － 5.00 10.00 16.5
３．2027年8月期の連結業績予想
""",
        "annual",
    )
    assert out["dividend_prior_total"] == "10.00"
    assert out["dividend_cur_q4"] == "7.00"
    assert out["dividend_cur_total"] == "12.00"
    assert [out[f"dividend_fcst_{s}"] for s in ("q1", "q2", "q3", "q4", "total")] == [
        "0", "5.00", "0", "5.00", "10.00",
    ]


def test_parse_dividend_table_q3_current_has_three_slots_and_forecast_two() -> None:
    out = _div(
        """
2.配当の状況
年間配当金
第1四半期末 第2四半期末 第3四半期末 期末 合計
円 銭 円 銭 円 銭 円 銭 円 銭
2025年10月期 － 23.00 － 23.00 46.00
2026年10月期 － 53.50 －
2026年10月期（予想） 26.50 80.00
3.2026年10月期の連結業績予想
""",
        "q3",
    )
    assert [out[f"dividend_cur_{s}"] for s in ("q1", "q2", "q3")] == ["0", "53.50", "0"]
    assert "dividend_cur_q4" not in out
    assert out["dividend_fcst_q4"] == "26.50"
    assert out["dividend_fcst_total"] == "80.00"
    assert "dividend_fcst_q3" not in out


def test_parse_dividend_table_full_five_slot_forecast_on_quarterly_filing() -> None:
    # IFRSのQ1の例: 予想行にQ1の「－」まで載り5個そろう
    out = _div(
        """
２．配当の状況
年間配当金
第１四半期末 第２四半期末 第３四半期末 期末 合計
2026年４月期 － － － 20.00 20.00
2027年４月期 －
2027年４月期（予想） － 20.00 － 20.00 40.00
３．2027年４月期の連結業績予想
""",
        "q1",
    )
    assert out["dividend_fcst_q1"] == "0"
    assert out["dividend_fcst_total"] == "40.00"
    assert out["dividend_prior_q2"] == "0"


def test_parse_dividend_table_heading_variants() -> None:
    for heading in ("２ 配当の状況", "２．配当", "３．配当の状況", "4. 配当の状況"):
        out = _div(
            f"""
{heading}
2025年３月期 － 10.00 － 10.00 20.00
2026年３月期 － 12.00 － 12.00 24.00
5．その他
""",
            "annual",
        )
        assert out["dividend_prior_total"] == "20.00", heading
        assert out["dividend_cur_total"] == "24.00", heading


def test_parse_dividend_table_skips_table_of_contents_line_and_uses_real_section() -> None:
    out = _div(
        """
２．配当の状況 ………………………………………… 3
２ 配当の状況
2025年３月期 － 10.00 － 10.00 20.00
2026年３月期 － 12.00 － 12.00 24.00
""",
        "annual",
    )
    assert out["dividend_cur_total"] == "24.00"


def test_parse_dividend_table_ignores_notes_and_breakdown_lines() -> None:
    out = _div(
        """
２．配当の状況
2025年８月期 － 5.00 － 5.00 10.00
2026年８月期 － 5.00 － 7.00 12.00
2027年８月期（予
想）の１株当たり期末配当金につきましては当該株式分割の影響を考慮した金額を記載し、１株当
2026年８月期期末配当の内訳 普通配当80円00銭
３．業績予想
""",
        "annual",
    )
    assert out["dividend_cur_total"] == "12.00"
    assert not any(k.startswith("dividend_fcst_") for k in out)


def test_parse_dividend_table_leaves_all_null_when_row_count_is_not_two_actual_rows() -> None:
    # 種類株などで実績行が3行以上ある会社は、どの行がどれか判定できないのでNULL
    out = _div(
        """
２．配当の状況
2025年３月期 － 10.00 － 10.00 20.00
2025年３月期 － 5.00 － 5.00 10.00
2026年３月期 － 12.00 － 12.00 24.00
""",
        "annual",
    )
    assert out == {}


def test_parse_dividend_table_without_section_returns_empty() -> None:
    assert _div("１．経営成績\n売上高 100", "annual") == {}


def test_parse_dividend_table_prior_row_total_matches_sum_of_slots() -> None:
    out = _div(
        """
２．配当の状況
2025年12月期 12.20 7.50 10.20 14.20 44.10
2026年12月期 5.00
""",
        "q1",
    )
    prior = [float(out[f"dividend_prior_{s}"] or 0) for s in ("q1", "q2", "q3", "q4")]
    assert abs(sum(prior) - float(out["dividend_prior_total"] or 0)) < 0.011


def test_run_extracts_dividend_columns() -> None:
    text = """
１．2027年５月期第１四半期の連結業績
2027年５月期第１四半期 6,334 5.5 585 0.5 600 0.4 400 0.3
２．配当の状況
年間配当金
2026年５月期 － 38.00 － 39.00 77.00
2027年５月期 －
2027年５月期（予想） 42.00 － 42.00 84.00
３．2027年５月期の連結業績予想
"""
    row = m.run(text, "d1", "2027年５月期第１四半期決算短信〔日本基準〕(連結)")
    assert row.dividend_prior_total == "77.00"
    assert row.dividend_cur_q1 == "0"
    assert row.dividend_fcst_total == "84.00"
    assert row.dividend_fcst_q1 is None


def test_run_without_dividend_table_leaves_dividend_fields_none() -> None:
    row = m.run("１．経営成績\n", "d2", "2027年５月期決算短信〔日本基準〕(連結)")
    assert all(getattr(row, c) is None for c in m.FACT_COLUMNS if c.startswith("dividend_"))


# --- 「年度」表記の会社(日本電信電話等、#108) -----------------------------------------


def test_parse_period_end_from_text_reads_end_date_of_range_in_heading() -> None:
    lines = ["2024年度 決算短信", "１．2024年度の連結業績（2024年４月１日～2025年３月31日）"]
    assert m.parse_period_end_from_text(lines) == "2025-03-31"
    assert m.parse_period_end_from_text(["1．2025年度第2四半期の連結業績（2025年4月1日～2025年9月30日）"]) == "2025-09-30"
    assert m.parse_period_end_from_text(["１．連結業績（2025年2月1日～2025年2月30日）"]) is None
    assert m.parse_period_end_from_text(["経営成績"]) is None


def test_run_handles_nendo_labels_for_dividend_and_period_end() -> None:
    text = """
１．2024年度の連結業績（2024年４月１日～2025年３月31日）
2024年度 13,720,000 2.6 1,800,000 3.0
２．配当の状況
年間配当金
第１四半期末 第２四半期末 第３四半期末 期末 合計
2023年度 － 2.50 － 2.50 5.00
2024年度 － 2.60 － 2.60 5.20
2025年度（予想） － 2.75 － 2.75 5.50
３．2025年度の連結業績予想
"""
    row = m.run(text, "n1", "2024年度 決算短信〔IFRS〕（連結）")
    assert row.period_end == "2025-03-31"
    assert row.period_type == "annual"
    assert row.dividend_prior_total == "5.00"
    assert row.dividend_cur_q4 == "2.60"
    assert row.dividend_cur_total == "5.20"
    assert row.dividend_fcst_total == "5.50"


# --- 配当表の行ラベルの書式のばらつき(ソニー・イオン等、2026-11-15) -------------------------


def test_parse_dividend_table_accepts_footnote_mark_on_period_label() -> None:
    # ソニーグループ(スピンオフの現物配当の注記)の形
    out = _div(
        """
２．配当の状況
年間配当金
第１四半期末 第２四半期末 第３四半期末 期末 合計
2026年３月期※ - 12.50 - 12.50 25.00
2027年３月期 - 17.50
2027年３月期（予想） - 17.50 35.00
（注）直近に公表されている配当予想からの修正の有無：無
３．2027年３月期の連結業績予想
""",
        "q2_half",
    )
    assert [out[f"dividend_prior_{s}"] for s in ("q1", "q2", "q3", "q4", "total")] == [
        "0", "12.50", "0", "12.50", "25.00",
    ]
    assert [out[f"dividend_cur_{s}"] for s in ("q1", "q2")] == ["0", "17.50"]
    assert out["dividend_fcst_total"] == "35.00"


def test_parse_dividend_table_accepts_numbered_footnote_mark_and_wide_dash() -> None:
    out = _div(
        """
２．配当の状況
2025年２月期※１ ― 20.00 ― 20.00 40.00
2026年２月期 ― 20.00 ― 25.00 45.00
2027年２月期（予想） ― 25.00 ― 25.00 50.00
３．業績予想
""",
        "annual",
    )
    assert out["dividend_prior_total"] == "40.00"
    assert out["dividend_cur_total"] == "45.00"
    assert out["dividend_fcst_total"] == "50.00"


def test_parse_dividend_table_accepts_reiwa_era_labels() -> None:
    out = _div(
        """
２．配当の状況
令和５年12月期 － 23.00 － 23.50 46.50
令和６年12月期 － 26.00 － 26.00 52.00
令和７年12月期（予想） － 27.00 － 27.00 54.00
３．業績予想
""",
        "annual",
    )
    assert out["dividend_prior_total"] == "46.50"
    assert out["dividend_cur_q2"] == "26.00"
    assert out["dividend_fcst_total"] == "54.00"


def test_parse_dividend_table_treats_box_drawing_dash_as_zero() -> None:
    out = _div(
        """
２．配当の状況
2025年１月期 ─ 15.00 ─ 30.00 45.00 239 16.7 4.8
2026年１月期 ─ 0.00 ─ 0.00 0.00 0 ─ ─
2027年１月期(予想) ─ 20.00 ─ 30.00 50.00 18.0
３．業績予想
""",
        "annual",
    )
    assert [out[f"dividend_prior_{s}"] for s in ("q1", "q2", "q3", "q4", "total")] == [
        "0", "15.00", "0", "30.00", "45.00",
    ]
    assert out["dividend_cur_q1"] == "0"
    assert out["dividend_fcst_q1"] == "0"


def test_normalize_number_treats_box_drawing_and_em_dash_as_missing() -> None:
    assert m._normalize_number("─") is None
    assert m._normalize_number("—") is None


def test_parse_dividend_table_accepts_footnote_mark_separated_by_space() -> None:
    # ソニーの第1四半期の形: 記号の前に空白が入る
    out = _div(
        """
２．配当の状況
年間配当金
第１四半期末 第２四半期末 第３四半期末 期末 合計
2026年３月期 ※ - 12.50 - 12.50 25.00
2027年３月期 -
2027年３月期（予想） 17.50 - 17.50 35.00
（注）直近に公表されている配当予想からの修正の有無：無
３．業績予想
""",
        "q1",
    )
    assert [out[f"dividend_prior_{s}"] for s in ("q1", "q2", "q3", "q4", "total")] == [
        "0", "12.50", "0", "12.50", "25.00",
    ]
    assert out["dividend_cur_q1"] == "0"
    assert out["dividend_fcst_total"] == "35.00"


def test_parse_dividend_table_accepts_spaced_numbered_mark_with_total_amount_columns() -> None:
    # ソニーの通期の形: 「期 ※1」、合計が「-」で配当金総額・配当性向が続く
    out = _div(
        """
２．配当の状況
年間配当金 配当金総額 配当性向 株主資本配当
第１四半期末 第２四半期末 第３四半期末 期末 合計 （合計） （連結） ※2 率（連結）
円 銭 円 銭 円 銭 円 銭 円 銭 百万円 ％ ％
2025年３月期 ※1 - 50.00 - 10.00 - 120,597 11.3 1.5
2026年３月期 - 12.50 - 12.50 25.00 148,560 14.5 1.8
2027年３月期（予想） - 17.50 - 17.50 35.00 -
（注）当社は、前述の本スピンオフの実行により、現物配当を行いましたが、含めていません。
３．業績予想
""",
        "annual",
    )
    assert out["dividend_prior_q2"] == "50.00"
    assert out["dividend_cur_total"] == "25.00"
    assert out["dividend_fcst_total"] == "35.00"


def test_parse_dividend_table_does_not_treat_footnote_text_line_as_a_row() -> None:
    # 「2026年３月期 ※ 当社は…」のような本文の注記は、数値の行ではないので読まない
    out = _div(
        """
２．配当の状況
2025年３月期 － 10.00 － 10.00 20.00
2026年３月期 － 12.00 － 12.00 24.00
2026年３月期 ※ 当社は2025年９月30日を基準日として現物配当を行いました。
３．業績予想
""",
        "annual",
    )
    assert out["dividend_cur_total"] == "24.00"


# --- 財政状態の表の列構成(#139): BPS・比率の位置は単位行で決める ------------------------

_KURAUDIA_FIN_BLOCK = """\
（２）連結財政状態
総資産 純資産 自己資本比率 １株当たり純資産
百万円 百万円 ％ 円 銭
2026年8月期 12,972 4,374 33.7 482.62
2025年8月期 12,625 3,967 31.4 440.28"""


def _run_with_financial_block(block: str) -> m.FactRow:
    assert _KURAUDIA_FIN_BLOCK in _KURAUDIA_ANNUAL_TEXT
    text = _KURAUDIA_ANNUAL_TEXT.replace(_KURAUDIA_FIN_BLOCK, block)
    return m.run(text, "docid-fin", "2026年8月期 決算短信〔日本基準〕（連結）")


def test_financial_table_ifrs_five_columns_takes_bps_from_last_yen_column() -> None:
    # KDDI(IFRS): 資産合計・資本合計・親会社持分・持分比率(％)・1株当たり持分の5列。
    # 4列目は比率で、BPSは5列目(従来は4列目を取り、PBRが桁違いになった)。
    row = _run_with_financial_block("""\
（２）連結財政状態
親会社の所有者に 親会社所有者 １株当たり親会社
資産合計 資本合計
帰属する持分 帰属持分比率 所有者帰属持分
百万円 百万円 百万円 ％ 円 銭
2026年８月期 16,876,219 5,650,572 5,128,072 30.4 1,288.96
2025年８月期 14,146,060 5,797,226 5,253,362 37.1 1,261.46""")
    assert row.total_assets == "16876219"
    assert row.net_assets == "5650572"
    assert row.equity_ratio == "30.4"
    assert row.bps_actual == "1288.96"
    assert row.net_assets_prior == "5797226"
    assert row.equity_ratio_prior == "37.1"
    assert row.bps_actual_prior == "1261.46"


def test_financial_table_ifrs_without_bps_leaves_bps_none() -> None:
    # BPS列が無い表(単位行に「円」が無い)。最後の値(比率)をBPSと誤読しない。
    row = _run_with_financial_block("""\
（２）連結財政状態
親会社の所有者に 親会社所有者
資産合計 資本合計
帰属する持分 帰属持分比率
百万円 百万円 百万円 ％
2026年８月期 19,197 7,290 7,248 37.8
2025年８月期 17,780 5,033 4,995 28.1""")
    assert row.net_assets == "7290"
    assert row.equity_ratio == "37.8"
    assert row.bps_actual is None
    assert row.bps_actual_prior is None


def test_financial_table_yen_and_sen_split_into_two_tokens() -> None:
    # 「1,287 25」のように円と銭が別トークンの値は1287.25に結合する
    row = _run_with_financial_block("""\
（２）連結財政状態
総資産 純資産 自己資本比率 １株当たり純資産
百万円 百万円 ％ 円 銭
2026年８月期 133,464 97,422 72.7 1,287 25
2025年８月期 135,427 98,878 72.7 1,168 69""")
    assert row.equity_ratio == "72.7"
    assert row.bps_actual == "1287.25"
    assert row.bps_actual_prior == "1168.69"


def test_financial_table_extra_ratio_column_after_bps() -> None:
    # 自己資本規制比率の列が後ろに付く表(証券会社など)。BPSは最後ではなく4列目
    row = _run_with_financial_block("""\
（２）財政状態
総資産 純資産 自己資本比率 １株当たり純資産 自己資本規制比率
百万円 百万円 ％ 円銭 ％
2026年８月期 74,033 42,827 57.8 662.64 686.0
2025年８月期 61,564 39,024 63.4 603.83 695.7""")
    assert row.equity_ratio == "57.8"
    assert row.bps_actual == "662.64"
    assert row.bps_actual_prior == "603.83"


def test_financial_table_without_unit_row_falls_back_to_four_column_bps() -> None:
    # 単位行が見つからない表は従来どおり(見出しに「1株当たり」があり4列のときだけ4列目)
    row = _run_with_financial_block("""\
（２）連結財政状態
総資産 純資産 自己資本比率 １株当たり純資産
2026年８月期 12,972 4,374 33.7 482.62
2025年８月期 12,625 3,967 31.4 440.28""")
    assert row.equity_ratio == "33.7"
    assert row.bps_actual == "482.62"


def test_parse_dividend_table_q1_current_row_with_label_only() -> None:
    out = _div(
        """２．配当の状況
2024年３月期 ― 0.00 ― 10.57 10.57
2025年３月期
2025年３月期(予想) 0.00 ― 10.57 10.57""",
        "q1",
    )
    assert out["dividend_prior_total"] == "10.57"
    assert out["dividend_fcst_total"] == "10.57"
    assert out.get("dividend_cur_q1") is None


def test_parse_dividend_table_numbers_and_forecast_mark_on_separate_lines() -> None:
    out = _div(
        """２．配当の状況
2023年3月期 - 0.00 - 15.00 15.00 451 26.3 7.6
2024年3月期
- 7.00 - 13.00 20.00 604 27.4 7.1
（予想）
2025年3月期
- 9.00 - 9.00 18.00 22.6
（予想）
（注）2024年3月期期末配当金の内訳：普通配当7円00銭 特別配当6円00銭""",
        "annual",
    )
    assert out["dividend_prior_total"] == "15.00"
    assert out["dividend_cur_total"] == "20.00"
    assert out["dividend_fcst_total"] == "18.00"


def test_parse_dividend_table_spaced_year_digits() -> None:
    out = _div(
        """２．配当の状況
2 0 2 3年３月期 － 0.00 － 10.00 10.00 361 33.1 6.4
2 0 2 4年３月期 － 0.00 － 13.50 13.50 485 32.9 7.8
2 0 2 5年３月期
－ 0.00 － 16.50 16.50 33.5
（ 予 想 ）""",
        "annual",
    )
    # 年の数字を詰めれば前期・当期は読める(予想の行は分かれたままなので対象外)。
    assert out["dividend_prior_total"] == "10.00"
    assert out["dividend_cur_total"] == "13.50"


def test_parse_dividend_table_split_rows_skips_unsafe_layouts() -> None:
    foreign = """２．配当の状況
米ドル 米ドル 米ドル
2024年３月期 0.09 0.15 0.24
2025年３月期
2025年３月期(予想) 0.10 0.15 0.25"""
    gap_year = """２．配当の状況
2024年３月期 - 0.00 - 27.00 27.00
2026年３月期"""
    assert _div(foreign, "q1") == {}
    assert _div(gap_year, "q1") == {}


def test_parse_dividend_table_split_rows_rejects_yen_sen_columns() -> None:
    out = _div(
        """２．配当の状況
2023年3月期 ― ― ― 15 00 15 00 48 23.2 1.1
2024年3月期 ― ― ― 18 00 18 00 58 28.4 1.2
2025年3月期 ― ― ― 18 00 18 00
（予想）""",
        "annual",
    )
    assert out == {}


# --- 配当表の見出し・表記の変種(#165、F・Bの一部) ----------------------------------


def test_parse_dividend_table_heading_with_forecast_suffix() -> None:
    out = _div(
        """２．配当の状況及び予想
年間配当金
第1四半期末 第2四半期末 第3四半期末 期末 合計
円銭 円銭 円銭 円銭 円銭
2024年3月期 － 11.50 － 11.50 23.00
2025年3月期 － 12.00 －
2025年3月期(予想) 12.00 24.00
３．2025年3月期の連結業績予想""",
        "q3",
    )
    assert out["dividend_prior_total"] == "23.00"
    assert out["dividend_cur_q2"] == "12.00"
    assert out["dividend_fcst_total"] == "24.00"


def test_parse_dividend_table_heading_with_duplicated_characters() -> None:
    out = _div(
        """２．配当の状配当の状配当の状配当の状況
年 間 配 当 金
第１四半期末第２四半期末第３四半期末 期末 合計
円 銭 円 銭 円 銭 円 銭 円 銭
2024年３月期 － 80.00 － 84.00 164.00
2025年３月期 － 88.00
2025年３月期(予想) － 89.00 177.00
３．2025年３月期の連結業績予想""",
        "q2_half",
    )
    assert out["dividend_prior_total"] == "164.00"
    assert out["dividend_cur_q2"] == "88.00"
    assert out["dividend_fcst_total"] == "177.00"


def test_parse_dividend_table_planned_label_is_current_year_actual() -> None:
    out = _div(
        """２．配当の状況
年間配当金
第１四半期末第２四半期末第３四半期末 期末 合計
円銭 円銭 円銭 円銭 円銭
2023年３月期 － 20.00 － 25.00 45.00
2024年３月期(予定) － 25.00 － 25.00 50.00
2025年３月期(予想) － 40.00 － 40.00 80.00
（注）2024年３月期の期末配当は予定であり、確定後お知らせいたします。""",
        "annual",
    )
    assert out["dividend_cur_total"] == "50.00"
    assert out["dividend_fcst_total"] == "80.00"


def test_parse_dividend_table_note_mark_before_number_is_removed_only_in_actual_rows() -> None:
    out = _div(
        """２．配当の状況
年間配当金
第1四半期末 第2四半期末 第3四半期末 期末 合計
円 円 円 円 円
2025年3月期 － 21.00 － 22.00 43.00
2026年3月期 － 23.00 － (注1) 27.00 50.00
2027年3月期(予想) － 28.00 － (注2) － －
(注1) 期末配当は取締役会において確定します。""",
        "annual",
    )
    assert out["dividend_cur_q4"] == "27.00"
    assert out["dividend_cur_total"] == "50.00"
    # 予想の行の「(注2) －」は未定の意味で、無配の0にしない(行を解釈しない)
    assert not any(k.startswith("dividend_fcst") for k in out)


def test_parse_dividend_table_unicode_hyphen_is_zero() -> None:
    out = _div(
        """２．配当の状況
年間配当金
第1四半期末 第2四半期末 第3四半期末 期末 合計
円 銭 円 銭 円 銭 円 銭 円 銭
2023年12月期 ‐ 0.00 ‐ 0.00 0.00
2024年12月期 ‐ 0.00
2024年12月期(予想) ‐ 0.00 0.00""",
        "q2_half",
    )
    assert out["dividend_prior_q1"] == "0"
    assert out["dividend_cur_q2"] == "0.00"
    assert out["dividend_fcst_total"] == "0.00"


def test_run_cf_is_read_when_dividend_table_precedes_cf_narrative() -> None:
    # IFRSの会社は1ページ目に配当表、後ろの説明にCFの表を置く。配当の見出しがCFより前にあっても、
    # CFの範囲を配当の見出しで切って空にしない(#183で見出しが拾えるようになった副作用の回帰)。
    text = (
        "２０２５年３月期 第１四半期決算短信〔ＩＦＲＳ〕（連結）\n"
        "１．2025年３月期第１四半期の連結業績（2024年４月１日～2024年６月30日）\n"
        "（１）連結経営成績（累計） （％表示は対前年同四半期増減率）\n"
        "売上高 営業利益 税引前利益\n"
        "百万円 ％ 百万円 ％ 百万円 ％\n"
        "2025年３月期第１四半期 100,000 5.0 10,000 6.0 11,000 7.0\n"
        "２．配当の状配当の状配当の状配当の状配当の状況\n"
        "年間配当金\n"
        "第１四半期末 第２四半期末 第３四半期末 期末 合計\n"
        "円 銭 円 銭 円 銭 円 銭 円 銭\n"
        "2024年３月期 － 10.00 － 10.00 20.00\n"
        "2025年３月期 －\n"
        "2025年３月期（予想） 10.00 － 10.00 20.00\n"
        "３．2025年３月期の連結業績予想（2024年４月１日～2025年３月31日）\n"
        "通期 400,000 3.0 40,000 4.0 44,000 5.0\n"
        "（キャッシュ・フローの状況）\n"
        "営業活動による 投資活動による 財務活動による 現金及び現金同等物\n"
        "( 累 計 期 間 )\n"
        "キャッシュ・フロー キャッシュ・フロー キャッシュ・フロー 四半期末残高\n"
        "百万円 百万円 百万円 百万円\n"
        "2025年３月期第１四半期 30,402 △4,254 △48,348 163,195\n"
        "2024年３月期第１四半期 16,997 △3,193 △27,798 195,275\n"
    )
    row = m.run(text, "docid-cf", "2025年３月期 第１四半期決算短信〔ＩＦＲＳ〕（連結）")
    assert row.cf_operating == "30402"
    assert row.cf_investing == "-4254"
    assert row.cf_financing == "-48348"
    assert row.cf_cash_end == "163195"


def test_run_cf_narrative_is_not_read_from_later_period_rows_when_dividend_precedes() -> None:
    # CFが文章だけの会社（表が無い）で、配当表が先にあるとき、ずっと後ろの財務諸表の期間行を
    # CFとして拾わない。
    text = (
        "２０２５年３月期 第２四半期決算短信〔日本基準〕（連結）\n"
        "１．2025年３月期第２四半期の連結業績（2024年４月１日～2024年９月30日）\n"
        "（１）連結経営成績（累計） （％表示は対前年同四半期増減率）\n"
        "売上高 営業利益 経常利益\n"
        "百万円 ％ 百万円 ％ 百万円 ％\n"
        "2025年３月期第２四半期 100,000 5.0 10,000 6.0 11,000 7.0\n"
        "２．配当の状況\n"
        "年間配当金\n"
        "第１四半期末 第２四半期末 第３四半期末 期末 合計\n"
        "円 銭 円 銭 円 銭 円 銭 円 銭\n"
        "2024年３月期 － 10.00 － 10.00 20.00\n"
        "2025年３月期 － 10.00\n"
        "2025年３月期（予想） － 10.00 20.00\n"
        "３．2025年３月期の連結業績予想（2024年４月１日～2025年３月31日）\n"
        "通期 400,000 3.0 40,000 4.0 44,000 5.0\n"
        "（３）キャッシュ・フローの状況\n"
        "営業活動の結果得られた資金は9,116百万円となりました。\n"
        "投資活動の結果支出した資金は1,897百万円となりました。\n"
        "財務活動の結果支出した資金は7,925百万円となりました。\n"
        "（４）連結業績予想などの将来予測情報に関する説明\n"
        "変更ありません。\n"
        "あああ\n"
        "いいい\n"
        "ううう\n"
        "ええええ\n"
        "おおおお\n"
        "2025年３月期第２四半期 4,764 △1,349 △1,784 13,720\n"
    )
    row = m.run(text, "docid-cf2", "2025年３月期 第２四半期決算短信〔日本基準〕（連結）")
    assert row.cf_operating is None
    assert row.cf_cash_end is None


_THREE_COL = """２．配当の状況
年間配当金
中間期末 期末 合計
円 銭 円 銭 円 銭
{rows}
（注）直近に公表されている配当予想からの修正の有無：無
３．2027年３月期の業績予想""".format


def test_parse_dividend_table_three_columns_forecast_undecided_stays_null() -> None:
    # 「中間期末 期末 合計」の3列の表。第1・第3四半期末は配当しないので0、予想が「－ －」(未定)は入れない。
    lines = _THREE_COL(rows="2026年３月期 － 1.00 1.00\n2027年３月期 －\n2027年３月期（予想） － －").split("\n")
    out = m.parse_dividend_table(lines, "q2_half")
    assert out["dividend_prior_q1"] == "0"
    assert out["dividend_prior_q2"] == "0"
    assert out["dividend_prior_q3"] == "0"
    assert out["dividend_prior_q4"] == "1.00"
    assert out["dividend_prior_total"] == "1.00"
    assert out["dividend_cur_q1"] == "0"
    assert out["dividend_cur_q2"] == "0"
    assert "dividend_cur_total" not in out
    assert not any(k.startswith("dividend_fcst") for k in out)


def test_parse_dividend_table_three_columns_annual_with_forecast() -> None:
    rows = "2025年３月期 5.00 6.00 11.00\n2026年３月期 5.00 7.00 12.00\n2027年３月期（予想） 6.00 7.00 13.00"
    out = m.parse_dividend_table(_THREE_COL(rows=rows).split("\n"), "annual")
    assert (out["dividend_cur_q2"], out["dividend_cur_q4"], out["dividend_cur_total"]) == ("5.00", "7.00", "12.00")
    assert out["dividend_cur_q1"] == "0" and out["dividend_cur_q3"] == "0"
    assert (out["dividend_fcst_q2"], out["dividend_fcst_q4"], out["dividend_fcst_total"]) == ("6.00", "7.00", "13.00")


def test_parse_dividend_table_three_columns_total_mismatch_is_skipped() -> None:
    rows = "2025年３月期 5.00 6.00 99.00\n2026年３月期 5.00 7.00 12.00\n2027年３月期（予想） 6.00 7.00 13.00"
    assert m.parse_dividend_table(_THREE_COL(rows=rows).split("\n"), "annual") == {}


def test_parse_period_type_interim_settlement_title() -> None:
    # 「中間期」でなく「中間決算短信」と書く会社(#165)。四半期の語が無くても通期にしない。
    assert m.parse_period_type("2027年３月期 中間決算短信〔日本基準〕（非連結）") == "q2_half"
    assert m.parse_period_type("2026年３月期 決算短信〔日本基準〕（連結）") == "annual"



# --- 合計が「－」・配当性向の列・7列の表(2026-12-20、#165) ---------------------------


def test_parse_dividend_table_dash_total_with_split_is_null_not_zero() -> None:
    # 期中の株式分割で中間(分割前)と期末(分割後)を足せず、合計が「－」
    out = _div("""
２．配当の状況
2026年３月期 － 95.00 － 105.00 200.00
2027年３月期 － 110.00
2027年３月期(予想) － 22.00 －
""", "q2_half")
    assert out["dividend_fcst_q4"] == "22.00"
    assert out["dividend_fcst_total"] is None
    assert out["dividend_prior_total"] == "200.00"


def test_parse_dividend_table_undetermined_rest_after_paid_interim_is_null() -> None:
    out = _div("""
２．配当の状況
2026年３月期 － 10.00 － 10.00 20.00
2027年３月期 － 10.00
2027年３月期(予想) － － －
""", "q2_half")
    assert out["dividend_fcst_total"] is None


def test_parse_dividend_table_no_dividend_stays_zero() -> None:
    out = _div("""
２．配当の状況
2026年３月期 － 0.00 － 0.00 0.00
2027年３月期 － 0.00
2027年３月期(予想) － 0.00 0.00
""", "q2_half")
    assert out["dividend_prior_total"] == "0.00"
    assert out["dividend_fcst_total"] == "0.00"


def test_parse_dividend_table_payout_ratio_column_on_half_year_filing() -> None:
    # 加賀電子(8154)の2027年3月期中間: 合計の右の配当性向26.8が年間配当に入っていた
    out = _div("""
２．配当の状況
2026年３月期 － 60.00 － 80.00 140.00 22.3
2027年３月期 － 80.00
2027年３月期（予想） － 100.00 180.00 26.8
""", "q2_half")
    assert [out.get(f"dividend_fcst_{s}") for s in ("q2", "q3", "q4", "total")] == [None, "0", "100.00", "180.00"]


def test_parse_dividend_table_payout_ratio_column_on_q1_filing() -> None:
    out = _div("""
２．配当の状況
2026年３月期 － 60.00 － 80.00 140.00 22.3
2027年３月期 －
2027年３月期（予想） 70.00 － 70.00 140.00 30.3
""", "q1")
    assert out["dividend_fcst_total"] == "140.00"
    assert out["dividend_fcst_q2"] == "70.00"
    assert "dividend_fcst_q1" not in out


def test_parse_dividend_table_seven_columns_after_fiscal_year_change() -> None:
    # 9628(17か月の期の後)・2301(次が17か月の期)。12か月でない期の行は年間配当として扱わない
    header = "２．配当の状況\n第１四半期末第２四半期末第３四半期末第４四半期末第５四半期末 期末 合計\n"
    out = _div(header + """2025年３月期 － 12.00 － － － 25.00 37.00 766 16.0 2.2
2026年８月期 － － 28.50 － － 28.50 57.00 1,268 27.3 3.1
2027年８月期（予想） － 20.50 － － － 20.50 41.00 58.4
""", "annual")
    assert (out["dividend_prior_total"], out["dividend_fcst_q4"], out["dividend_fcst_total"]) == ("37.00", "20.50", "41.00")
    assert "dividend_cur_total" not in out
    out = _div(header + """2025年10月期 - 33.00 - - - 34.00 67.00 898 47.9 6.1
2026年10月期 - 37.00 - - - 38.00 75.00 992 50.1 6.6
2028年３月期（予想） - 40.00 - - - 80.00 120.00 71.1
""", "annual")
    assert out["dividend_cur_total"] == "75.00"
    assert "dividend_fcst_total" not in out
