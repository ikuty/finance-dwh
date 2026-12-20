"""本番の読み取り(ir_disclosure_forecast_revision_facts)の結果をCSVにする(測定用、ジョブからは使わない)。

使い方: python compare_production.py <docid→テキストのJSON> <メタデータJSON> <出力CSV>
"""
import csv
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "transform/fdw"))
import ir_disclosure_forecast_revision_facts as f  # noqa: E402

texts = json.load(open(sys.argv[1]))
metas = {m["filename"].split("/")[-1][:-5]: m for m in json.load(open(sys.argv[2]))}
with open(sys.argv[3], "w", encoding="utf-8-sig", newline="") as out:
    w = csv.writer(out, lineterminator="\n")
    w.writerow(["docid", "状態", "対象期", "修正後年間配当", "理由"])
    for docid in sorted(texts):
        m = metas[docid]
        status, reason, period, value = f.parse(texts[docid] or "", m["jpx_title"] or "", m["d"])
        if status != "no_dividend":
            w.writerow([docid, status, period, value, reason])
