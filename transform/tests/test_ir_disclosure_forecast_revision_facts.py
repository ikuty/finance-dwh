"""ir_disclosure_forecast_revision_facts.py の単体テスト。表の形は実際の開示(2026-08〜12)に倣う。"""

from __future__ import annotations

import pytest

import ir_disclosure_forecast_revision_facts as m

TITLE = "業績予想及び配当予想の修正に関するお知らせ"
BODY = "2027年3月期の業績予想を修正いたします。" * 8


def parse(table: str, title: str = TITLE, disclosed: str = "2026-11-10") -> tuple[str, str | None, str | None, str | None]:
    return m.parse(BODY + "\n２．配当予想の修正\n年間配当金\n" + table.strip(), title, disclosed)


def test_interim_only_in_actual_row_is_filled_for_the_check() -> None:
    status, reason, period, value = parse("""
第2四半期末 期 末 合 計
前 回 予 想 45 円00 銭 45 円00 銭 90 円00 銭
今 回 修 正 予 想 － 47 円00 銭 92 円00 銭
当 期 実 績 45 円00 銭
前 期 実 績
38 円00 銭 42 円00 銭 80 円00 銭
（2026年3月期）
""")
    assert (status, reason, period, value) == ("ok", None, "2027-03-31", "92.00")


def test_values_on_the_line_above_label_with_breakdown() -> None:
    assert parse("""
第２四半期末 期 末 合 計
前回発表予想 11 円00 銭 22 円00 銭
19 円00 銭 30 円00 銭
今回発表予想 （普通配当14 円00 銭） （普通配当25 円00 銭）
（特別配当５円00 銭） （特別配当５円00 銭）
当 期 実 績 11 円00 銭
前 期 実 績
９円00 銭 12 円00 銭 21 円00 銭
（2026年３月期）
""")[3] == "30.00"


def test_breakdown_continuing_over_lines_is_not_taken_as_total() -> None:
    # 「30.00 円）」は内訳の続き。合計は40.00で、30.00を採ってはいけない。
    status, _, _, value = parse("""
第１四半期末 中間期末 第３四半期末 期末 合計
40.00 40.00
（内 普通配当 （内 普通配当
今回修正予想 - - - 30.00 円） 30.00 円）
当期実績 - 0.00 -
""")
    assert (status, value) != ("ok", "30.00")


@pytest.mark.parametrize(
    ("row", "actual", "expected"),
    [
        ("今回修正予想 44 円 88 円", "当期実績 44 円 － －", "88.00"),  # 「44 88」を44.88と読まない
        ("今回修正予想 70 00 140 00", "当期実績 70 00", "140.00"),  # 円と銭が別の列
        ("今回修正予想 42円00銭 84円00銭 40.1％", "当期実績 42円00銭", "84.00"),  # 配当性向の列
        ("今回修正予想 ― ５８．００ ５８．００", "当期実績 ０．００", "58.00"),
    ],
)
def test_number_formats(row: str, actual: str, expected: str) -> None:
    assert parse(f"第２四半期末 期末 合計\n{row}\n{actual}\n")[3] == expected


@pytest.mark.parametrize("header", ["第２四半期末 期末 年間", "中間配当 期末配当 年間配当", "第2四半期末 期 末 通 期"])
def test_header_variants(header: str) -> None:
    assert parse(f"{header}\n今回修正予想 65.00 55.00 120.00\n")[3] == "120.00"


def test_zero_width_spaces_are_removed() -> None:
    assert parse("第２四半期末\u200b \u200b期末 合計\n\u200b今回予想\u200b － 160.00\u200b 160.00\n当期実績 0\n")[3] == "160.00"


def test_undetermined_total() -> None:
    assert parse("第2四半期末 期末 合計\n今回修正予想 10.00 未定 未定\n")[0] == "undetermined"


@pytest.mark.parametrize(
    "rows",
    [
        "今回修正予想 110.00 22.00 －",  # 期中の分割で合計が「-」
        "今回修正予想 40.00 50.00 100.00",  # 検算が合わない
        "今回修正予想 19.00 19.00\n当期実績 19.00",  # 期末19・合計19か、中間19・期末19か決められない
    ],
)
def test_unreadable_rows_have_no_value(rows: str) -> None:
    status, reason, _, value = parse(f"第2四半期末 期末 合計\n{rows}\n")
    assert status == "unknown"
    assert reason
    assert value is None


def test_tables_with_different_values_are_unknown() -> None:
    one = "第2四半期末 期末 合計\n今回修正予想 10.00 {} {}\n（注）普通株式\n"
    assert parse(one.format("20.00", "30.00") + one.format("25.00", "35.00"))[0] == "unknown"


def test_statuses_without_dividend_revision() -> None:
    assert m.parse(BODY, "業績予想の修正に関するお知らせ", "2026-11-10")[0] == "no_dividend"
    assert m.parse(BODY, "業績予想の修正及び配当予想の据え置きに関するお知らせ", "2026-11-10")[0] == "no_dividend"
    assert m.parse(BODY, TITLE, "2026-11-10")[0] == "unknown"
    assert m.parse("", TITLE, "2026-11-10")[:2] == ("unknown", "テキストの無いPDF(画像)")
    assert parse("第2四半期末 期末 合計\n今回修正予想 1 1 2", "（訂正）" + TITLE)[0] == "correction"
    assert parse("第2四半期末 期末 合計\n今回修正予想 1 1 2", "連結子会社の業績予想及び配当予想の修正")[0] == "subsidiary"


