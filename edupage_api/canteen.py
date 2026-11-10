"""The school canteen as its administrator sees it (the EduPage "Školská
jedáleň" module, ``/menu/`` on an admin or teacher account with canteen
rights): boarders, who ate what on which day, what it cost, who paid and the
monthly totals the canteen's own reports are built from.

EduPage's canteen pages and printed reports all read their data with one
request, ``POST /menu/`` with ``akcia=getUdaje`` and a JSON list of the data
sets wanted. This module sends only that request (`Canteen.ACTION`); it never
writes, never triggers EduPage's balance recalculation and never orders or
signs off a meal.

What the data means (observed on a Slovak kindergarten; verified against the
canteen's own monthly totals):

* a boarder (``stravník``) is a student or a teacher with a canteen record;
* a payer type (``typ platiteľa``) carries the price of each meal; a boarder
  is assigned a payer type for a period; a state subsidy, when any, lowers
  what the boarder pays (``cost`` is the full price, ``boarder_cost`` what the
  boarder pays, the difference is the subsidy);
* every boarder has a standing weekly order; a day's resolved state is "A"
  (menu A ordered) or "X" (signed off), with the sign-off itself recorded as
  a `MealChange` by the parent, a teacher or an excuse note;
* payments are the ones assigned to the canteen's payment plan, each with
  its date; `Boarder.balance` is EduPage's current running balance of the
  boarder (as of `balance_updated_at`), not a month-end figure.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from edupage_api.exceptions import MissingDataException, RequestError
from edupage_api.module import Module, ModuleHelper
from edupage_api.utils import RequestUtil

_DATETIME_FORMAT = "%Y-%m-%d %H:%M:%S"


def _parse_date(value) -> date | None:
    if not isinstance(value, str) or len(value) < 10:
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


def _parse_datetime(value) -> datetime | None:
    if not isinstance(value, str):
        return None
    return ModuleHelper.strptime_or_none(value, _DATETIME_FORMAT)


def _money(value) -> float:
    try:
        return round(float(value or 0), 2)
    except (TypeError, ValueError):
        return 0.0


def _account_type(user_id) -> str | None:
    if not isinstance(user_id, str):
        return None
    for prefix in ("Student", "Ucitel", "Rodic", "Admin"):
        if user_id.startswith(prefix):
            return prefix
    return None


@dataclass
class PayerType:
    """A price list: what a boarder of this type pays for each meal."""

    type_id: int
    name: str
    prices: dict[int, float]  # meal id (1 snack, 2 lunch, 3 afternoon snack...) -> price
    raw: dict = field(repr=False)

    @staticmethod
    def parse(type_id, data: dict) -> PayerType | None:
        parsed_id = ModuleHelper.parse_int(data.get("typ_platitela") if data.get("typ_platitela") is not None else type_id)
        if parsed_id is None:
            return None
        prices = {}
        for meal_id, price in (data.get("ceny_jedal") or {}).items():
            meal = ModuleHelper.parse_int(meal_id)
            if meal is not None:
                prices[meal] = _money(price)
        return PayerType(parsed_id, str(data.get("nazov") or ""), prices, data)


@dataclass
class Boarder:
    boarder_id: int
    user_id: str | None  # EduPage account, e.g. "Student1234" or "Ucitel-5"
    account_type: str | None  # "Student", "Ucitel"...
    name: str
    first_name: str | None
    last_name: str | None
    class_name: str | None
    birthdate: date | None
    is_active: bool
    date_from: date | None  # boarding since
    date_to: date | None  # boarding until
    balance: float  # EduPage's current credit; negative means the boarder owes
    balance_updated_at: datetime | None
    payer_type_id: int | None  # the type assigned in the requested month
    note: str | None
    raw: dict = field(repr=False)

    @staticmethod
    def parse(data: dict, payer_type_id: int | None) -> Boarder | None:
        boarder_id = ModuleHelper.parse_int(data.get("stravnikid"))
        if boarder_id is None:
            return None
        first = data.get("meno") or None
        last = data.get("priezvisko") or None
        name = data.get("fullName") or " ".join(part for part in (first, last) if part)
        user_id = data.get("user") or None
        return Boarder(
            boarder_id,
            user_id,
            data.get("typ") or _account_type(user_id),
            str(name),
            first,
            last,
            data.get("trieda") or None,
            _parse_date(data.get("birthdate")),
            str(data.get("active")) == "1",
            _parse_date(data.get("datefrom")),
            _parse_date(data.get("dateto")),
            _money(data.get("kredit")),
            _parse_datetime(data.get("lastKreditUpdate")),
            payer_type_id,
            data.get("poznamka") or None,
            data,
        )


@dataclass
class MealDay:
    """One meal of one boarder on one day, as the canteen resolved it."""

    boarder_id: int
    date: date
    meal_id: int  # 1 snack, 2 lunch, 3 afternoon snack (EduPage's jedlo id)
    state: str  # "A", "B"... = that menu was ordered; "X" = signed off
    standing_order: str | None  # the weekly order for that weekday ("A", "X"...)
    payer_type_id: int | None
    portions: int  # 0 when signed off
    cost: float  # full price
    boarder_cost: float  # what the boarder pays (after subsidy)
    changed_by: str | None  # account that last changed the day
    changed_at: datetime | None
    raw: dict = field(repr=False)

    @property
    def is_ordered(self) -> bool:
        return self.state != "X" and self.portions > 0

    @property
    def is_signed_off(self) -> bool:
        return self.state == "X"

    @property
    def subsidy(self) -> float:
        return round(self.cost - self.boarder_cost, 2)


@dataclass
class MealChange:
    """A change of a boarder's order on a day (a sign-off, a sign-on)."""

    boarder_id: int
    date: date
    meal_id: int
    from_menu: str | None  # e.g. "A"
    to_menu: str | None  # "X" = signed off
    changed_by: str | None  # "Rodic-12", "Ucitel34", "Admin"
    changed_at: datetime | None
    source: str | None  # EduPage's origin: "app", "web", "ospr" (excuse note), "denDlg"...
    raw: dict = field(repr=False)

    @property
    def is_sign_off(self) -> bool:
        return self.to_menu == "X"

    @staticmethod
    def parse(data: dict) -> MealChange | None:
        boarder_id = ModuleHelper.parse_int(data.get("stravnikid"))
        day = _parse_date(data.get("den"))
        meal_id = ModuleHelper.parse_int(data.get("jedlo_dna"))
        if boarder_id is None or day is None or meal_id is None:
            return None
        code = str(data.get("porad_cislo") or "")
        from_menu = code[0] if len(code) >= 2 else None
        to_menu = code[-1] if code else None
        return MealChange(
            boarder_id,
            day,
            meal_id,
            from_menu,
            to_menu,
            data.get("modified_by") or None,
            _parse_datetime(data.get("cas_pipnutia")) or _parse_datetime(data.get("row_changed")),
            (str(data.get("modified_from")).split("::")[0] if data.get("modified_from") else None),
            data,
        )


