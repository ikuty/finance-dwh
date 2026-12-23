"""業績予想・配当予想の修正のお知らせ(ir-disclosure-dl、disclosure_kind=forecast_revision)の
テキスト(ir_disclosure_kessan_pdf.extract_textの出力)から、修正後の年間配当予想を取り出す。

対象は配当予想だけ(売上高・利益の予想は対象外)。決算短信(ir_disclosure_kessan_facts.py)と
同じく、PDF→テキストはStage1に任せ、解釈はすべてこのモジュールに閉じ込める。

表の形(実データ1,303件、2026-08-24〜2026-12-18):

    年間配当金
    第2四半期末 期末 合計
    前回予想(2026年5月12日発表) 45円00銭 45円00銭 90円00銭
    今回修正予想                        47円00銭 92円00銭   … 中間は実績の行だけに書く会社が多い
    当期実績                   45円00銭
    前期実績(2026年3月期)     38円00銭 42円00銭 80円00銭

テキストでは空欄のセルが消えて列が左に詰まるため、列の位置は決められない。そこで、
今回の行の「最後の値=合計」と「残りの値の和(+当期実績の行の値)」が一致する行だけを採る。

値を出すのはこの検算が合い、かつ対象期が確かめられたときだけ。それ以外は値を出さず、
statusに次のどれかを残す(推測で埋めない):

    ok            読めた(検算済み)
    undetermined  修正後の年間配当が「未定」
    unknown       配当予想の修正のはずだが読めない(画像・文字化けのPDF、検算が合わない、
                  合計が「-」、対象期が分からない等。理由はreason)
    subsidiary    子会社の予想
    correction    以前のお知らせの訂正(訂正前後の表が混ざるため読まない)
    no_dividend   配当予想の修正ではない(業績予想だけの修正等)
"""

from __future__ import annotations

import calendar
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, fields

_DASHES = "-－―ー─—‐‑‒–−ｰ━"
_TOLERANCE = 0.011

_CURRENT_RE = re.compile(
    r"今回(の)?配当額|(今回|今期)(の)?(修正|発表|公表|見直し|変更)?(後)?(の)?(配当)?(予想|見込|発表|公表|修正)|^修正後|^修正予想"
)
_PREVIOUS_RE = re.compile(r"前回(の)?(発表|公表|修正|配当|予想)|^修正前|従来予想|^前回|^直近")
_ACTUAL_RE = re.compile(r"当期.{0,4}実績|今期実績|^当期$")
_PRIOR_YEAR_RE = re.compile(r"前期|前年(度|期)?実績|前事業年度|前連結")
# 「配当予想」「当期予想」とだけ書く行(中間配当を増やして年間も変わる会社等)。今回の行が無いときだけ使う。
_RESTATED_RE = re.compile(r"^(本日時点の|今期|当期|今回)?(の)?(配当)?予想$")
_ROW_PATTERNS = (
    ("previous", _PREVIOUS_RE),
    ("current", _CURRENT_RE),
    ("actual", _ACTUAL_RE),
    ("prior_year", _PRIOR_YEAR_RE),
    ("restated", _RESTATED_RE),
)