def test_period_from_prior_year_row_title_and_conflict() -> None:
    def period(title: str, context: str, disclosed: str) -> tuple[tuple[int, int] | None, str]:
        return m.resolve_forecast_period(title, context, "", disclosed)

    # 期が終わった後、決算短信の前に出た修正は、終わった期のもの
    assert period(TITLE, "前期実績(2025年8月期)", "2026-10-09")[0] == (2026, 8)
    assert period("2027年３月期 配当予想の修正", "", "2026-11-10")[0] == (2027, 3)
    assert period("2026年12月期 配当予想の修正", "前期実績(2026年3月期)", "2026-11-10")[0] is None
    assert period(TITLE, "", "2026-11-10")[0] is None


def test_run_copies_metadata() -> None:
    row = m.run("", "doc1", {
        "jpx_title": "業績予想の修正に関するお知らせ", "edinet_code": "E1", "sec_code": "13010",
        "company_name": "テスト", "tdnet_event_date": "2026-11-10", "tdnet_kj_time": "15:30:00",
    })
    assert (row.docid, row.sec_code, row.disclosed_date, row.status) == ("doc1", "13010", "2026-11-10", "no_dividend")
    assert row.dividend_forecast_annual is None


@pytest.mark.parametrize(
    ("meta", "file_date", "expected"),
    [
        ({"tdnet_event_date": "2026-11-10", "jpx_disclosure_date": "2026/11/11"}, "2026-11-12", "2026-11-10"),
        ({"tdnet_event_date": None, "jpx_disclosure_date": "2026/11/11"}, "2026-11-12", "2026-11-11"),
        ({}, "2026-11-12", "2026-11-12"),
        ({"tdnet_event_date": ""}, None, ""),
    ],
)
def test_disclosed_date_falls_back_to_jpx_date_then_directory(
    meta: dict[str, str], file_date: str | None, expected: str
) -> None:
    assert m.disclosed_date_of(meta, file_date) == expected


def test_empty_disclosed_date_gives_unknown_instead_of_error() -> None:
    # 2026-12-23: 開示日が空で int('') の ValueError になり、日次の変換が止まった
    assert m.resolve_forecast_period(TITLE, "", "", "") == (None, "開示日が分からない")
    status, reason, period, value = parse("""
第2四半期末 期 末 合 計
今 回 修 正 予 想 － 47 円00 銭 92 円00 銭
当 期 実 績 45 円00 銭
""", disclosed="")
    assert (status, reason, period, value) == ("unknown", "開示日が分からない", None, None)


# --- 内訳つきの表(2026-12-24)。取り直した書類(2026-12-22)で、合計ではなく内訳の値を読んでいた ---


def test_breakdown_values_on_current_row_are_not_the_total() -> None:
    # 4623: 今回の行の値は「(普通配当)」の内訳。合計(40.00 70.00)は1行上にある
    assert parse("""
第２四半期末 期末 合計
前回配当予想
－ 30 円00 銭 60 円00 銭
（2026年５月13日発表）
40 円00 銭 70 円00 銭
今回配当予想 － （普通配当）30 円00 銭 （普通配当）60 円00 銭
（記念配当）10 円00 銭 （記念配当）10 円00 銭
当期実績 30 円00 銭 － －
前期実績
30 円00 銭 30 円00 銭 60 円00 銭
（2026年３月期）
""")[3] == "70.00"


def test_breakdown_rows_with_total_in_parentheses() -> None:
    # 5929: 普通配当・記念配当の行の下に「(計 96.00)」と合計がある
    assert parse("""
第２四半期末 期末 年間
円 銭 円 銭
前回予想 普通配当 66.00 普通配当 132.00
記念配当 7.00 記念配当 14.00
（計 73.00） （計 146.00）
今回修正予想 普通配当 89.00 普通配当 155.00
記念配当 7.00 記念配当 14.00
（計 96.00） （計 169.00）
当期実績 普通配当 66.00
記念配当 7.00
（計 73.00）
前期実績 62.00 68.00 130.00
""")[3] == "169.00"


def test_label_in_parentheses_on_the_next_line() -> None:
    # 9663: 「2027年３月期予想」の行の見出し(修正前・修正後)が次の行の括弧の中にある
    assert parse("""
第２四半期末 期末 合計
2027年３月期予想 0 円00 銭 60 円00 銭 60 円00 銭
（修正前） （普通配当60 円00 銭） （普通配当60 円00 銭）
2027年３月期予想 0 円00 銭 80 円00 銭 80 円00 銭
（修正後） （普通配当60 円00 銭） （普通配当60 円00 銭）
（増 配20 円00 銭） （増 配20 円00 銭）
2026年３月期実績 0 円00 銭 100 円00 銭 100 円00 銭
""")[3] == "80.00"


def test_breakdown_without_parentheses_and_total_above() -> None:
    # 3776: 「普通配当1円00銭」と括弧の無い内訳。合計(3.00 4.00)は1行上
    assert parse("""
第２四半期末 期末 合計
前 回 予 想
1 円00 銭 2 円00 銭
（2026年2月6日公表）
3 円00 銭 4 円00 銭
今回修正予想 普通配当1 円00 銭 普通配当2 円00 銭
特別配当2 円00 銭 特別配当2 円00 銭
当 期 実 績 1 円00 銭
""", disclosed="2026-12-22")[3] == "4.00"