@dataclass
class CanteenPayment:
    """A payment assigned to the canteen's payment plan."""

    payment_id: int
    boarder_id: int
    user_id: str | None
    date: date | None  # EduPage's settlement date (datum_zuctovania)
    registered_at: datetime | None
    amount: float
    assigned_amount: float  # the part assigned to the canteen plan
    type: str | None  # "hotovost", "viamoPB", "bankovy prevod", "pociatocny_stav"...
    method: str | None  # "CARD_PAY", "BANK", "GOOGLE_PAY"... when paid online
    plan_id: int | None
    plan_name: str | None
    registered_by: str | None
    raw: dict = field(repr=False)

    @property
    def is_opening_balance(self) -> bool:
        return self.type == "pociatocny_stav"

    @staticmethod
    def parse(data: dict, boarder_id: int) -> CanteenPayment | None:
        payment_id = ModuleHelper.parse_int(data.get("platba_id"))
        if payment_id is None:
            return None
        registered_by = data.get("zaevidoval_typ")
        if data.get("zaevidoval_id") not in (None, ""):
            registered_by = f"{registered_by or ''}{data.get('zaevidoval_id')}"
        return CanteenPayment(
            payment_id,
            boarder_id,
            data.get("user") or None,
            _parse_date(data.get("datum_zuctovania")) or _parse_date(data.get("datum_zaplatenia")),
            _parse_datetime(data.get("datum_zaevidovania")),
            _money(data.get("suma")),
            _money(data.get("priradenie_suma") if data.get("priradenie_suma") is not None else data.get("suma")),
            data.get("typ_platby") or None,
            data.get("paymethod") or None,
            ModuleHelper.parse_int(data.get("predpis_id")),
            data.get("predpis_meno") or None,
            registered_by or None,
            data,
        )


