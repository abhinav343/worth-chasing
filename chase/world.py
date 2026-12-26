"""A simulated world of failed UPI AutoPay debits.

Nobody publishes what customers do after a failed debit, so behaviour here is assumed.
One thing is real: each bank's customers are tuned until ordinary daily retries are declined
as often as NPCI reports for that bank.

Hidden traits (payday, spare cash, temper...) live in `hidden`. Policies only get `seen`.
All luck is drawn up front, so every policy faces the same customers with the same luck.
"""
from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
BANKS = pd.read_csv(ROOT / "data" / "npci_autopay_2026_11.csv")

ROUNDS, DAYS_PER_ROUND = 6, 5
DAYS = ROUNDS * DAYS_PER_ROUND            # a case is closed after 30 days
ACTIONS = ["wait", "retry_now", "retry_payday", "link", "person"]
WAIT, RETRY_NOW, RETRY_PAYDAY, LINK, PERSON = range(5)
COST = np.array([0.0, 2.0, 2.0, 1.0, 40.0])     # rupees, assumed
MAX_RETRIES, MAX_LINKS, MAX_CALLS = 3, 2, 1
MANDATE_VALUE = 3.0       # a cancelled mandate loses this many future instalments, assumed

CAUSES = ["insufficient_funds", "bank_down", "limit_exceeded", "account_blocked", "risk_declined"]
FUNDS, BANK_DOWN, LIMIT, BLOCKED, RISK = range(5)
SECTORS = ["subscription", "loan", "sip", "insurance", "utility"]
TYPICAL_AMOUNT = np.array([249, 3200, 1500, 1800, 700])


@dataclass(frozen=True)
class Settings:
    irregular_income: float = 0.35    # share of people with no payday
    self_pay: float = 0.5             # how readily people pay with no prompt
    temper: float = 1.0               # how readily contact makes them cancel
    link_pull: float = 1.0            # how well a payment link works


BASE = Settings()
SHIFTED = Settings(irregular_income=0.60, self_pay=1.0, temper=1.8, link_pull=0.7)


def _people(n, strain, s, rng):
    """Hidden traits. `strain` (about -1 to 1) is how short of money a bank's customers are."""
    irregular = rng.random(n) < s.irregular_income
    payday = rng.choice([1, 2, 5, 7, 10, 25, 28, 30], n, p=[.28, .12, .15, .13, .10, .07, .07, .08])
    dormant = rng.random(n) < 0.02 + 0.75 * np.maximum(strain, 0) ** 1.5
    base = rng.beta(1.2, 2.0, n) * (1.15 - 1.05 * strain)
    boost = rng.beta(4, 2, n) * (1 - 0.6 * strain)
    base = np.where(irregular, base * 1.2, base * 0.6)
    base, boost = np.clip(base, 0, .97), np.clip(boost, 0, .97)
    boost = np.where(irregular, 0, boost)
    return dict(payday=payday, irregular=irregular, dormant=dormant,
                base=np.where(dormant, .004, base), boost=np.where(dormant, 0, boost),
                self_pay=np.clip(rng.beta(0.6, 4.0, n) * s.self_pay, 0, .9),
                link=np.clip(rng.beta(1.2, 5.0, n) * s.link_pull, 0, .9),
                call=rng.beta(2.0, 5.0, n),
                temper=np.clip(rng.beta(0.7, 14.0, n) * s.temper, 0, .8))


def p_funds(h, day_of_month):
    """Chance the account can cover the debit that day: best just after payday, then fading."""
    since = (np.asarray(day_of_month) - h["payday"]) % 30
    return np.clip(h["base"] + h["boost"] * np.exp(-since / 5.0), 0, .97)


