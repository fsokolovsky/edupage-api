import json
import unittest
from datetime import date, datetime
from unittest.mock import Mock

from edupage_api import Edupage
from edupage_api.canteen import Canteen
from edupage_api.exceptions import MissingDataException, RequestError

# Synthetic canteen data in the shape EduPage's /menu/ getUdaje returns (no real school data).
# Two boarders: 10 (type 1, full price) and 20 (type 4, state subsidy 1.4 on a 4.1 lunch).

PERIOD = {"plati_od": "2026-10-01", "plati_do": "2026-10-31"}


def price_row(type_id, price, paid, portions=1):
    all_part = {"stravnik": paid, "cena": price, "p": portions}
    if paid != price:
        all_part["2"] = {"narok": round(price - paid, 2), "ziskal": round(price - paid, 2), "p_narok": 1, "p_ziskal": 1}
    return {
        "typ": type_id,
        "objJids": {"2": portions},
        "jedlo": {"jids": {"2": {"stravnik": price, "cena": price, "p": portions}}, "all": all_part},
        "rezia": {"jids": [], "all": []},
    }


BASE = {
    "error": "",
    "chosenSchoolYear": 2026,
    "stravnici": [
        {"stravnikid": 20, "typ": "Student", "agendaid": 2, "meno": "Bea", "priezvisko": "Example", "trieda": "",
         "kredit": -12.3, "lastKreditUpdate": "2026-11-10 15:59:01", "birthdate": "2021-02-03", "datefrom": "2026-09-01",
         "dateto": "2027-08-31", "active": 1, "stav": "o", "user": "Student2", "fullName": "Bea Example", "poznamka": "nut allergy"},
        {"stravnikid": 10, "typ": "Student", "agendaid": 1, "meno": "Adam", "priezvisko": "Example", "trieda": "",
         "kredit": 40.5, "lastKreditUpdate": "2026-11-10 15:59:01", "birthdate": "2020-04-23", "datefrom": "2024-09-01",
         "dateto": None, "active": 1, "stav": "o", "user": "Student1", "fullName": "Adam Example"},
        {"stravnikid": 30, "typ": "Ucitel", "meno": "Tina", "priezvisko": "Teacher", "kredit": 0, "active": 0, "stav": "o",
         "user": "Ucitel-3", "fullName": "Tina Teacher"},
    ],
    "typy_platitelov": [
        {"id": 83, "setting": "typy_platitelov", "hodnota": {
            "1": {"ceny_jedal": {"1": 0, "2": 5.5}, "nazov": "Full", "porcia": 0, "typ_platitela": 1},
            "4": {"ceny_jedal": {"2": 4.1}, "nazov": "Subsidised", "porcia": 0, "typ_platitela": 4},
        }, "plati_od": "2026-09-01", "plati_do": "2027-08-31", "stav": "o"},
    ],
    "typy_platitelov_stravnikov": [
        {"id": 1, "stravnikid": 10, "typ_platitela": 1, "plati_od": "2026-09-01", "plati_do": "2027-08-31", "stav": "o"},
        {"id": 2, "stravnikid": 20, "typ_platitela": 1, "plati_od": "2026-09-01", "plati_do": "2026-09-30", "stav": "o"},
        {"id": 3, "stravnikid": 20, "typ_platitela": 4, "plati_od": "2026-10-01", "plati_do": None, "stav": "o"},
        {"id": 4, "stravnikid": 30, "typ_platitela": 1, "plati_od": "2026-09-01", "plati_do": None, "stav": "z"},
    ],
    "evidencia": [
        {"stravnikid": 10, "den": "2026-10-02", "jedlo_dna": 2, "porad_cislo": "AX", "stav": "o",
         "cas_pipnutia": "2026-10-01 18:30:00", "row_changed": "2026-10-01 18:30:00", "modified_by": "Rodic-7",
         "modified_from": "EdupageAppDataWidget::akcia_menuEvidence"},
        {"stravnikid": 20, "den": "2026-10-05", "jedlo_dna": 2, "porad_cislo": "A", "stav": "o",
         "cas_pipnutia": "2026-10-05 07:10:00", "row_changed": "2026-10-05 07:10:00", "modified_by": "Admin", "modified_from": "denDlg"},
        {"stravnikid": 10, "den": "2026-09-30", "jedlo_dna": 2, "porad_cislo": "AX", "stav": "o",
         "cas_pipnutia": "2026-09-29 10:00:00", "row_changed": "2026-09-29 10:00:00", "modified_by": "Ucitel-3", "modified_from": "ospr"},
    ],
    "mimo": [{"id": 17, "nazov": "autumn break", "zaciatok": "2026-10-28", "koniec": "2026-11-02", "stav": "o"}],
    "prehlad": {"prehlad": {
        "2026-10-01": {"2": {"A": {"typ_platitela": {"1": {"o": 1}, "4": {"o": 1}}, "porcia": [{"o": 2}]}}},
        "2026-10-02": {"2": {"A": {"typ_platitela": {"4": {"o": 1}}, "porcia": [{"o": 1}]}}},
        "2026-10-05": {"2": {"A": {"typ_platitela": {"1": {"o": 1}, "4": {"o": 1}}, "porcia": [{"o": 2}]}}},
    }},
    "pricesPoTypochPlatitelov": {"typyArr": [{"plati_od": "2026-10-01", "plati_do": "2026-10-31", "typCeny": {
        "1": {"objJids": {"2": 2}, "jedlo": {"all": {"stravnik": 11.0, "cena": 11.0, "p": 2}}, "pocetStravnikov": {"all": 1}},
        "4": {"objJids": {"2": 3}, "jedlo": {"all": {"stravnik": 8.1, "cena": 12.3, "p": 3}}, "pocetStravnikov": {"all": 1}},
    }}]},
    "predpisyIDS": {"5": 5},
}