@dataclass
class PayerTypeTotals:
    """The month's totals of one payer type, as EduPage computes them."""

    type_id: int
    boarders: int
    portions: int
    cost: float
    boarder_cost: float
    raw: dict = field(repr=False)

    @property
    def subsidy(self) -> float:
        return round(self.cost - self.boarder_cost, 2)


@dataclass
class Holiday:
    name: str
    date_from: date | None
    date_to: date | None


@dataclass
class BoarderMonth:
    """One boarder's month: what was ordered, what it cost, what was paid."""

    boarder: Boarder
    meal_days: list[MealDay]
    changes: list[MealChange]
    payments: list[CanteenPayment]  # payments dated in the month

    @property
    def portions(self) -> int:
        return sum(d.portions for d in self.meal_days)

    @property
    def days_ordered(self) -> list[date]:
        return sorted({d.date for d in self.meal_days if d.is_ordered})

    @property
    def days_signed_off(self) -> list[date]:
        return sorted({d.date for d in self.meal_days if d.is_signed_off})

    @property
    def cost(self) -> float:
        return round(sum(d.cost for d in self.meal_days), 2)

    @property
    def boarder_cost(self) -> float:
        return round(sum(d.boarder_cost for d in self.meal_days), 2)

    @property
    def subsidy(self) -> float:
        return round(self.cost - self.boarder_cost, 2)

    @property
    def paid(self) -> float:
        return round(sum(p.assigned_amount for p in self.payments if not p.is_opening_balance), 2)


@dataclass
class CanteenMonth:
    year: int
    month: int
    date_from: date
    date_to: date
    school_year: int | None
    boarders: list[Boarder]
    payer_types: dict[int, PayerType]
    meal_days: list[MealDay]  # by boarder, date, meal
    changes: list[MealChange]  # oldest first
    payments: list[CanteenPayment]  # all payments on the canteen plan EduPage returned, any date
    totals_by_payer_type: dict[int, PayerTypeTotals]
    holidays: list[Holiday]
    # ordered portions per day -> meal id -> menu -> payer type id -> count
    daily_counts: dict[date, dict[int, dict[str, dict[int, int]]]]
    raw: dict = field(repr=False)

    def boarder(self, boarder_id: int) -> Boarder | None:
        return next((b for b in self.boarders if b.boarder_id == boarder_id), None)

    @property
    def school_days(self) -> list[date]:
        """Days on which at least one meal was ordered."""
        return sorted({d.date for d in self.meal_days if d.is_ordered})

    def meal_days_for(self, boarder_id: int) -> list[MealDay]:
        return [d for d in self.meal_days if d.boarder_id == boarder_id]

    def payments_for(self, boarder_id: int, in_month: bool = True) -> list[CanteenPayment]:
        return [
            p
            for p in self.payments
            if p.boarder_id == boarder_id
            and (not in_month or (p.date is not None and self.date_from <= p.date <= self.date_to))
        ]

    def summary(self, boarder_id: int) -> BoarderMonth | None:
        boarder = self.boarder(boarder_id)
        if boarder is None:
            return None
        return BoarderMonth(
            boarder,
            self.meal_days_for(boarder_id),
            [c for c in self.changes if c.boarder_id == boarder_id],
            self.payments_for(boarder_id),
        )

    def summaries(self, active_only: bool = False) -> list[BoarderMonth]:
        result = []
        for boarder in self.boarders:
            if active_only and not boarder.is_active:
                continue
            summary = self.summary(boarder.boarder_id)
            if summary is not None:
                result.append(summary)
        return result

    @property
    def portions(self) -> int:
        return sum(d.portions for d in self.meal_days)

    @property
    def cost(self) -> float:
        return round(sum(d.cost for d in self.meal_days), 2)

    @property
    def boarder_cost(self) -> float:
        return round(sum(d.boarder_cost for d in self.meal_days), 2)

    @property
    def subsidy(self) -> float:
        return round(self.cost - self.boarder_cost, 2)

    @property
    def paid(self) -> float:
        """Payments dated in the month (opening balances excluded)."""
        return round(
            sum(
                p.assigned_amount
                for p in self.payments
                if not p.is_opening_balance and p.date is not None and self.date_from <= p.date <= self.date_to
            ),
            2,
        )


