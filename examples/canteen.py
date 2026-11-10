from datetime import date

from edupage_api import Edupage

# The school canteen for its administrator: boarders, meals per day, costs,
# subsidy, sign-offs and payments for one month. Read only.
with Edupage() as edupage:
    edupage.login(
        "Admin username",
        "Password",
        "Subdomain of your school (SUBDOMAIN.edupage.org)",
    )

    today = date.today()
    month = edupage.get_canteen_month(today.year, today.month)

    print(f"{month.date_from:%B %Y}: {len(month.school_days)} cooking days, "
          f"{month.portions} portions, {month.cost:.2f} total, {month.subsidy:.2f} subsidised, {month.paid:.2f} paid")
    for type_id, totals in month.totals_by_payer_type.items():
        name = month.payer_types[type_id].name if type_id in month.payer_types else type_id
        print(f"  {name}: {totals.boarders} boarders, {totals.portions} portions, {totals.boarder_cost:.2f} to pay")

    print("\nBoarders:")
    for summary in month.summaries(active_only=True):
        b = summary.boarder
        print(f"  {b.name:28} {summary.portions:3} portions  {summary.boarder_cost:7.2f}  "
              f"paid {summary.paid:7.2f}  balance {b.balance:8.2f}  signed off {len(summary.days_signed_off)} days")