# 「2026年5月12日」「2026年3月期」「(2 0 2 6年３月期)」「令和8年3月期」。数値の列と混ざらないように先に除く。
_DATE_RE = re.compile(r"(?:令和\s*(?:\d\s?){1,2}|(?:\d\s?){4})年\s*(?:\d\s?){1,2}月\s*(?:期|(?:\d\s?){1,2}日)?|20\d\d/\d{1,2}/\d{1,2}")
_PAREN_RE = re.compile(r"\([^()]*\)|\[[^\[\]]*\]|【[^【】]*】|<[^<>]*>|〔[^〔〕]*〕")
_PERCENT_RE = re.compile(r"\d[\d,]*(?:\.\d+)?\s*%")
_YEN_SEN_RE = re.compile(r"(\d[\d,]*)\s*円\s*(\d{1,2})\s*銭")
_TOKEN_RE = re.compile(r"未\s*定|\d[\d,]*(?:\.\d+)?|[" + re.escape(_DASHES) + r"]+")
_NOTE_LINE_RE = re.compile(r"^[(\[]?(?:注|※|\*)")
# 普通配当・記念配当の内訳の行。括弧が無くても合計の行と取り違えない。
_BREAKDOWN_RE = re.compile(r"普通配当|記念配当|特別配当|内訳")
# 見出し語の行に書かれた内訳の値(「今回予想 (普通配当)30円00銭」「今回修正予想 普通配当 89.00」)。
# 合計の行と取り違えないよう、値ごと除く(2026-12-24、4623・5929)。
_BREAKDOWN_VALUE_RE = re.compile(
    r"(?:普通配当|記念配当|特別配当)\s*\)?\s*\d[\d,]*(?:\.\d+)?(?:\s*円(?:\s*\d{1,2}\s*銭)?)?"
)
# 内訳の行の下に括弧で書かれた合計(「(計 96.00)」)。括弧書きとして消さず、値として残す(5929)。
_PAREN_TOTAL_RE = re.compile(r"\(\s*(?:合\s*)?計\s*(\d[\d,]*(?:\.\d+)?(?:\s*円(?:\s*\d{1,2}\s*銭)?)?)\s*\)")
# 「2027年3月期予想」の行の次にある「(修正前)」「(修正後)」だけの行。上の行の見出しになる(9663)。
_PAREN_LABEL_RE = re.compile(r"^\((修正前|修正後|前回予想|今回予想|前回|今回)\)")
_PERIOD_RE = re.compile(r"(?:(令和)(\d{1,2})|(20\d\d))年(\d{1,2})月期")

_MIN_TEXT_LENGTH = 100
_MAX_TABLE_LINES = 30


def is_dividend_title(title: str) -> bool:
    """題名が配当予想の修正を告げているか(「剰余金の配当」だけの題名は含めない)。"""
    t = _compact(title)
    t = t.replace("剰余金の配当", "")
    if re.search(r"据え?置", t):
        return False
    return bool(re.search(r"配当予想|配当の予想|年間配当|期末配当|増配|減配|無配|復配|配当の修正|配当修正|配当金の修正", t))


def _is_subsidiary_title(title: str) -> bool:
    return re.search(r"子会社[^譲渡]{0,20}の(業績|配当)予想", _compact(title)) is not None


def _nfkc(s: str) -> str:
    """全角を半角にそろえ、幅の無い文字(ゼロ幅スペース等。文字ごとに挟むPDFがある)を除く。"""
    return "".join(c for c in unicodedata.normalize("NFKC", s) if unicodedata.category(c) != "Cf")


def _compact(s: str) -> str:
    return re.sub(r"\s", "", _nfkc(s))


@dataclass
class _Line:
    kind: str | None
    tokens: list[str]


def _tokenize(line: str) -> list[str]:
    """表の1行から、値(数値・「-」・「未定」)の列を取り出す。日付・括弧書き(内訳、注記、
    株式分割前換算)・単位は除く。「45円00銭」は「45.00」にそろえる。"""
    s = _DATE_RE.sub(" ", line)
    s = _BREAKDOWN_VALUE_RE.sub(" ", s)
    s = _PAREN_TOTAL_RE.sub(lambda m: f" {m.group(1)} ", s)
    for _ in range(2):  # 入れ子の括弧
        s = _PAREN_RE.sub(" ", s)
    # 次の行まで続く括弧の片割れ(「… 30.00円) 30.00円)」は内訳の行の続き)。
    s = re.sub(r"\d[\d,.]*\s*円?\s*\)", " ", s)
    s = re.sub(r"\([^()]*$", " ", s)
    s = _PERCENT_RE.sub(" ", s)  # 配当性向・配当率の列
    s = _YEN_SEN_RE.sub(lambda m: f" {m.group(1)}.{int(m.group(2)):02d} ", s)
    s = re.sub(r"(?<=\d)\s*\.\s*(?=\d\d(?:\D|$))", ".", s)
    s = re.sub(r"第\s*\d\s*四半期", " ", s)
    s = re.sub(r"[※*]\s*\d*(?![\d.,])", " ", s)
    return [re.sub(r"\s", "", m.group(0)).replace(",", "") for m in _TOKEN_RE.finditer(s)]


