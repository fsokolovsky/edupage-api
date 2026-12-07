"""Changes to the school canteen's data, always in two steps.

First ask for a plan (:meth:`CanteenChanges.plan_delete_payment`): it only
reads, and says what would change. Show it to the person who decides. Only then
apply it (:meth:`CanteenChanges.delete_payment`) with the plan's ``token``.
Applying reads the data again and refuses if the record is no longer what the
plan showed, sends one change, and reads once more to check the result.

The token ties the change to what was shown; it cannot tell whether a person
agreed. A program that lets an agent call these methods has to ask for that
approval itself.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import date

from edupage_api.canteen import Boarder, Canteen, CanteenMonth, CanteenPayment
from edupage_api.exceptions import (
    ChangeNotAllowedError,
    ChangePlanOutdatedError,
    RequestError,
)
from edupage_api.module import Module, ModuleHelper

# Payment types typed in by the school. Everything else arrived from a bank or
# a payment gateway (or is the carried over balance) and is left alone.
DELETABLE_PAYMENT_TYPES = ("hotovost",)


@dataclass
class PaymentDeletionPlan:
    school_year: int  # 2025 = school year 2025/26
    payment: CanteenPayment
    boarder: Boarder  # `balance` is the boarder's credit in `school_year`
    current_balance: float | None  # the boarder's credit in the running school year
    # Payments of the same boarder and amount in the following school year:
    # what suggests that this one was recorded twice.
    matching_payments: list[CanteenPayment]
    token: str

    def describe(self) -> str:
        p = self.payment
        lines = [
            f"Delete payment #{p.payment_id} of {self.boarder.name}: {p.amount:.2f} "
            f"({p.type}, dated {p.date}), school year {self.school_year}/{(self.school_year + 1) % 100:02d}.",
            f"Credit in that school year now: {self.boarder.balance:.2f}; "
            f"without the payment it should be {self.boarder.balance - p.amount:.2f}.",
        ]
        if self.current_balance is not None:
            lines.append(f"Credit in the running school year now: {self.current_balance:.2f}.")
        for twin in self.matching_payments:
            lines.append(f"Same amount also recorded as #{twin.payment_id} ({twin.type}, dated {twin.date}).")
        if not self.matching_payments:
            lines.append("WARNING: no other payment of this amount found; this may be the only record of the money.")
        return "\n".join(lines)


@dataclass
class PaymentDeletionResult:
    plan: PaymentDeletionPlan  # `plan.payment.raw` is the deleted record
    verified: bool  # the payment is gone when read back
    balance: float | None  # credit in the school year of the payment, afterwards
    current_balance: float | None  # credit in the running school year, afterwards


class CanteenChanges(Module):
    ACTION_DELETE_PAYMENT = "zmazPlatbu"

    def _school_year_end(self, school_year: int) -> CanteenMonth:
        """The August of a school year: carries the year's payments and credits."""
        return Canteen(self.edupage).get_canteen_month(school_year + 1, 8)

    def _next_year_start(self, school_year: int) -> CanteenMonth:
        """The September after a school year: carries the next year's payments."""
        return Canteen(self.edupage).get_canteen_month(school_year + 1, 9)

    def _current(self) -> CanteenMonth:
        today = date.today()
        return Canteen(self.edupage).get_canteen_month(today.year, today.month)

    @staticmethod
    def _balance(month: CanteenMonth | None, boarder_id: int) -> float | None:
        boarder = month.boarder(boarder_id) if month is not None else None
        return boarder.balance if boarder is not None else None

    @staticmethod
    def _matches(payment: CanteenPayment, school_year: int, later: CanteenMonth) -> list[CanteenPayment]:
        # Only around the turn of the year, where a bill for the summer lands.
        first = date(school_year + 1, 8, 1)
        last = date(school_year + 1, 9, 30)
        return [
            other
            for other in later.payments
            if other.boarder_id == payment.boarder_id
            and other.payment_id != payment.payment_id
            and not other.is_opening_balance
            and other.assigned_amount == payment.assigned_amount
            and other.date is not None
            and first <= other.date <= last
        ]

    def _token(self, school_year: int, payment: CanteenPayment) -> str:
        state = [
            self.edupage.subdomain,
            self.ACTION_DELETE_PAYMENT,
            school_year,
            payment.payment_id,
            payment.boarder_id,
            payment.amount,
            payment.assigned_amount,
            payment.type,
            str(payment.date),
            payment.raw.get("row_changed"),
        ]
        return hashlib.sha256(json.dumps(state).encode()).hexdigest()[:16]

    @ModuleHelper.logged_in
    def find_duplicate_payments(self, school_year: int) -> list[PaymentDeletionPlan]:
        """Cash payments of `school_year` entered after it ended whose amount
        the same boarder also paid around the start of the next one. Read only;
        these are candidates for a person to check, not proven mistakes."""
        old = self._school_year_end(school_year)
        later = self._next_year_start(school_year)
        current = self._current()
        plans = []
        for payment in old.payments:
            boarder = old.boarder(payment.boarder_id)
            if (
                boarder is None
                or payment.type not in DELETABLE_PAYMENT_TYPES
                or payment.registered_at is None
                or payment.registered_at.date() <= date(school_year + 1, 8, 31)
            ):
                continue
            matches = self._matches(payment, school_year, later)
            if matches:
                plans.append(
                    PaymentDeletionPlan(
                        school_year,
                        payment,
                        boarder,
                        self._balance(current, payment.boarder_id),
                        matches,
                        self._token(school_year, payment),
                    )
                )
        return sorted(plans, key=lambda plan: (plan.boarder.name, plan.payment.payment_id))

    @ModuleHelper.logged_in
    def plan_delete_payment(self, school_year: int, payment_id: int) -> PaymentDeletionPlan:
        """Describe the deletion of a canteen payment. Changes nothing."""
        old = self._school_year_end(school_year)
        if old.school_year != school_year:
            raise ChangeNotAllowedError(f"Edupage returned school year {old.school_year}, not {school_year}")
        found = [p for p in old.payments if p.payment_id == payment_id]
        if len(found) != 1:
            raise ChangeNotAllowedError(
                f"Payment {payment_id} is {'not' if not found else 'listed more than once'} "
                f"among the canteen payments of {school_year}"
            )
        payment = found[0]
        if payment.type not in DELETABLE_PAYMENT_TYPES:
            raise ChangeNotAllowedError(
                f"Payment {payment_id} is of type {payment.type!r}; only {', '.join(DELETABLE_PAYMENT_TYPES)} can be deleted"
            )
        if payment.amount != payment.assigned_amount:
            raise ChangeNotAllowedError(
                f"Only {payment.assigned_amount:.2f} of payment {payment_id} ({payment.amount:.2f}) belongs to the "
                "canteen; deleting it would also change other fees"
            )
        boarder = old.boarder(payment.boarder_id)
        if boarder is None:
            raise ChangeNotAllowedError(f"Boarder {payment.boarder_id} of payment {payment_id} is unknown")
        later = self._next_year_start(school_year)
        return PaymentDeletionPlan(
            school_year,
            payment,
            boarder,
            self._balance(self._current(), payment.boarder_id),
            self._matches(payment, school_year, later),
            self._token(school_year, payment),
        )

    @ModuleHelper.logged_in
    def delete_payment(self, school_year: int, payment_id: int, confirm: str) -> PaymentDeletionResult:
        """Delete a canteen payment that `plan_delete_payment` described.

        There is no undo: to restore it, record the payment again from
        `result.plan.payment`.

        Raises:
            ChangePlanOutdatedError: `confirm` is not the token of the payment
                as it is now. Nothing was sent.
            ChangeNotAllowedError: The payment may not be deleted. Nothing was sent.
            RequestError: EduPage rejected the change or its answer was not
                understood; check the payment before trying again.
        """
        plan = self.plan_delete_payment(school_year, payment_id)
        if confirm != plan.token:
            raise ChangePlanOutdatedError(
                "The confirmation does not match the payment as it is now; make a new plan"
            )

        user_id = str(self.edupage.data.get("userid") or "")
        response = self.edupage.session.post(
            f"https://{self.edupage.subdomain}.edupage.org/platby/",
            data={
                "akcia": self.ACTION_DELETE_PAYMENT,
                "schoolYear": str(school_year),
                "platba_id": str(payment_id),
                "ucitel_id": user_id[len("Ucitel"):] if user_id.startswith("Ucitel") else "",
            },
        )
        if response.status_code != 200:
            raise RequestError(f"Edupage returned an error: status={response.status_code}")
        try:
            answer = response.json()
        except ValueError:
            raise RequestError("Edupage did not confirm the deletion (non-JSON answer)") from None
        if not isinstance(answer, dict) or answer.get("error") != "":
            error = answer.get("error") if isinstance(answer, dict) else answer
            raise RequestError(f"Edupage did not confirm the deletion: {error!r}")

        old = self._school_year_end(school_year)
        return PaymentDeletionResult(
            plan,
            all(p.payment_id != payment_id for p in old.payments),
            self._balance(old, plan.payment.boarder_id),
            self._balance(self._current(), plan.payment.boarder_id),
        )
