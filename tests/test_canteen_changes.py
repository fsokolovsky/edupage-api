import json
import unittest
from datetime import date
from unittest.mock import Mock, patch
from urllib.parse import unquote_plus

from edupage_api import Edupage
from edupage_api.canteen import Canteen
from edupage_api.exceptions import ChangeNotAllowedError, ChangePlanOutdatedError, RequestError

# Synthetic data only. Boarder 10 paid 55.00 for the summer into 2026/27, and the
# same amount was later typed in as cash into 2025/26.


def payment(payment_id, boarder_amount, kind, on, assigned=None):
    return {
        "platba_id": payment_id, "suma": boarder_amount,
        "priradenie_suma": boarder_amount if assigned is None else assigned,
        "typ_platby": kind, "datum_zuctovania": on, "datum_zaevidovania": on + " 10:00:00",
        "predpis_id": 1, "row_changed": on + " 10:00:00",
    }


class FakeEdupage:
    """Answers /menu/ reads from in-memory payments and records /platby/ posts."""

    def __init__(self):
        self.payments = {
            2025: [
                payment(900, 55.0, "hotovost", "2026-10-06"),
                payment(901, 20.0, "hotovost", "2026-10-06"),  # no twin
                payment(800, 55.0, "viamoPB", "2026-06-10"),
                payment(801, 90.0, "hotovost", "2026-06-11", assigned=40.0),
            ],
            2026: [payment(30, 55.0, "viamoPB", "2026-08-31")],
        }
        self.writes = []
        self.answer = {"error": ""}
        self.ignore_delete = False

    def post(self, url, data="", headers=None, **kwargs):
        response = Mock(status_code=200)
        if url.endswith("/platby/"):
            self.writes.append(data)
            if self.answer == {"error": ""} and not self.ignore_delete:
                year = int(data["schoolYear"])
                self.payments[year] = [p for p in self.payments[year] if str(p["platba_id"]) != data["platba_id"]]
            response.json.return_value = self.answer
            return response

        form = dict(pair.split("=", 1) for pair in data.split("&"))
        veci = json.loads(unquote_plus(form["veci"]))
        start = date.fromisoformat(veci["setChosenYearFromDate"])
        year = start.year if start.month >= 9 else start.year - 1
        if "evidenciaStravnikovPoDnoch" in veci:
            rows = self.payments.get(year, [])
            response.json.return_value = {"stravnikidPoplatkyAPlatby": {"10": {"platby": rows, "platby_za_stravu": rows}}}
        else:
            response.json.return_value = {
                "chosenSchoolYear": year,
                "stravnici": [{"stravnikid": 10, "meno": "Adam", "priezvisko": "Example", "kredit": -5.5, "active": 1}],
                "predpisyIDS": {"1": 1},
            }
        return response


class CanteenChangesTests(unittest.TestCase):
    def setUp(self):
        self.fake = FakeEdupage()
        self.api = Edupage()
        self.api.is_logged_in = True
        self.api.subdomain = "example"
        self.api.data = {"userid": "Ucitel34", "items": [], "userProps": {}}
        self.api.session = Mock()
        self.api.session.post.side_effect = self.fake.post

    def test_planning_and_searching_send_no_change(self):
        found = self.api.find_duplicate_canteen_payments(2025)
        self.assertEqual([(p.payment.payment_id, [m.payment_id for m in p.matching_payments]) for p in found], [(900, [30])])
        plan = self.api.plan_delete_canteen_payment(2025, 900)
        self.assertEqual(plan.token, found[0].token)
        self.assertIn("Adam Example: 55.00", plan.describe())
        self.assertIn("#30", plan.describe())
        self.assertEqual(self.fake.writes, [])

    def test_warns_when_there_is_no_other_payment(self):
        self.assertIn("WARNING", self.api.plan_delete_canteen_payment(2025, 901).describe())

    def test_deletes_after_confirmation(self):
        plan = self.api.plan_delete_canteen_payment(2025, 900)
        result = self.api.delete_canteen_payment(2025, 900, plan.token)
        self.assertEqual(self.fake.writes, [{"akcia": "zmazPlatbu", "schoolYear": "2025", "platba_id": "900", "ucitel_id": "34"}])
        self.assertTrue(result.verified)
        self.assertEqual((result.balance, result.current_balance), (-5.5, -5.5))

    def test_reports_a_deletion_that_did_not_happen(self):
        plan = self.api.plan_delete_canteen_payment(2025, 900)
        self.fake.ignore_delete = True
        self.assertFalse(self.api.delete_canteen_payment(2025, 900, plan.token).verified)

    def test_refuses_a_wrong_or_outdated_confirmation(self):
        plan = self.api.plan_delete_canteen_payment(2025, 900)
        for token in ("", "yes", self.api.plan_delete_canteen_payment(2025, 901).token):
            with self.assertRaises(ChangePlanOutdatedError):
                self.api.delete_canteen_payment(2025, 900, token)
        self.fake.payments[2025][0] = dict(self.fake.payments[2025][0], suma=60.0, priradenie_suma=60.0)
        with self.assertRaises(ChangePlanOutdatedError):
            self.api.delete_canteen_payment(2025, 900, plan.token)
        self.assertEqual(self.fake.writes, [])

    def test_refuses_what_it_should_not_delete(self):
        for payment_id in (800, 801, 12345):  # from the bank, split between fees, unknown
            with self.assertRaises(ChangeNotAllowedError):
                self.api.delete_canteen_payment(2025, payment_id, "x")
        self.assertEqual(self.fake.writes, [])

    def test_server_error_is_reported(self):
        plan = self.api.plan_delete_canteen_payment(2025, 900)
        for answer in ({"error": "no rights"}, {}, []):
            self.fake.answer = answer
            with self.assertRaises(RequestError):
                self.api.delete_canteen_payment(2025, 900, plan.token)


if __name__ == "__main__":
    unittest.main()