def _classify(line: str) -> str | None:
    full = re.sub(r"^[(\[]?ご?参考[)\]]?", "", _DATE_RE.sub("", _compact(line)))
    outside = _PAREN_RE.sub("", full)
    number = r"[\d" + re.escape(_DASHES) + r"円]|未定"
    # 「(前回予想)2027年3月期」は括弧を外して、「21円00銭 37円50銭今回修正予想」は行末を見直す。
    for label in (
        re.split(number, outside)[0][:18],
        re.split(number, re.sub(r"[()]", "", full))[0][:18],
        re.split(r"[\d" + re.escape(_DASHES) + r"円銭]|未定", outside)[-1][:18],
    ):
        for kind, pattern in _ROW_PATTERNS:
            if pattern.search(label):
                return kind
    return None


def _header_columns(lines: list[str], i: int) -> int | None:
    """i行目が配当表の見出しか。列の数(合計を含む)を返す。見出しでなければNone。"""
    here = _compact(lines[i])
    here = _PAREN_RE.sub("", here)
    if len(here) > 60 or "。" in here:
        return None
    if "合計" not in here and not re.search(r"(期末|末|配当)(年間|通期)(配当)?(金)?$|^年間$", here):
        return None
    near = [_compact(x) for x in lines[max(0, i - 2):i + 3]]
    near = [x for x in near if len(x) <= 60 and "。" not in x and not _CURRENT_RE.search(x) and not _PREVIOUS_RE.search(x)]
    joined = "".join(near)
    if re.search(r"売上|営業利益|経常利益|純利益|百万円", here):
        return None
    if "期末" not in joined:
        return None
    if re.search(r"第[1一]四半期.*第[3三]四半期|第[1一].{0,3}第[2二].{0,3}第[3三]", joined):
        return 5
    if re.search(r"第[2二]四半期|中間", joined):
        return 3
    return 2


def _merge_sen(tokens: list[str]) -> list[str] | None:
    """「10 00 10 00」のように円と銭が別の列に分かれた行を「10.00 10.00」にまとめる。"""
    out: list[str] = []
    i = 0
    merged = False
    while i < len(tokens):
        t = tokens[i]
        if t.isdigit() and i + 1 < len(tokens) and re.fullmatch(r"\d\d", tokens[i + 1]):
            out.append(f"{t}.{tokens[i + 1]}")
            merged = True
            i += 2
        elif t.isdigit():
            return None
        else:
            out.append(t)
            i += 1
    return out if merged else None


def _numbers(tokens: list[str]) -> list[float]:
    return [float(t) for t in tokens if re.fullmatch(r"\d+(?:\.\d+)?", t)]


def _is_dash(token: str) -> bool:
    return all(c in _DASHES for c in token)


def _elapsed_actual(tokens: list[str] | None) -> list[float]:
    """当期実績の行のうち、支払い済みの四半期末の値。合計まで書いてある行は合計を除く。"""
    nums = _numbers(tokens or [])
    if len(nums) >= 2 and abs(sum(nums[:-1]) - nums[-1]) < _TOLERANCE:
        return nums[:-1]
    return nums