@lru_cache(maxsize=None)
def strain_by_bank():
    """Find the strain that makes 1 attempt + 3 daily retries fail as often as NPCI reports."""
    grid, rates = np.linspace(-1.2, 1, 34), []
    for g in grid:
        rng = np.random.default_rng(7)
        h = _people(40_000, np.full(40_000, g), BASE, rng)
        due = rng.integers(1, 31, 40_000)
        open_, tries, fails = np.ones(40_000, bool), 0, 0
        for k in range(4):
            ok = rng.random(40_000) < p_funds(h, (due + k - 1) % 30 + 1)
            tries += open_.sum()
            fails += (open_ & ~ok).sum()
            open_ &= ~ok
        rates.append(fails / tries)
    target = BANKS.business_decline_pct / (BANKS.business_decline_pct + BANKS.approved_pct)
    return np.interp(target, np.maximum.accumulate(rates), grid), target.to_numpy(), \
        np.interp(target, np.maximum.accumulate(rates), np.maximum.accumulate(rates))


def make_cases(n, seed, settings=BASE):
    """n debits that have just failed. Returns (seen, hidden, luck)."""
    rng = np.random.default_rng(seed)
    m = int(n * 1.9) + 2000
    strain, _, _ = strain_by_bank()
    while True:
        bank = rng.choice(len(BANKS), m, p=(BANKS.requests / BANKS.requests.sum()).to_numpy())
        h = _people(m, strain[bank], settings, rng)
        due = rng.integers(1, 31, m)
        funds_ok = rng.random(m) < p_funds(h, due)
        tech = rng.random(m) < BANKS.technical_decline_pct.to_numpy()[bank] / 100
        other = rng.random(m) < 0.05
        failed = ~funds_ok | tech | other
        if failed.sum() >= n:
            break
        m *= 2
    cause = np.where(tech, BANK_DOWN, np.where(~funds_ok, FUNDS,
                     rng.choice([LIMIT, BLOCKED, RISK], m, p=[.5, .3, .2])))
    keep = np.flatnonzero(failed)[:n]
    h = {k: v[keep] for k, v in h.items()}
    bank, due, cause = bank[keep], due[keep], cause[keep]

    sector = rng.choice(5, n, p=[.35, .25, .2, .08, .12])
    amount = np.clip(np.round(TYPICAL_AMOUNT[sector] * rng.lognormal(0, .5, n)), 49, 15000)
    # What the business can see: noisy traces of the last six months.
    months = 6
    paid_by_debit = rng.binomial(months, np.clip(p_funds(h, due) + .05, 0, 1))
    self_paid = rng.binomial(months - paid_by_debit, np.clip(6.0 * h["self_pay"], 0, .95))
    links_sent = rng.integers(0, 5, n)
    links_paid = rng.binomial(links_sent, np.clip(h["link"] * 2.2, 0, .95))
    noise = np.round(rng.normal(0, 1.5, n)).astype(int)
    guess = np.where(h["irregular"], rng.integers(1, 31, n), (h["payday"] + noise - 1) % 30 + 1)
    spread = np.where(h["irregular"], rng.gamma(9, 1.0, n), rng.gamma(4, .8, n))
    seen = pd.DataFrame(dict(
        bank=bank, bank_decline=BANKS.business_decline_pct.to_numpy()[bank], sector=sector,
        amount=amount, due_day=due, cause=cause, paid_by_debit=paid_by_debit,
        self_paid=self_paid, links_sent=links_sent, links_paid=links_paid,
        complaints=rng.binomial(3, np.clip(h["temper"] * 1.5, 0, .9)),
        payday_guess=guess, payday_spread=spread.round(1),
        days_since_app=np.minimum(rng.exponential(4 + 45 * h["dormant"], n), 90).round()))
    luck = dict(funds=rng.random((n, DAYS)), pay=rng.random((n, DAYS)),
                cancel=rng.random((n, ROUNDS)), tech=rng.random((n, DAYS)))
    return seen, h, luck


