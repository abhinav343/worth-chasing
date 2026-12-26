"""The rules that no model can overrule. Pure functions: plan in, list of broken rules out.

Sources
  NPCI  UPI Consolidated Circular v1.0, 18 Sep 2026, s.12.8 row 5: one attempt and three retries,
        outside peak hours. Peak hours: 10:00-13:00 and 17:00-21:30.
  RBI   Digital Payments - E-mandate Framework, 21 Apr 2026, para 6(a): notice at least 24 hours before a debit.
        para 8(a): Rs 15,000 limit without extra authentication for most categories.
  OWN   this project's own limits, stricter than the law asks for.
"""
from dataclasses import dataclass
from datetime import datetime, time, timedelta

RETRIES, LINKS, CALLS = 3, 2, 1
PEAK = [(time(10, 0), time(13, 0)), (time(17, 0), time(21, 30))]
RETRYABLE = {"insufficient_funds", "bank_down"}


@dataclass(frozen=True)
class Case:
    id: str
    amount: int                      # rupees
    cause: str
    failed_at: datetime
    mandate_max: int = 15000
    mandate_active: bool = True
    retries: int = 0
    links: int = 0
    calls: int = 0
    paid: bool = False
    hold: str | None = None          # set by a customer reply, such as "says already paid"
    not_before: datetime | None = None   # a promised day
    busy_until: datetime | None = None   # the last action is still playing out
    debit_at: datetime | None = None     # a debit is planned for this time
    debit_pending: bool = False          # sent, and the bank hasn't answered yet


@dataclass(frozen=True)
class Plan:
    action: str                      # wait, retry_now, retry_payday, link, person
    amount: int = 0
    at: datetime | None = None
    notice_at: datetime | None = None


def is_peak(t: datetime) -> bool:
    return any(a <= t.time() < b for a, b in PEAK)


def check(case: Case, plan: Plan, now: datetime) -> list[dict]:
    """Every rule with its verdict, so the screen can show what passed as well as what failed."""
    out = []

    def rule(id, source, text, ok):
        out.append(dict(id=id, source=source, text=text, ok=bool(ok)))

    if plan.action == "wait":
        rule("wait", "OWN", "Waiting is always allowed", True)
        return out
    known = plan.action in ("retry_now", "retry_payday", "link", "person")
    rule("known", "OWN", "The action is one of the five we allow", known)
    rule("open", "OWN", "The money hasn't already arrived", not case.paid)
    rule("window", "OWN", "Within 30 days of the failed debit", now <= case.failed_at + timedelta(days=30))
    if plan.action != "person" or not case.hold:
        rule("busy", "OWN", "The last action has had time to work", case.busy_until is None or now >= case.busy_until)
    if plan.action != "person":
        rule("pending", "OWN", "No earlier debit is still waiting for the bank", not case.debit_pending)
        rule("hold", "OWN", "The customer hasn't asked us to stop or told us something a person must check", not case.hold)
        rule("exact", "OWN", "Asks for exactly what is owed", plan.amount == case.amount)
    if plan.action.startswith("retry"):
        at, notice = plan.at, plan.notice_at
        rule("cap", "NPCI", f"At most {RETRIES} retries after the first attempt", case.retries < RETRIES)
        rule("cause", "OWN", "A retry can fix this kind of failure", case.cause in RETRYABLE)
        rule("active", "RBI", "The mandate is still active", case.mandate_active)
        rule("limit", "RBI", "Within the mandate's limit", case.amount <= case.mandate_max)
        rule("time", "OWN", "The debit has a time, in the future", at is not None and at > now)
        rule("offpeak", "NPCI", "Outside peak hours (10:00-13:00, 17:00-21:30)", at is not None and not is_peak(at))
        rule("notice", "RBI", "The customer gets 24 hours' notice", at is not None and notice is not None
             and notice >= now and at - notice >= timedelta(hours=24))
        rule("promise", "OWN", "Not before the day the customer promised", at is not None
             and (case.not_before is None or at >= case.not_before))
    elif plan.action == "link":
        rule("links", "OWN", f"At most {LINKS} payment links", case.links < LINKS)
        rule("risk", "OWN", "Not a security decline", case.cause != "risk_declined")
        rule("hours", "OWN", "Messages only between 08:00 and 19:00", time(8) <= now.time() < time(19))
        rule("promise", "OWN", "Not before the day the customer promised",
             case.not_before is None or now >= case.not_before)
    elif plan.action == "person":
        rule("calls", "OWN", f"At most {CALLS} call from a person", case.calls < CALLS)
        rule("hours", "OWN", "Calls only between 08:00 and 19:00", time(8) <= now.time() < time(19))
    return out


def passes(case, plan, now):
    return all(r["ok"] for r in check(case, plan, now))


def next_debit_slot(earliest: datetime) -> datetime:
    """First permitted minute at or after `earliest`."""
    for a, b in PEAK:
        if a <= earliest.time() < b:
            return earliest.replace(hour=b.hour, minute=b.minute, second=0, microsecond=0)
    return earliest
