"""Decide, check, then act. The model suggests, the gate can refuse, and the ledger records both."""
import time
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta

import numpy as np
import pandas as pd

from . import gate, replies
from .world import ACTIONS, CAUSES, ROUNDS, SECTORS

NAMES = dict(wait="Do nothing for now", retry_now="Retry the debit", retry_payday="Retry just after payday",
             link="Send a payment link", person="Ask a person to call")


@dataclass
class Live:
    case: gate.Case
    row: dict                        # what the business can see about this customer
    now: datetime
    round: int = 0
    proposal: dict | None = None
    status: str = "open"             # open, paid, closed
    used_events: set = field(default_factory=set)
    order: str | None = None         # the Razorpay order behind a planned debit
    order_due: float = 0             # real time when Razorpay allows that debit
    order_sent: bool = False
    link_id: str | None = None       # a real test link that may still be open


class Agent:
    def __init__(self, model, ledger, razorpay):
        self.model, self.ledger, self.rzp = model, ledger, razorpay
        self.mandate = None              # (customer, token) of a test mandate, if one was set up

    def _features(self, s):
        x = {k: v for k, v in s.row.items() if k not in ("bank", "amount", "bank_name", "sector_name")}
        x["log_amount"] = np.log(s.case.amount)
        x["days_to_payday"] = self._to_payday(s)
        x["retries"], x["links"], x["calls"] = s.case.retries, s.case.links, s.case.calls
        return pd.DataFrame([x])

    @staticmethod
    def _to_payday(s):
        return (s.row["payday_guess"] - s.row["due_day"] - s.round * 5) % 30

    def _plan(self, s, action):
        if action.startswith("retry"):
            days = 1 if action == "retry_now" else max(self._to_payday(s), 1)
            earliest = s.now + timedelta(days=days)
            if s.case.not_before:
                earliest = max(earliest, s.case.not_before)
            at = gate.next_debit_slot(earliest)
            return gate.Plan(action, s.case.amount, at, at - timedelta(hours=24))
        return gate.Plan(action, s.case.amount if action != "wait" else 0)

    def decide(self, s):
        self._look_up(s)
        if s.status != "open":
            raise ValueError("This case is closed")
        value = self.model.values(s.round, self._features(s), np.array([s.case.amount]))[0] * s.case.amount
        options = []
        for a, v in zip(ACTIONS, value):
            plan = self._plan(s, a)
            rules = gate.check(s.case, plan, s.now)
            fits = a != "retry_payday" or 0 < self._to_payday(s) < 5
            if not fits:
                rules.append(dict(id="payday", source="OWN", text="Payday falls in the next five days", ok=False))
            ok = all(r["ok"] for r in rules)
            # the pilot never tried forbidden actions, so an estimate for one would mean nothing
            options.append(dict(action=a, name=NAMES[a], extra=round(float(v - value[0])) if ok else None, ok=ok,
                                rules=rules, at=plan.at, notice_at=plan.notice_at, plan=plan))
        if s.case.hold and s.case.calls < gate.CALLS:
            best = next(o for o in options if o["action"] == "person")
            best = best | dict(name="Hand to a person to check")
            why = f"{s.case.hold}. Nothing automatic is sent. " + (
                "Nobody calls: a person stops the messages and sorts out the mandate." if s.case.hold == replies.HOLDS["stop"]
                else "A person reads the case before anyone contacts the customer.")
            if not best["ok"]:
                best, why = options[0], f"{s.case.hold}. Waiting until a person may call."
        else:
            best = max((o for o in options if o["ok"]), key=lambda o: (o["extra"], o["action"] == "wait"))
            if best["action"] == "wait":
                why = "No permitted action is expected to bring in more than leaving this customer alone."
            else:
                why = f"Expected to bring in ₹{best['extra']:,} more than doing nothing, after costs and the risk of a cancelled mandate."
        s.proposal = dict(action=best["action"], name=best["name"], why=why, options=options, plan=best["plan"])
        self.ledger.add(s.case.id, "suggested", s.now, action=best["action"], name=best["name"], why=why,
                        extra_rupees={o["action"]: o["extra"] for o in options},
                        refused={o["action"]: [r["id"] for r in o["rules"] if not r["ok"]] for o in options if not o["ok"]})
        return s.proposal

    def approve(self, s):
        """Checked again here: the case may have changed since the suggestion."""
        if not s.proposal or s.status != "open":
            raise ValueError("Nothing to approve")
        p, plan = s.proposal, s.proposal["plan"]
        s.proposal = None
        broken = [r["text"] for r in gate.check(s.case, plan, s.now) if not r["ok"]]
        if broken:
            self.ledger.add(s.case.id, "refused", s.now, action=plan.action, broken=broken)
            return dict(done=False, message="Refused: " + "; ".join(broken))
        c, detail, message = s.case, {}, ""
        s.case = c = replace(c, busy_until=s.now + timedelta(days=5))
        if plan.action.startswith("retry"):
            s.case = replace(c, retries=c.retries + 1, debit_at=plan.at, busy_until=max(c.busy_until, plan.at + timedelta(days=1)))
            detail = dict(notice_at=plan.notice_at, debit_at=plan.at)
            if self.rzp.live and self.mandate:
                try:
                    ahead = (plan.at - s.now).total_seconds()
                    s.order = self.rzp.send_notice(f"{c.id}-r{s.case.retries}", c.amount, self.mandate[1], ahead)
                    s.order_due, s.order_sent = time.time() + ahead, False
                    detail["order"] = s.order
                except Exception as e:
                    s.case = replace(c, hold="Debit notice failed, needs checking", debit_at=None)
                    self.ledger.add(c.id, "notice_failed", s.now, error=type(e).__name__, next="a person checks")
                    return dict(done=False, message="The notice failed, so no debit will run. A person must check.")
            message = f"Retry planned for {plan.at:%d %b, %H:%M}. Notice goes out {plan.notice_at:%d %b, %H:%M}."
        elif plan.action == "link":
            ref = f"{c.id}-{c.links + 1}"
            s.case = replace(c, links=c.links + 1)      # counted first, so a failure can't cause a second message
            try:
                made = self.rzp.create_link(ref, c.amount, "Payment for a missed AutoPay debit")
            except Exception as e:          # whatever went wrong, stop and hand over
                s.case = replace(s.case, hold="Payment link failed, needs checking")
                self.ledger.add(c.id, "link_failed", s.now, reference=ref, error=type(e).__name__, next="a person checks")
                return dict(done=False, message="The payment link failed. Nothing more is sent until a person checks.")
            s.link_id = made["id"] if made["url"] else None
            detail, message = dict(reference=ref, link=made), made["note"]
        elif plan.action == "person":
            s.case = replace(c, calls=c.calls + 1)
            message = "Handed to a person to check." if c.hold else "Added to the call list."
        else:
            message = "Left alone for five days."
        self.ledger.add(c.id, "done", s.now, action=plan.action, name=p["name"], **detail)
        return dict(done=True, message=message, link=detail.get("link"))

    def reply(self, s, text):
        reading = replies.read(text, s.now)
        s.case, s.proposal = replies.apply(s.case, reading), None
        self.ledger.add(s.case.id, "reply", s.now, text=text, **reading)
        if s.case.debit_pending and not s.order_sent:      # the reply came in time to stop it
            s.case, s.order = replace(s.case, debit_pending=False, retries=s.case.retries - 1), None
            self.ledger.add(s.case.id, "debit_cancelled", s.now, debit_at=s.now, why="the customer's reply")
        if s.case.hold or (s.case.debit_at and s.case.not_before and s.case.debit_at < s.case.not_before):
            self._drop_debit(s, "the customer's reply")
        return reading

    def _run_debit(self, s):
        """The planned time has come. Without a test mandate the debit is only logged."""
        s.case, order = replace(s.case, debit_at=None), s.order
        if not order:
            self.ledger.add(s.case.id, "debit_skipped", s.now, why="No Razorpay test mandate, so no debit was sent")
            return
        s.case = replace(s.case, debit_pending=True)
        if time.time() < s.order_due:
            self.ledger.add(s.case.id, "debit_waiting", s.now, order=order, why="Skipping ahead doesn't move Razorpay's clock. The 24-hour notice must really pass first")
            return
        self._send_debit(s)

    def _send_debit(self, s):
        order, s.order_sent = s.order, True      # marked first, so it can never be sent twice
        try:
            pay = self.rzp.debit(order, s.case.amount, *self.mandate)
        except Exception as e:
            s.case = replace(s.case, hold="Debit not confirmed, needs checking", debit_pending=False)
            self.ledger.add(s.case.id, "debit_unconfirmed", s.now, order=order, error=type(e).__name__, next="a person checks")
            return
        self.ledger.add(s.case.id, "debit_sent", s.now, order=order, payment=pay)
        self._look_up(s)

    def _look_up(self, s):
        if not s.case.debit_pending:
            return
        if not s.order_sent:
            if time.time() >= s.order_due:
                self._send_debit(s)
            return
        try:
            state = self.rzp.outcome(s.order)
        except Exception:
            return                       # still pending, so the gate keeps blocking
        if state == "paid":
            self.paid(s, s.order, "Razorpay debit")
        elif state == "failed":
            s.case = replace(s.case, debit_pending=False)
            self.ledger.add(s.case.id, "debit_failed", s.now, order=s.order)

    def _drop_debit(self, s, why):
        """Call off a debit that hasn't run yet. It didn't use up an attempt, so the count goes back."""
        if s.case.debit_at and s.case.debit_at > s.now:
            self.ledger.add(s.case.id, "debit_cancelled", s.now, debit_at=s.case.debit_at, why=why)
            s.case = replace(s.case, debit_at=None, busy_until=None, retries=s.case.retries - 1)
            s.order = None

    def paid(self, s, event_id, source):
        if event_id in s.used_events:
            return False
        s.used_events.add(event_id)
        if s.status == "paid":
            self.ledger.add(s.case.id, "paid_again", s.now, source=source, next="a person refunds it")
            return False
        if s.case.debit_pending and not s.order_sent:      # paid another way before the debit went out
            s.case, s.order = replace(s.case, debit_pending=False), None
        self._drop_debit(s, "the money arrived")
        s.case, s.status, s.proposal = replace(s.case, paid=True), "paid", None
        self.ledger.add(s.case.id, "paid", s.now, source=source)
        return True

    def _close_link(self, s):
        """An old link must be dead before anything else is tried, or the customer could pay twice."""
        id, s.link_id = s.link_id, None
        try:
            if self.rzp.cancel_link(id):
                self.paid(s, id, "Razorpay payment link")
        except Exception as e:
            s.case = replace(s.case, hold="An old payment link may still work, needs checking")
            self.ledger.add(s.case.id, "link_open", s.now, error=type(e).__name__, next="a person checks")

    def move_on(self, s):
        self._look_up(s)
        if s.status != "open":
            return
        if s.link_id:
            self._close_link(s)
            if s.status != "open":
                return
        s.now, s.round, s.proposal = s.now + timedelta(days=5), s.round + 1, None
        if s.case.debit_at and s.case.debit_at <= s.now:
            self._run_debit(s)
        if s.status != "open":
            return
        if s.round >= ROUNDS:
            s.status = "closed"
            self.ledger.add(s.case.id, "closed", s.now, why="30 days are up")


def demo_cases(n=40, seed=77):
    """Simulated customers. Nobody here is real."""
    from .world import BANKS, make_cases
    seen, _, _ = make_cases(n, seed)
    out = {}
    for i, r in enumerate(seen.to_dict("records")):
        failed = datetime(2026, 11, int(r["due_day"]), 9, 0)
        c = gate.Case(id=f"case-{i + 1:03}", amount=int(r["amount"]), cause=CAUSES[r["cause"]], failed_at=failed)
        out[c.id] = Live(c, r | dict(bank_name=BANKS.bank_name[r["bank"]], sector_name=SECTORS[r["sector"]]), failed + timedelta(hours=2))
    return out
