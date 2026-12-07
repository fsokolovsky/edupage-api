"""Find canteen payments recorded twice and delete them one at a time.

    python examples/delete_canteen_payment.py 2025            # list candidates, read only
    python examples/delete_canteen_payment.py 2025 PAYMENT_ID  # show the plan, ask, delete

The first argument is the school year the payment is in (2025 = 2025/26).
Signs in with EDUPAGE_ADMIN_USERNAME, EDUPAGE_ADMIN_PASSWORD and
EDUPAGE_ADMIN_SUBDOMAIN. A deleted record is saved next to where you run it.
"""

import json
import os
import sys

from edupage_api import Edupage
from edupage_api.exceptions import ChangeNotAllowedError

sys.stdout.reconfigure(encoding="utf-8")

if len(sys.argv) not in (2, 3):
    sys.exit(__doc__)
school_year = int(sys.argv[1])

with Edupage() as edupage:
    two_factor = edupage.login(
        os.environ["EDUPAGE_ADMIN_USERNAME"],
        os.environ["EDUPAGE_ADMIN_PASSWORD"],
        os.environ["EDUPAGE_ADMIN_SUBDOMAIN"],
    )
    if two_factor is not None:
        two_factor.finish_with_code(input("Two-factor code: ").strip())

    if len(sys.argv) == 2:
        plans = edupage.find_duplicate_canteen_payments(school_year)
        print(f"{'ID':>6}  {'name':30} {'amount':>8}  entered     (stays: the other payment of the same amount)")
        for plan in plans:
            twin = plan.matching_payments[0]
            print(f"{plan.payment.payment_id:>6}  {plan.boarder.name:30} {plan.payment.amount:8.2f}  "
                  f"{plan.payment.registered_at:%d.%m.%Y}  (stays: {twin.type} of {twin.date:%d.%m.%Y})")
        print(f"{len(plans)} candidates, {sum(p.payment.amount for p in plans):.2f} in total")
        sys.exit()

    payment_id = int(sys.argv[2])
    try:
        plan = edupage.plan_delete_canteen_payment(school_year, payment_id)
    except ChangeNotAllowedError as error:
        sys.exit(f"{error}\nNothing changed. Use an ID from the first column of the list (run with the year only).")
    print(plan.describe())
    if input(f"\nType {payment_id} to delete it, anything else to stop: ").strip() != str(payment_id):
        sys.exit("Nothing changed.")

    backup = f"deleted_payment_{school_year}_{payment_id}.json"
    with open(backup, "w", encoding="utf-8") as file:
        json.dump(plan.payment.raw, file, ensure_ascii=False, indent=1)

    result = edupage.delete_canteen_payment(school_year, payment_id, plan.token)
    print("Deleted." if result.verified else "NOT VERIFIED: the payment is still listed, check EduPage.")
    print(f"Credit in {school_year}: {plan.boarder.balance} -> {result.balance}")
    print(f"Credit now: {plan.current_balance} -> {result.current_balance}")
    print(f"The deleted record is in {backup}")
