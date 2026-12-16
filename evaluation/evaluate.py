"""Score the pipeline outputs against answer_key/ and write evaluation/results.json.

This is the ONLY code that reads answer_key/. The pipeline never does.

Compares outputs/<rfq_id>.json with answer_key/<rfq_id>.json for every RFQ that
has a key (rfq_01 to rfq_03). It does not call the LLM: run `python run_pipeline.py`
first to refresh outputs/.

Usage:
    python evaluation/evaluate.py
"""

from __future__ import annotations

import json
import sys
from collections import defaultdict
from pathlib import Path
from typing import Optional

from rapidfuzz import fuzz

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from run_pipeline import CONFIDENCE_THRESHOLD  # noqa: E402  (same threshold as the pipeline)

KEY_DIR = ROOT / "answer_key"
OUT_DIR = ROOT / "outputs"
RESULTS = ROOT / "evaluation" / "results.json"

ALIGN_MIN_SCORE = 60  # rapidfuzz partial_ratio needed to pair a key line with an output line


def _ratio(num: int, den: int) -> Optional[float]:
    return round(num / den, 4) if den else None


def _same_qty(a, b) -> bool:
    if a is None or b is None:
        return a is b
    return abs(float(a) - float(b)) < 1e-9


def _same_unit(a, b) -> bool:
    return (a or "").strip().upper() == (b or "").strip().upper()


def accepted(line: dict) -> bool:
    """Auto-accepted: the pipeline quotes a part without asking a person."""
    return (
        line.get("ridgeline_part_number") is not None
        and not line.get("needs_review", True)
        and (line.get("confidence") or 0) >= CONFIDENCE_THRESHOLD
    )


def align(key_lines: list[dict], out_lines: list[dict]) -> list[Optional[dict]]:
    """For each key line, the output line it corresponds to (or None).

    Greedy best-first: the most similar (key, output) text pairs are taken first,
    ties go to the closer position. A missing or extra output line therefore does
    not shift every later line onto the wrong key line.
    """
    candidates = []
    for i, k in enumerate(key_lines):
        for j, o in enumerate(out_lines):
            s = fuzz.partial_ratio(k["as_written"].lower(), (o.get("as_written") or "").lower())
            if s >= ALIGN_MIN_SCORE:
                candidates.append((-s, abs(i - j), i, j))
    candidates.sort()

    pairs: list[Optional[dict]] = [None] * len(key_lines)
    used_out: set[int] = set()
    for _, _, i, j in candidates:
        if pairs[i] is None and j not in used_out:
            pairs[i] = out_lines[j]
            used_out.add(j)
    return pairs