class Canteen(Module):
    # The only action this module ever sends to /menu/ (read only).
    ACTION = "getUdaje"

    @ModuleHelper.logged_in
    def get_canteen_month(self, year: int, month: int) -> CanteenMonth:
        date_from = date(year, month, 1)
        date_to = (date_from.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
        school_year = year if month >= 9 else year - 1
        period = {"plati_od": date_from.isoformat(), "plati_do": date_to.isoformat()}

        base = self._fetch(
            {
                "setChosenYearFromDate": period["plati_od"],
                "currentSchoolYear": True,
                "stravnici": dict(period),
                "typy_platitelov": dict(period),
                "typy_platitelov_stravnikov": dict(period),
                "evidencia": dict(period),
                "mimo": dict(period),
                "prehlad": dict(period),
                "pricesPoTypochPlatitelov": {"from": period["plati_od"], "to": period["plati_do"]},
                "predpisyIDS": {},
            },
            "strava_prehlad.nacitajUdaje",
        )
        boarder_ids = [
            row.get("stravnikid")
            for row in base.get("stravnici") or []
            if isinstance(row, dict) and row.get("stravnikid") is not None
        ]
        detail = self._fetch(
            {
                "setChosenYearFromDate": period["plati_od"],
                "evidenciaStravnikovPoDnoch": dict(period, stravnici=boarder_ids),
                "pricesAllStravnikovPoDnoch": {"from": period["plati_od"], "to": period["plati_do"], "stravnici": boarder_ids},
                "stravnikidPoplatkyAPlatby": dict(period, stravnici=boarder_ids, realneData=True),
            },
            "strava_tlac.js/_nacitajUdajePreVyberTlaceASetDiv(co_tlacim=\"absencie\")",
        )
        school_year = ModuleHelper.parse_int(base.get("chosenSchoolYear")) or school_year
        return self.parse(year, month, date_from, date_to, school_year, base, detail)

    def _fetch(self, veci: dict, caller: str) -> dict:
        request_url = f"https://{self.edupage.subdomain}.edupage.org/menu/"
        response = self.edupage.session.post(
            request_url,
            data=RequestUtil.encode_form_data(
                {"akcia": self.ACTION, "veci": json.dumps(veci), "volal": caller}
            ),
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        if response.status_code != 200:
            raise RequestError(f"Edupage returned an error: status={response.status_code}")
        try:
            data = response.json()
        except ValueError:
            raise MissingDataException(
                "Edupage did not return canteen data (no canteen module or no admin rights?)"
            )
        if not isinstance(data, dict):
            raise MissingDataException("Unexpected canteen response from Edupage")
        if data.get("error"):
            raise RequestError(f"Edupage reported an error: {data.get('error')}")
        return data

    @staticmethod
    def parse(year: int, month: int, date_from: date, date_to: date, school_year: int | None,
              base: dict, detail: dict) -> CanteenMonth:
        payer_types: dict[int, PayerType] = {}
        for setting in base.get("typy_platitelov") or []:
            values = setting.get("hodnota") if isinstance(setting, dict) else None
            if isinstance(values, str):
                try:
                    values = json.loads(values)
                except ValueError:
                    values = None
            for type_id, data in (values or {}).items() if isinstance(values, dict) else ():
                if isinstance(data, dict):
                    payer_type = PayerType.parse(type_id, data)
                    if payer_type is not None:
                        payer_types[payer_type.type_id] = payer_type

        # payer type assigned to a boarder in the month (latest overlapping assignment)
        assignment: dict[int, tuple[date, int]] = {}
        for row in base.get("typy_platitelov_stravnikov") or []:
            if not isinstance(row, dict) or row.get("stav") not in (None, "o"):
                continue
            boarder_id = ModuleHelper.parse_int(row.get("stravnikid"))
            type_id = ModuleHelper.parse_int(row.get("typ_platitela"))
            valid_from = _parse_date(row.get("plati_od")) or date.min
            valid_to = _parse_date(row.get("plati_do")) or date.max
            if boarder_id is None or type_id is None or valid_from > date_to or valid_to < date_from:
                continue
            if boarder_id not in assignment or assignment[boarder_id][0] <= valid_from:
                assignment[boarder_id] = (valid_from, type_id)

        boarders = []
        for row in base.get("stravnici") or []:
            if not isinstance(row, dict):
                continue
            boarder_id = ModuleHelper.parse_int(row.get("stravnikid"))
            boarder = Boarder.parse(row, assignment.get(boarder_id, (None, None))[1] if boarder_id is not None else None)
            if boarder is not None:
                boarders.append(boarder)
        boarders.sort(key=lambda b: ((b.last_name or b.name or "").lower(), (b.first_name or "").lower(), b.boarder_id))

        # resolved day states + prices
        prices = detail.get("pricesAllStravnikovPoDnoch") or {}
        meal_days: list[MealDay] = []
        for boarder_key, days in (detail.get("evidenciaStravnikovPoDnoch") or {}).items():
            boarder_id = ModuleHelper.parse_int(boarder_key)
            if boarder_id is None or not isinstance(days, dict):
                continue
            boarder_prices = prices.get(str(boarder_key)) if isinstance(prices, dict) else None
            for day_key, meals in days.items():
                day = _parse_date(day_key)
                if day is None or not isinstance(meals, dict):
                    continue
                # the day's price row sits under the payer type the boarder had that day
                price_row = None
                payer_type_id = None
                for type_key, type_days in (boarder_prices or {}).items():
                    if isinstance(type_days, dict) and day_key in type_days:
                        price_row = type_days[day_key]
                        payer_type_id = ModuleHelper.parse_int(type_key)
                        break
                for meal_key, state in meals.items():
                    meal_id = ModuleHelper.parse_int(meal_key)
                    if meal_id is None or not isinstance(state, dict):
                        continue
                    meal_price = {}
                    if isinstance(price_row, dict):
                        meal_price = ((price_row.get("jedlo") or {}).get("jids") or {}).get(str(meal_id)) or {}
                        total = (price_row.get("jedlo") or {}).get("all") or {}
                        # the subsidy is only applied in "all"; spread it when the day has one meal
                        if len(((price_row.get("jedlo") or {}).get("jids") or {})) == 1 and total:
                            meal_price = dict(meal_price, stravnik=total.get("stravnik", meal_price.get("stravnik")))
                    portions = ModuleHelper.parse_int(meal_price.get("p")) or 0
                    meal_days.append(
                        MealDay(
                            boarder_id,
                            day,
                            meal_id,
                            str(state.get("stav") or ""),
                            state.get("obj") or None,
                            payer_type_id,
                            portions,
                            _money(meal_price.get("cena")),
                            _money(meal_price.get("stravnik")),
                            state.get("modified_by") or None,
                            _parse_datetime(state.get("cas_pipnutia")) or _parse_datetime(state.get("row_changed")),
                            dict(state, price=meal_price),
                        )
                    )
        meal_days.sort(key=lambda d: (d.boarder_id, d.date, d.meal_id))

        changes = [
            change
            for change in (MealChange.parse(row) for row in base.get("evidencia") or [] if isinstance(row, dict))
            if change is not None and date_from <= change.date <= date_to
        ]
        changes.sort(key=lambda c: (c.changed_at or datetime.min, c.boarder_id, c.date))

        plan_ids = {
            ModuleHelper.parse_int(k) for k in (base.get("predpisyIDS") or {}) if ModuleHelper.parse_int(k) is not None
        } if isinstance(base.get("predpisyIDS"), dict) else set()
        payments: list[CanteenPayment] = []
        seen: set[tuple[int, int]] = set()
        for boarder_key, row in (detail.get("stravnikidPoplatkyAPlatby") or {}).items():
            boarder_id = ModuleHelper.parse_int(boarder_key)
            if boarder_id is None or not isinstance(row, dict):
                continue
            canteen_payment_ids = {
                ModuleHelper.parse_int(p.get("platba_id")) for p in row.get("platby_za_stravu") or [] if isinstance(p, dict)
            }
            for payment_data in row.get("platby") or []:
                if not isinstance(payment_data, dict):
                    continue
                payment_id = ModuleHelper.parse_int(payment_data.get("platba_id"))
                plan_id = ModuleHelper.parse_int(payment_data.get("predpis_id"))
                if payment_id is None or (payment_id not in canteen_payment_ids and plan_id not in plan_ids):
                    continue
                if (boarder_id, payment_id) in seen:
                    continue
                seen.add((boarder_id, payment_id))
                payment = CanteenPayment.parse(payment_data, boarder_id)
                if payment is not None:
                    payments.append(payment)
        payments.sort(key=lambda p: (p.date or date.min, p.payment_id))

        totals: dict[int, PayerTypeTotals] = {}
        type_rows = (base.get("pricesPoTypochPlatitelov") or {}).get("typyArr") or []
        for type_row in type_rows:
            for type_key, data in (type_row.get("typCeny") or {}).items() if isinstance(type_row, dict) else ():
                type_id = ModuleHelper.parse_int(type_key)
                if type_id is None or not isinstance(data, dict):
                    continue
                meal: dict = data.get("jedlo") if isinstance(data.get("jedlo"), dict) else {}
                total: dict = meal.get("all") if isinstance(meal.get("all"), dict) else meal
                totals[type_id] = PayerTypeTotals(
                    type_id,
                    ModuleHelper.parse_int((data.get("pocetStravnikov") or {}).get("all")) or 0,
                    ModuleHelper.parse_int(total.get("p")) or 0,
                    _money(total.get("cena")),
                    _money(total.get("stravnik")),
                    data,
                )

        holidays = [
            Holiday(str(row.get("nazov") or ""), _parse_date(row.get("zaciatok")), _parse_date(row.get("koniec")))
            for row in base.get("mimo") or []
            if isinstance(row, dict)
        ]

        daily_counts: dict[date, dict[int, dict[str, dict[int, int]]]] = {}
        for day_key, meals in ((base.get("prehlad") or {}).get("prehlad") or {}).items():
            day = _parse_date(day_key)
            if day is None or not isinstance(meals, dict):
                continue
            for meal_key, menus in meals.items():
                meal_id = ModuleHelper.parse_int(meal_key)
                if meal_id is None or not isinstance(menus, dict):
                    continue
                for menu, data in menus.items():
                    by_type = {}
                    for type_key, counts in ((data or {}).get("typ_platitela") or {}).items():
                        type_id = ModuleHelper.parse_int(type_key)
                        count = ModuleHelper.parse_int((counts or {}).get("o")) if isinstance(counts, dict) else None
                        if type_id is not None and count is not None:
                            by_type[type_id] = count
                    daily_counts.setdefault(day, {}).setdefault(meal_id, {})[str(menu)] = by_type

        return CanteenMonth(
            year,
            month,
            date_from,
            date_to,
            school_year,
            boarders,
            payer_types,
            meal_days,
            changes,
            payments,
            totals,
            holidays,
            daily_counts,
            {"base": base, "detail": detail},
        )
