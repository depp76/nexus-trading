"""tests/test_review_2026_12_12_inputs.py — the code review of 2026-12-12 on
what the user types and what a reload keeps: Trading History's quotes across
`load_from_db`, the cash check's edited rows, and the trade entry dialog's
quantity, date and last confirmation. No network; temporary DB and files."""
import unittest


from portfolio.cash_flow_calc import PROPOSED_KEY, edited_proposal, proposal_ident, still_proposed


# ---1. Trading History: a reload keeps the quotes ---


# ---2. the cash check: an edited row is still the proposal it was ---
class TestEditedProposalIdentity(unittest.TestCase):

    ROW = {"date": "2026-12-08", "kind": "deposit", "amount": 5_000_000, "name": "", "memo": ""}

    def test_an_edit_keeps_the_proposals_identity(self):
        for change in ({"kind": "from_cma"}, {"amount": 3_000_000.0}, {"name": "Samsung"}):
            row = edited_proposal(self.ROW, change)
            self.assertEqual(proposal_ident(row), ("deposit", 5_000_000, ""))
            self.assertEqual(still_proposed([row], [dict(self.ROW, date="2026-12-12")]), [row])
            self.assertEqual({k: row[k] for k in change}, change)

    def test_date_and_memo_alone_add_no_key_and_an_edit_back_drops_it(self):
        row = edited_proposal(self.ROW, {"date": "2026-12-01", "memo": "x"})
        self.assertNotIn(PROPOSED_KEY, row)
        row = edited_proposal(edited_proposal(self.ROW, {"amount": 1.0}), {"amount": 5_000_000.0})
        self.assertNotIn(PROPOSED_KEY, row)

    def test_a_second_edit_keeps_the_first_identity(self):
        row = edited_proposal(edited_proposal(self.ROW, {"amount": 1.0}), {"kind": "other"})
        self.assertEqual(proposal_ident(row), ("deposit", 5_000_000, ""))


# ---3. the trade entry dialog ---


if __name__ == "__main__":
    unittest.main()
