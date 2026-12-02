"""tools/import_kiwoom_statements.py — put the cash entries of the Kiwoom account
statements into the Cash Flow ledger (portfolio.db cash_flows; docs/ui.md 8.39).

    python tools/import_kiwoom_statements.py reports/KiwoomSecurities_*.pdf [--dry-run]

The PDF password is asked for (never on the command line, so it stays out of
the shell history). Each statement's balance chain is checked first: a single
entry whose amount does not explain its balance change stops the import before
anything is written. Rows carry a key made from the file name and their place
in it, so running the tool again adds nothing. Needs pdfplumber
(requirements-dev.txt); the app itself never reads the PDFs.
"""
from __future__ import annotations

import argparse
import collections
import getpass
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))

import trade_db  # noqa: E402
from data.kiwoom_statement import check_balances, ledger_entries, parse_statement_text, read_pdf_text  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description="Import Kiwoom statement cash entries into the Cash Flow ledger.")
    ap.add_argument("pdfs", nargs="+", help="statement PDFs")
    ap.add_argument("--dry-run", action="store_true", help="parse and check only; write nothing")
    args = ap.parse_args()
    password = os.environ.get("KIWOOM_PDF_PASSWORD") or getpass.getpass("PDF password: ")

    rows = []
    for path in args.pdfs:
        source = os.path.splitext(os.path.basename(path))[0]
        records = parse_statement_text(read_pdf_text(path, password), source)
        bad = check_balances(records)
        if bad:
            for b in bad:
                print(f"  balance mismatch: {b['date']} {b['label']} {b['amount']:,.0f}", file=sys.stderr)
            print(f"{path}: {len(bad)} entries do not explain the balance; nothing imported", file=sys.stderr)
            return 1
        entries = ledger_entries(records)
        kinds = collections.Counter(e["kind"] for e in entries)
        print(f"{os.path.basename(path)}: {len(records)} records, {len(entries)} ledger entries {dict(kinds)}")
        rows += entries

    if args.dry_run:
        print("dry run: nothing written")
        return 0
    trade_db.init_db()
    added = trade_db.add_cash_flows(rows)
    print(f"added {added} of {len(rows)} entries ({len(rows) - added} already in the ledger)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