DETAIL = {
    "error": "",
    "evidenciaStravnikovPoDnoch": {
        "10": {
            "2026-10-01": {"2": {"stav": "A", "obj": "A", "pov_obj": "A", "row_changed": "2026-08-31 20:39:40", "modified_by": "Admin"}},
            "2026-10-02": {"2": {"stav": "X", "obj": "A", "pov_obj": "A", "row_changed": "2026-10-01 18:30:00",
                                 "cas_pipnutia": "2026-10-01 18:30:00", "modified_by": "Rodic-7", "modified_from": "EdupageAppDataWidget::akcia_menuEvidence"}},
            "2026-10-05": {"2": {"stav": "A", "obj": "A", "pov_obj": "A", "row_changed": "2026-08-31 20:39:40", "modified_by": "Admin"}},
        },
        "20": {
            "2026-10-01": {"2": {"stav": "A", "obj": "A", "pov_obj": "A", "row_changed": "2026-08-31 20:39:40", "modified_by": "Admin"}},
            "2026-10-02": {"2": {"stav": "A", "obj": "A", "pov_obj": "A", "row_changed": "2026-08-31 20:39:40", "modified_by": "Admin"}},
            "2026-10-05": {"2": {"stav": "A", "obj": "X", "pov_obj": "A", "row_changed": "2026-10-05 07:10:00", "modified_by": "Admin"}},
        },
    },
    "pricesAllStravnikovPoDnoch": {
        "10": {"1": {"2026-10-01": price_row(1, 5.5, 5.5), "2026-10-05": price_row(1, 5.5, 5.5)}},
        "20": {"4": {"2026-10-01": price_row(4, 4.1, 2.7), "2026-10-02": price_row(4, 4.1, 2.7), "2026-10-05": price_row(4, 4.1, 2.7)}},
    },
    "stravnikidPoplatkyAPlatby": {
        "10": {
            "stravnikid": 10, "kredit": 40.5, "prijate_spolu": 51.5,
            "platby_za_stravu": [{"platba_id": 1, "typ_platby": "pociatocny_stav", "suma": 10.0, "predpis_id": 5},
                                 {"platba_id": 2, "typ_platby": "viamoPB", "suma": 30.0, "predpis_id": 5},
                                 {"platba_id": 3, "typ_platby": "hotovost", "suma": 11.5, "predpis_id": 5}],
            "platby": [
                {"platba_id": 1, "typ_platby": "pociatocny_stav", "suma": 10.0, "datum_zuctovania": "2026-09-01",
                 "datum_zaevidovania": "2026-08-31 20:37:44", "zaevidoval_typ": "Admin", "predpis_id": 5, "predpis_meno": "Canteen",
                 "priradenie_suma": 10.0, "user": "Student1"},
                {"platba_id": 2, "typ_platby": "viamoPB", "paymethod": "CARD_PAY", "suma": 30.0, "datum_zuctovania": "2026-10-03",
                 "datum_zaevidovania": "2026-10-03 11:00:00", "zaevidoval_typ": "Ucitel", "zaevidoval_id": 34, "predpis_id": 5,
                 "predpis_meno": "Canteen", "priradenie_suma": 30.0, "user": "Student1"},
                {"platba_id": 3, "typ_platby": "hotovost", "suma": 11.5, "datum_zuctovania": "2026-09-14",
                 "datum_zaevidovania": "2026-09-14 11:35:36", "zaevidoval_typ": "Admin", "predpis_id": 5, "predpis_meno": "Canteen",
                 "priradenie_suma": 11.5, "user": "Student1"},
                {"platba_id": 4, "typ_platby": "hotovost", "suma": 13.0, "datum_zuctovania": "2026-10-14",
                 "datum_zaevidovania": "2026-10-14 11:35:36", "zaevidoval_typ": "Admin", "predpis_id": 6, "predpis_meno": "Music",
                 "priradenie_suma": 13.0, "user": "Student1"},
            ],
        },
        "20": {"stravnikid": 20, "kredit": -12.3, "prijate_spolu": 0, "platby_za_stravu": [], "platby": []},
        "30": {"stravnikid": 30, "kredit": 0, "prijate_spolu": 0, "platby_za_stravu": [], "platby": []},
    },
}


