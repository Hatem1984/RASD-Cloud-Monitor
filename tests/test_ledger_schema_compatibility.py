"""Standing rule: a ledger schema change is tested against the real old shape.

The 18:00 and 19:00 reports did not go out on 24 Dec because the carry-back
change made the queue validator require a field that the live ledger's waiting
rows did not have yet. The tests built fresh rows, so they never read the shape
that was actually stored. Every schema change now reads this fixture, which is
a copy of the live ledger's structure taken before that change.
"""
import base64
import json
import unittest
from pathlib import Path
from unittest.mock import patch

from delivery_bridge import PrivateGitHubLedger, upgraded_ledger, validate_ledger

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "ledger_schema3_pre_item.json"


def stored():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


class LedgerSchemaCompatibility(unittest.TestCase):
    def test_the_stored_pre_change_ledger_still_validates(self):
        validate_ledger(stored())

    def test_a_stored_ledger_can_be_upgraded_and_rewritten(self):
        upgraded = upgraded_ledger(stored())
        validate_ledger(upgraded)
        self.assertTrue(upgraded["queue"]["waiting"])

    def test_reading_a_real_ledger_does_not_raise_on_the_old_shape(self):
        response = {"encoding": "base64", "sha": "sha-old",
                    "content": base64.b64encode(
                        json.dumps(stored()).encode()).decode()}
        ledger = PrivateGitHubLedger("x" * 20)
        with patch.object(ledger, "_request",
                          lambda method, body=None: dict(response)):
            state, sha = ledger.read()
        self.assertEqual(sha, "sha-old")
        self.assertTrue(state["queue"]["waiting"])


if __name__ == "__main__":
    unittest.main()
