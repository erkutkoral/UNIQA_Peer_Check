"""drop_keywords.py - switch off AI synonyms that are accounting/process terms, not operating environment.

Sets approved=no in output-v2/keywords/keywords_final.csv (the rows stay in the file, so it is documented
what was removed) and saves a local copy. Only rows with term_source = ai_synonym are touched.
Run from the folder with uniqa_pipeline_v2.py and .env:   python drop_keywords.py
"""
import os
import re
import sys
from pathlib import Path

import uniqa_pipeline_v2 as p

DROP = {
    # NATCAT
    "1-in-200 year event": "Solvency II calibration of any risk, not natural catastrophes",
    # INTEREST RATES
    "Discount rates": "IFRS 17 / pension accounting",
    "Discounting effect": "IFRS 17 accounting",
    "Illiquidity premium": "IFRS 17 technical parameter",
    "Forward rates": "valuation methodology",
    "Risk-free rates": "EIOPA/IFRS 17 discount curve methodology",
    "Interest margin": "banking (net interest margin)",
    # CAPITAL MARKETS
    "investment result": "insurer's own result line, not market environment",
    "net capital gains": "accounting result line",
    "interest rate curves": "belongs to INTEREST RATES (yield curve already covers it)",
    "reinvestment rates": "belongs to INTEREST RATES (reinvestment yields already covers it)",
    "hedging programmes": "company action, not market environment",
    "asset-liability management": "internal process",
    "market risk exposures": "generic risk-management wording",
    # REGULATION
    "regulatory capital": "capital/solvency figures, not regulatory change",
    "regulatory reporting": "reporting process",
    "reporting obligations": "generic boilerplate",
    "regulatory compliance": "compliance-function boilerplate",
    "sectoral requirements": "unclear meaning",
}


def norm(t: str) -> str:
    return re.sub(r"[‐-―\-]", "-", t).strip().lower()


def main():
    try:
        from dotenv import load_dotenv
        load_dotenv()
    except ImportError:
        pass
    if len(sys.argv) > 2 and sys.argv[1] == "--local":
        st = p.LocalStorage(sys.argv[2])
    else:
        st = p.AzureStorage(os.getenv("AZURE_STORAGE_ACCOUNT", ""))
    container, path = os.getenv("OUTPUT_CONTAINER", "output-v2"), "keywords/keywords_final.csv"
    rows = p.read_csv(st, container, path)
    if rows is None:
        sys.exit(f"{container}/{path} not found - run 'python uniqa_pipeline_v2.py synonyms' first.")
    drop = {norm(k): why for k, why in DROP.items()}
    changed = []
    for r in rows:
        if r["term_source"] == "ai_synonym" and norm(r["keyword"]) in drop and r["approved"].lower() != "no":
            r["approved"] = "no"
            r["note"] = "dropped: " + drop[norm(r["keyword"])]
            changed.append(r)
    found = {norm(r["keyword"]) for r in changed}
    p.write_csv(st, container, path, rows, p.KEYWORD_COLS)
    Path("keywords_final.csv").write_bytes(st.read(container, path))
    for r in changed:
        print(f"  - {r['category']:<16} {r['keyword']:<30} ({r['note'][9:]})")
    for k in DROP:
        if norm(k) not in found:
            print(f"  (not found or already off: {k})")
    active = [r for r in rows if r["approved"].lower() in ("yes", "y", "1", "true")]
    print(f"\nSwitched off {len(changed)} synonyms. Active keywords now: {len(active)} "
          f"({sum(r['term_source'] == 'ai_synonym' for r in active)} AI synonyms). Saved to {container}/{path}")


if __name__ == "__main__":
    main()