def _judge(
    tokens: list[str], n_columns: int, actual: list[str] | None, previous: list[str] | None
) -> tuple[str, float | None, str]:
    """今回の行の値の列から(status, 年間配当, 理由)を決める。"""
    if not tokens:
        return "unknown", None, "今回の行に値が無い"
    last = tokens[-1]
    if last == "未定":
        return "undetermined", None, "合計が未定"
    if _is_dash(last):
        return "unknown", None, "合計が「-」"
    if "未定" in tokens:
        return "unknown", None, "内訳が未定"
    if len(tokens) > n_columns:
        return "unknown", None, "列の数が合わない"
    if len(tokens) < 2:
        return "unknown", None, "値が1つしか無い"
    total = float(last)
    parts = _numbers(tokens[:-1])
    elapsed = _elapsed_actual(actual)
    complete = len(tokens) == n_columns
    if parts and abs(sum(parts) - total) < _TOLERANCE:
        # 「19 19」は「期末19・合計19」と「中間19・期末19(合計が空欄)」の両方に読める。中間の配当が
        # 無いと分かるときだけ前者とする。
        if not complete and len(parts) == 1:
            prev = _numbers(previous or [])
            has_interim = sum(elapsed) > 0 or (not actual and len(prev) == n_columns and sum(prev[:-2]) > 0)
            if has_interim:
                return "unknown", None, "合計の列を決められない"
        return "ok", total, ""
    if elapsed and abs(sum(parts) + sum(elapsed) - total) < _TOLERANCE:
        return "ok", total, ""
    if not elapsed and not complete and previous is not None:
        # 中間などを前回の行にしか書かない表
        prev = _numbers(previous)
        if len(prev) == n_columns and parts and abs(sum(prev[:-2]) + parts[-1] - total) < _TOLERANCE:
            return "ok", total, ""
    return "unknown", None, f"検算が合わない(和{sum(parts) + sum(elapsed):g} 合計{total:g})"


@dataclass
class _Table:
    status: str
    value: float | None
    reason: str
    context: str


def _assign_unlabelled(rows: list[_Line]) -> dict[str, list[str]]:
    """見出し語ごとの値の列。セルの中で縦にずれ、見出し語の無い行に出た値は、上下の見出し語の
    どちらかに割り当てる(見出し語が自分の行に値を持っていれば、もう一方のもの。どちらも
    持たなければ、表の最初の行が値なら下、見出し語なら上)。"""
    values_come_first = bool(rows) and rows[0].kind is None
    out = {r.kind: list(r.tokens) for r in rows if r.kind is not None}

    def needs(kind: str | None) -> bool:
        return kind is not None and all(_is_dash(t) for t in out[kind])

    above: str | None = None
    for i, r in enumerate(rows):
        if r.kind is not None:
            above = r.kind
            continue
        below = next((x.kind for x in rows[i + 1:] if x.kind is not None), None)
        adjacent_below = i + 1 < len(rows) and rows[i + 1].kind is not None
        if needs(above) and needs(below) and values_come_first and adjacent_below:
            target = below
        elif needs(above) or (above in ("current", "restated") and len(out[above]) == 1):
            target = above
        elif needs(below) and adjacent_below:
            target = below
        else:
            continue
        assert target is not None
        out[target] = out[target] + r.tokens
    return out


