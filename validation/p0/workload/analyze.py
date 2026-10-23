"""三类运行时共用的确定性 CSV 工作负载；仅依赖 Python 标准库。"""
import csv
import json
from decimal import Decimal
from pathlib import Path

root = Path(__file__).resolve().parent
totals = {}
rows = 0
with (root / "input.csv").open(newline="", encoding="utf-8") as source:
    for row in csv.DictReader(source):
        key = row["category"]
        totals[key] = totals.get(key, Decimal("0")) + Decimal(row["amount"])
        rows += 1
summary = {
    "row_count": rows,
    "total": str(sum(totals.values(), Decimal("0")).quantize(Decimal("0.01"))),
    "groups": {k: str(v.quantize(Decimal("0.01"))) for k, v in sorted(totals.items())},
}
(root / "summary.json").write_text(
    json.dumps(summary, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
    encoding="utf-8",
)
report = "# Analysis report\n\nRows: {}\nTotal: {}\n\n".format(rows, summary["total"])
report += "\n".join(f"- {key}: {value}" for key, value in summary["groups"].items()) + "\n"
(root / "report.md").write_text(report, encoding="utf-8")
print(json.dumps({"status": "ok", "summary": summary}, sort_keys=True), flush=True)