class CanteenTests(unittest.TestCase):
    def setUp(self):
        self.api = Edupage()
        self.api.is_logged_in = True
        self.api.subdomain = "example"
        self.api.data = {"userid": "Admin", "items": [], "userProps": {}}
        self.api.session = Mock()
        self.api.session.post.side_effect = self.post
        self.requests = []

    def post(self, url, data="", headers=None, **kwargs):
        form = dict(pair.split("=", 1) for pair in data.split("&"))
        self.requests.append(form)
        response = Mock()
        response.status_code = 200
        veci = json.loads(__import__("urllib.parse").parse.unquote_plus(form["veci"]))
        response.json.return_value = DETAIL if "evidenciaStravnikovPoDnoch" in veci else BASE
        return response

    def test_only_the_read_action_is_sent(self):
        self.api.get_canteen_month(2026, 10)
        self.assertEqual(len(self.requests), 2)
        for form in self.requests:
            self.assertEqual(form["akcia"], Canteen.ACTION)
        detail_veci = json.loads(__import__("urllib.parse").parse.unquote_plus(self.requests[1]["veci"]))
        self.assertEqual(detail_veci["evidenciaStravnikovPoDnoch"]["stravnici"], [20, 10, 30])
        self.assertEqual(detail_veci["pricesAllStravnikovPoDnoch"], {"from": "2026-10-01", "to": "2026-10-31", "stravnici": [20, 10, 30]})

    def test_boarders_and_payer_types(self):
        month = self.api.get_canteen_month(2026, 10)
        self.assertEqual((month.date_from, month.date_to, month.school_year), (date(2026, 10, 1), date(2026, 10, 31), 2026))
        self.assertEqual([b.boarder_id for b in month.boarders], [10, 20, 30])  # sorted by name
        adam, bea, tina = month.boarders
        self.assertEqual((adam.name, adam.user_id, adam.account_type, adam.is_active), ("Adam Example", "Student1", "Student", True))
        self.assertEqual((adam.balance, adam.balance_updated_at), (40.5, datetime(2026, 11, 10, 15, 59, 1)))
        self.assertEqual((adam.payer_type_id, bea.payer_type_id, tina.payer_type_id), (1, 4, None))
        self.assertEqual(bea.note, "nut allergy")
        self.assertEqual(bea.date_to, date(2027, 8, 31))
        self.assertFalse(tina.is_active)
        self.assertEqual(month.payer_types[4].name, "Subsidised")
        self.assertEqual(month.payer_types[1].prices, {1: 0.0, 2: 5.5})
        self.assertEqual(month.holidays[0].name, "autumn break")
        self.assertEqual(month.holidays[0].date_from, date(2026, 10, 28))

    def test_meal_days_costs_and_subsidy(self):
        month = self.api.get_canteen_month(2026, 10)
        self.assertEqual(len(month.meal_days), 6)
        self.assertEqual(month.school_days, [date(2026, 10, 1), date(2026, 10, 2), date(2026, 10, 5)])
        self.assertEqual((month.portions, month.cost, month.boarder_cost, month.subsidy), (5, 23.3, 19.1, 4.2))

        signed_off = next(d for d in month.meal_days if d.boarder_id == 10 and d.date == date(2026, 10, 2))
        self.assertTrue(signed_off.is_signed_off)
        self.assertEqual((signed_off.portions, signed_off.cost, signed_off.boarder_cost), (0, 0.0, 0.0))
        self.assertEqual(signed_off.changed_by, "Rodic-7")
        self.assertEqual(signed_off.changed_at, datetime(2026, 10, 1, 18, 30, 0))

        subsidised = next(d for d in month.meal_days if d.boarder_id == 20 and d.date == date(2026, 10, 1))
        self.assertEqual((subsidised.cost, subsidised.boarder_cost, subsidised.subsidy, subsidised.payer_type_id), (4.1, 2.7, 1.4, 4))
        self.assertEqual(subsidised.meal_id, 2)

        # the canteen's own totals agree with the per-day data
        totals = month.totals_by_payer_type
        self.assertEqual({k: (v.portions, v.cost, v.boarder_cost, v.subsidy, v.boarders) for k, v in totals.items()},
                         {1: (2, 11.0, 11.0, 0.0, 1), 4: (3, 12.3, 8.1, 4.2, 1)})
        self.assertEqual(sum(v.portions for v in totals.values()), month.portions)
        self.assertEqual(month.daily_counts[date(2026, 10, 1)], {2: {"A": {1: 1, 4: 1}}})

    def test_changes_and_payments(self):
        month = self.api.get_canteen_month(2026, 10)
        self.assertEqual([(c.boarder_id, c.date, c.from_menu, c.to_menu, c.source) for c in month.changes],
                         [(10, date(2026, 10, 2), "A", "X", "EdupageAppDataWidget"), (20, date(2026, 10, 5), None, "A", "denDlg")])
        self.assertTrue(month.changes[0].is_sign_off)

        # payments: only the canteen plan, no duplicates, dated
        self.assertEqual([p.payment_id for p in month.payments], [1, 3, 2])
        card = month.payments[2]
        self.assertEqual((card.boarder_id, card.date, card.amount, card.type, card.method, card.registered_by),
                         (10, date(2026, 10, 3), 30.0, "viamoPB", "CARD_PAY", "Ucitel34"))
        self.assertTrue(month.payments[0].is_opening_balance)
        self.assertEqual(month.paid, 30.0)
        self.assertEqual([p.payment_id for p in month.payments_for(10)], [2])
        self.assertEqual([p.payment_id for p in month.payments_for(10, in_month=False)], [1, 3, 2])

    def test_boarder_summaries(self):
        month = self.api.get_canteen_month(2026, 10)
        adam = month.summary(10)
        self.assertEqual((adam.portions, adam.cost, adam.boarder_cost, adam.subsidy, adam.paid), (2, 11.0, 11.0, 0.0, 30.0))
        self.assertEqual(adam.days_ordered, [date(2026, 10, 1), date(2026, 10, 5)])
        self.assertEqual(adam.days_signed_off, [date(2026, 10, 2)])
        self.assertEqual(len(adam.changes), 1)
        bea = month.summary(20)
        self.assertEqual((bea.portions, bea.cost, bea.boarder_cost, bea.subsidy, bea.paid, bea.boarder.balance), (3, 12.3, 8.1, 4.2, 0.0, -12.3))
        self.assertEqual([s.boarder.boarder_id for s in month.summaries(active_only=True)], [10, 20])
        self.assertIsNone(month.summary(99))

    def test_errors(self):
        self.api.session.post.side_effect = None
        self.api.session.post.return_value.status_code = 200
        self.api.session.post.return_value.json.return_value = {"error": "no rights"}
        with self.assertRaises(RequestError):
            self.api.get_canteen_month(2026, 10)
        self.api.session.post.return_value.json.side_effect = ValueError("not json")
        with self.assertRaises(MissingDataException):
            self.api.get_canteen_month(2026, 10)


if __name__ == "__main__":
    unittest.main()