def _read_table(lines: list[str], header: int, n_columns: int) -> _Table | None:
    rows: list[_Line] = []
    seen: set[str] = set()
    end = header
    for j in range(header + 1, min(len(lines), header + _MAX_TABLE_LINES)):
        raw = _nfkc(lines[j]).strip()
        compact = _compact(raw)
        kind = _classify(raw)
        if kind is None and (_NOTE_LINE_RE.match(compact) or "理由" in compact):
            break
        if "。" in compact or re.search(r"踏まえ|ます$", compact):
            break
        tokens = _tokenize(raw)
        if (
            kind in ("previous", "current")
            and _PAREN_LABEL_RE.match(compact)
            and not tokens
            and rows
            and rows[-1].kind in ("restated", None)
            and kind not in seen
        ):
            # 「2027年3月期予想 0.00 60.00 60.00 / (修正前)」: 見出しは次の行の括弧の中にある
            seen.discard("restated")
            rows[-1].kind = kind
            seen.add(kind)
            end = j
            continue
        if kind is not None and kind in seen:
            break
        if kind is None:
            # 単位・日付・内訳だけの行や、値以外の語がある行は読み飛ばす。
            rest = re.sub(
                r"[円銭\s()]|公表|発表|%", "", _TOKEN_RE.sub("", _DATE_RE.sub("", _PAREN_RE.sub("", raw)))
            )
            if not tokens or rest or _BREAKDOWN_RE.search(compact):
                continue
        else:
            seen.add(kind)
        rows.append(_Line(kind, tokens))
        end = j
    cells = _assign_unlabelled(rows)
    if "current" not in cells:
        if "restated" not in cells:
            return None
        cells["current"] = cells["restated"]
    label = "current" if any(x.kind == "current" for x in rows) else "restated"
    at = next(i for i, x in enumerate(rows) if x.kind == label)
    context = "".join(_compact(x) for x in lines[max(0, header - 8):end + 3])
    result = _judge(cells["current"], n_columns, cells.get("actual"), cells.get("previous"))
    if result[0] == "unknown":
        # 円と銭が別の列に分かれた表。そのままで検算が合わないときだけ、まとめて見直す。
        merged = _merge_sen(cells["current"])
        if merged is not None:
            retry = _judge(
                merged,
                n_columns,
                _merge_sen(cells.get("actual", [])) or cells.get("actual"),
                _merge_sen(cells.get("previous", [])) or cells.get("previous"),
            )
            if retry[0] == "ok":
                result = retry
    if result[0] == "unknown" and at > 0 and rows[at - 1].kind is None:
        # 中間の値だけが1つ上の行にずれた表(「45.00 / 今回予想 67.00 112.00」)
        retry = _judge(
            rows[at - 1].tokens + rows[at].tokens, n_columns, cells.get("actual"), cells.get("previous")
        )
        if retry[0] == "ok":
            result = retry
    return _Table(*result, context)


def _periods(text: str) -> list[tuple[int, int]]:
    out = []
    for era, era_year, year, month in _PERIOD_RE.findall(text):
        if 1 <= int(month) <= 12:
            out.append((2018 + int(era_year) if era else int(year), int(month)))
    return out


def resolve_forecast_period(
    title: str, context: str, text: str, disclosed: str
) -> tuple[tuple[int, int] | None, str]:
    """修正した予想の対象期(決算期末の年, 月)と、分からないときの理由を返す。

    手がかりは、表の「前期実績(2026年3月期)」の翌年・「当期(2027年3月期)」、題名、本文の順。
    開示日の3か月前〜12か月後に期末がある期だけを認め、表と題名が食い違うときは採らない。
    開示日が YYYY-MM-DD の形で無ければ(空など)、対象期を決めない。"""
    if not _ISO_DATE_RE.fullmatch(disclosed):
        return None, "開示日が分からない"
    base = int(disclosed[:4]) * 12 + int(disclosed[5:7])

    def in_window(p: tuple[int, int]) -> bool:
        return base - 3 <= p[0] * 12 + p[1] <= base + 12

    m = re.search(r"前期.{0,12}?((?:令和)?\d+年\d{1,2}月期)", context)
    table = [(y + 1, mo) for y, mo in _periods(m.group(1))] if m else []
    table = [p for p in table if in_window(p)]
    in_title = [p for p in _periods(_compact(title)) if in_window(p)]
    if table and in_title and table[0] not in in_title:
        return None, "対象期が表と題名で食い違う"
    if table:
        return table[0], ""
    if len(set(in_title)) == 1:
        return in_title[0], ""
    counts = Counter(p for p in _periods(text) if in_window(p)).most_common(2)
    if not counts or (len(counts) == 2 and counts[0][1] == counts[1][1]):
        return None, "対象期が分からない"
    return counts[0][0], ""


@dataclass
class RevisionRow:
    """landing.ir_disclosure_forecast_revision_facts の1行(1PDF)。全列 str|None。"""

    docid: str
    edinet_code: str | None
    sec_code: str | None
    company_name: str | None
    disclosed_date: str | None
    disclosed_time: str | None
    title: str
    status: str
    reason: str | None
    forecast_period_end: str | None
    dividend_forecast_annual: str | None


FACT_COLUMNS = [f.name for f in fields(RevisionRow)]