class Batch:
    """Moves a set of cases forward, five days at a time."""

    def __init__(self, n, seed, settings=BASE):
        self.seen, self.h, self.luck = make_cases(n, seed, settings)
        self.n, self.round = n, 0
        self.retries, self.links, self.calls = (np.zeros(n, int) for _ in range(3))
        self.paid, self.cancelled = np.zeros(n, bool), np.zeros(n, bool)
        self.failed_debits, self.cost = np.zeros(n, int), np.zeros(n)

    @property
    def open(self):
        return ~self.paid & ~self.cancelled

    def payday_offset(self):
        """Days from today until the day after the guessed payday, if it is in this round."""
        today = self.seen.due_day.to_numpy() + self.round * DAYS_PER_ROUND
        return (self.seen.payday_guess.to_numpy() + 1 - today - 1) % 30

    def features(self):
        x = self.seen.drop(columns=["bank"]).copy()
        x["log_amount"] = np.log(x.pop("amount"))
        x["days_to_payday"] = self.payday_offset()
        x["retries"], x["links"], x["calls"] = self.retries, self.links, self.calls
        return x

    def allowed(self):
        """The business rules as a table, one column per action. gate.py checks them again."""
        c = self.seen.cause.to_numpy()
        ok = np.ones((self.n, 5), bool)
        can_retry = np.isin(c, [FUNDS, BANK_DOWN]) & (self.retries < MAX_RETRIES)
        ok[:, RETRY_NOW] = can_retry
        ok[:, RETRY_PAYDAY] = can_retry & (self.payday_offset() < DAYS_PER_ROUND) & (self.payday_offset() > 0)
        ok[:, LINK] = (c != RISK) & (self.links < MAX_LINKS)
        ok[:, PERSON] = self.calls < MAX_CALLS
        return ok

    def step(self, action):
        """Play five days. Returns this round's rupee result for each case."""
        action = np.where(self.open, action, WAIT)
        n, start = self.n, self.round * DAYS_PER_ROUND
        was_open = self.open.copy()
        amount, cause = self.seen.amount.to_numpy(), self.seen.cause.to_numpy()
        retry = np.isin(action, [RETRY_NOW, RETRY_PAYDAY])
        debit_day = np.where(action == RETRY_NOW, 0, np.where(action == RETRY_PAYDAY, self.payday_offset() - 1, -1))
        contacted = action != WAIT
        push = np.select([action == LINK, action == PERSON, retry],
                         [self.h["link"], self.h["call"], 0.25 * self.h["link"]], 0.0)
        # someone short of time but not money can pay from another account, so funds help but aren't everything
        for d in range(DAYS_PER_ROUND):
            day = start + d
            dom = (self.seen.due_day.to_numpy() + day) % 30 + 1
            funds = self.luck["funds"][:, day] < p_funds(self.h, dom)
            try_ = was_open & ~self.paid & retry & (debit_day == d)
            bank_ok = self.luck["tech"][:, day] > 0.01
            hit = try_ & funds & bank_ok
            self.failed_debits += try_ & ~hit
            fade = 0.75 ** d
            means = np.where(funds, 1.0, np.where(self.h["dormant"], .02, .25))
            own = self.luck["pay"][:, day] < 1 - (1 - self.h["self_pay"] * means) * (1 - push * fade * means)
            self.paid |= was_open & (hit | own)
        temper = self.h["temper"] * np.select([retry, action == LINK, action == PERSON], [1.0, .6, 1.2], 0.0)
        leaves = was_open & ~self.paid & contacted & (self.luck["cancel"][:, self.round] < temper)
        self.cancelled |= leaves
        self.retries += retry & was_open
        self.links += (action == LINK) & was_open
        self.calls += (action == PERSON) & was_open
        spent = COST[action] * was_open
        self.cost += spent
        self.round += 1
        return amount * (was_open & self.paid) - spent - MANDATE_VALUE * amount * leaves

    def result(self):
        a = self.seen.amount.to_numpy()
        return pd.DataFrame(dict(
            amount=a, paid=self.paid, cancelled=self.cancelled, cost=self.cost,
            net=a * self.paid - self.cost - MANDATE_VALUE * a * self.cancelled,
            retries=self.retries, links=self.links, calls=self.calls, failed_debits=self.failed_debits))