def evaluate() -> dict:
    c = defaultdict(int)                       # counters
    by_method = defaultdict(lambda: [0, 0])    # match_method -> [correct, accepted]
    details = []
    rfqs = []

    for key_path in sorted(KEY_DIR.glob("*.json")):
        rfq_id = key_path.stem
        key = json.loads(key_path.read_text(encoding="utf-8"))
        out_path = OUT_DIR / f"{rfq_id}.json"
        out = json.loads(out_path.read_text(encoding="utf-8")) if out_path.exists() else {"lines": []}
        rfqs.append(rfq_id)

        key_lines, out_lines = key["lines"], out.get("lines", [])
        c["rfqs"] += 1
        c["customer_ok"] += out.get("customer_id") == key.get("customer_id")
        c["line_count_ok"] += len(out_lines) == len(key_lines)
        c["out_lines"] += len(out_lines)
        c["out_review"] += sum(bool(o.get("needs_review")) for o in out_lines)

        pairs = align(key_lines, out_lines)
        paired_out = {id(o) for o in pairs if o is not None}

        for k, o in zip(key_lines, pairs):
            c["key_lines"] += 1
            expected = k.get("expected_part_number")
            if o is None:
                c["missed_lines"] += 1
                details.append({"rfq_id": rfq_id, "line": k["line"], "as_written": k["as_written"],
                                "problem": "line not extracted"})
                if expected is not None:
                    c["key_with_part"] += 1
                else:
                    c["key_without_part"] += 1
                continue

            qty_ok = _same_qty(o.get("quantity"), k.get("quantity"))
            unit_ok = _same_unit(o.get("unit"), k.get("unit"))
            c["qty_ok"] += qty_ok
            c["unit_ok"] += unit_ok
            c["extract_ok"] += qty_ok and unit_ok

            got = o.get("ridgeline_part_number")
            part_ok = got == expected
            c["method_ok"] += o.get("match_method") == k.get("match_method")

            if expected is not None:
                c["key_with_part"] += 1
                c["recall_hit"] += part_ok
            else:
                c["key_without_part"] += 1
                c["no_match_ok"] += got is None and bool(o.get("needs_review"))

            if accepted(o):
                c["accepted"] += 1
                c["accepted_ok"] += part_ok
                method = o.get("match_method") or "none"
                by_method[method][1] += 1
                by_method[method][0] += part_ok
            if got is not None:
                c["predicted"] += 1
                c["predicted_ok"] += part_ok

            problems = []
            if not qty_ok:
                problems.append(f"quantity {o.get('quantity')} != {k.get('quantity')}")
            if not unit_ok:
                problems.append(f"unit {o.get('unit')} != {k.get('unit')}")
            if not part_ok:
                problems.append(f"part {got} != {expected}" + (" (auto-accepted)" if accepted(o) else " (sent to review)"))
            if problems:
                details.append({"rfq_id": rfq_id, "line": k["line"], "as_written": k["as_written"],
                                "problem": "; ".join(problems)})

        # Output lines the key does not have (a non-item extracted as an item, or a split line)
        for o in out_lines:
            if id(o) not in paired_out:
                c["extra_lines"] += 1
                if accepted(o):  # quoting something nobody asked for is a wrong auto-accept
                    c["accepted"] += 1
                details.append({"rfq_id": rfq_id, "line": o.get("line"), "as_written": o.get("as_written"),
                                "problem": "extra line, not in the answer key"})

    precision = _ratio(c["accepted_ok"], c["accepted"])
    return {
        "threshold": CONFIDENCE_THRESHOLD,
        "extraction_accuracy": _ratio(c["extract_ok"], c["key_lines"]),
        "match_precision": precision,
        "match_recall": _ratio(c["recall_hit"], c["key_with_part"]),
        "additional_metrics": {
            "rfqs_evaluated": rfqs,
            "answer_key_lines": c["key_lines"],
            "quantity_accuracy": _ratio(c["qty_ok"], c["key_lines"]),
            "unit_accuracy": _ratio(c["unit_ok"], c["key_lines"]),
            "line_count_match": _ratio(c["line_count_ok"], c["rfqs"]),
            "missed_lines": c["missed_lines"],
            "extra_lines": c["extra_lines"],
            "customer_accuracy": _ratio(c["customer_ok"], c["rfqs"]),
            "review_rate": _ratio(c["out_review"], c["out_lines"]),
            "auto_accepted_lines": c["accepted"],
            "false_accept_rate": None if precision is None else round(1 - precision, 4),
            "precision_all_predictions": _ratio(c["predicted_ok"], c["predicted"]),
            "precision_by_method": {m: _ratio(ok, n) for m, (ok, n) in sorted(by_method.items())},
            "match_method_accuracy": _ratio(c["method_ok"], c["key_lines"] - c["missed_lines"]),
            "no_match_correct": _ratio(c["no_match_ok"], c["key_without_part"]),
        },
        "errors": details,
    }


def main() -> int:
    results = evaluate()
    RESULTS.parent.mkdir(exist_ok=True)
    RESULTS.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")

    print(f"threshold            {results['threshold']}")
    for k in ("extraction_accuracy", "match_precision", "match_recall"):
        print(f"{k:20} {results[k]}")
    for k, v in results["additional_metrics"].items():
        print(f"  {k:26} {v}")
    print(f"{len(results['errors'])} error(s):")
    for e in results["errors"]:
        print(f"  {e['rfq_id']} line {e['line']}: {e['problem']}  [{e['as_written']}]")
    print(f"-> {RESULTS.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