def parse(text: str, title: str, disclosed: str) -> tuple[str, str | None, str | None, str | None]:
    """(status, reason, forecast_period_end, dividend_forecast_annual)を返す。"""
    if _is_subsidiary_title(title):
        return "subsidiary", None, None, None
    if "訂正" in title:
        return "correction", None, None, None
    lines = text.split("\n")
    compact = _compact(text)
    tables: list[_Table] = []
    for i in range(len(lines)):
        n_columns = _header_columns(lines, i)
        if n_columns is None:
            continue
        table = _read_table(lines, i, n_columns)
        if table is not None and ("配当" in table.context or "配当" in compact):
            tables.append(table)
    if not tables:
        if not is_dividend_title(title):
            return "no_dividend", None, None, None
        if len(compact) < _MIN_TEXT_LENGTH:
            return "unknown", "テキストの無いPDF(画像)", None, None
        return "unknown", "配当予想の表が見つからない", None, None
    values = {t.value for t in tables if t.status == "ok"}
    if len(values) > 1:
        return "unknown", "値の違う表が複数ある", None, None
    table = next((t for t in tables if t.status == "ok"), tables[0])
    period, reason = resolve_forecast_period(title, table.context, compact, disclosed)
    period_end = (
        f"{period[0]:04d}-{period[1]:02d}-{calendar.monthrange(*period)[1]:02d}" if period else None
    )
    if table.status == "unknown" and not is_dividend_title(title):
        return "no_dividend", None, None, None
    if table.status != "ok":
        return table.status, table.reason, period_end, None
    if period_end is None:
        return "unknown", reason, None, None
    assert table.value is not None
    return "ok", None, period_end, f"{table.value:.2f}"


_ISO_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")


def disclosed_date_of(meta: dict[str, str], file_date: str | None = None) -> str:
    """開示日(YYYY-MM-DD)。日次の取得はTDnetの開示日(tdnet_event_date)を持つが、
    backfill_tanshin.py(--kind forecast_revision)で取り直した書類はTDnet由来の項目を持たず、
    JPXの開示日(jpx_disclosure_date、YYYY/MM/DD)だけを持つ。どちらも無ければレイクの日付
    ディレクトリ(file_date)を使う。どれも形が合わなければ空文字。

    2026-12-23の日次変換は、取り直した書類のtdnet_event_dateが無く、開示日が空のまま対象期の
    判定でValueErrorになって止まった。"""
    for value in (meta.get("tdnet_event_date"), meta.get("jpx_disclosure_date"), file_date):
        candidate = (value or "").strip().replace("/", "-")
        if _ISO_DATE_RE.fullmatch(candidate):
            return candidate
    return ""


def run(text: str, docid: str, meta: dict[str, str], file_date: str | None = None) -> RevisionRow:
    """テキストとir-disclosure-dlのメタデータJSONから1行を組み立てる。"""
    title = meta.get("jpx_title") or meta.get("tdnet_title") or ""
    disclosed = disclosed_date_of(meta, file_date)
    status, reason, period_end, value = parse(text, title, disclosed)
    return RevisionRow(
        docid=docid,
        edinet_code=meta.get("edinet_code"),
        sec_code=meta.get("sec_code"),
        company_name=meta.get("company_name"),
        disclosed_date=disclosed or None,
        disclosed_time=meta.get("tdnet_kj_time"),
        title=title,
        status=status,
        reason=reason,
        forecast_period_end=period_end,
        dividend_forecast_annual=value,
    )


def unreadable_row(docid: str, meta: dict[str, str], reason: str) -> RevisionRow:
    """読み取り中に例外が出た書類の行(状態'unknown'、値なし)。"""
    return RevisionRow(
        docid=docid,
        edinet_code=meta.get("edinet_code"),
        sec_code=meta.get("sec_code"),
        company_name=meta.get("company_name"),
        disclosed_date=meta.get("tdnet_event_date"),
        disclosed_time=meta.get("tdnet_kj_time"),
        title=meta.get("jpx_title") or meta.get("tdnet_title") or "",
        status="unknown",
        reason=reason,
        forecast_period_end=None,
        dividend_forecast_annual=None,
    )
