"""Ways of deciding what to do with a failed debit."""
import numpy as np
from sklearn.ensemble import HistGradientBoostingRegressor

from .world import (ACTIONS, BASE, COST, LINK, PERSON, RETRY_NOW, RETRY_PAYDAY, ROUNDS, WAIT, Batch)

CALL_CAPACITY = 0.03       # a person can call this share of the batch each round


# --- simple rules -------------------------------------------------------------------------
def do_nothing(b, ok):
    return np.zeros(b.n, int)


def fixed_retries(b, ok):
    return np.where(ok[:, RETRY_NOW], RETRY_NOW, np.where(ok[:, LINK], LINK, WAIT))


def payday_rule(b, ok):
    """What a careful team might do by hand: retry after payday, and send a link if there is no retry to make."""
    a = np.where(ok[:, RETRY_PAYDAY], RETRY_PAYDAY, WAIT)
    no_retry = ~np.isin(b.seen.cause, [0, 1])
    a = np.where(no_retry & ok[:, LINK], LINK, a)
    return np.where((b.round == 0) & (a == WAIT) & ok[:, LINK], LINK, a)


def payday_rule_with_calls(b, ok):
    """The payday rule, plus the same number of calls the agent gets, spent on the biggest debts."""
    a = payday_rule(b, ok)
    a[assign_calls(b.seen.amount.to_numpy(), ok, b.open, int(CALL_CAPACITY * b.n))] = PERSON
    return a


# --- the learned policy -------------------------------------------------------------------
def pilot(n, seed, settings=BASE):
    """A trial in which each case gets a random permitted action every round, including nothing."""
    rng = np.random.default_rng(seed + 99)
    b, log = Batch(n, seed, settings), []
    amount = b.seen.amount.to_numpy()
    for _ in range(ROUNDS):
        ok, x, was_open = b.allowed(), b.features(), b.open.copy()
        a = np.argmax(rng.random(ok.shape) * ok, axis=1)
        reward = b.step(a) / amount
        log.append(dict(x=x, ok=ok, a=a, open=was_open, reward=reward, still=b.open.copy()))
    return log, amount


class ValueModel:
    """For each round and action, the expected rupees from here to day 30 per rupee owed.

    Fitted backwards from the last round, so an early action is credited with what it leaves open.
    An action's uplift is its value minus the value of waiting.
    """

    def __init__(self, seed=0):
        self.seed, self.models = seed, {}

    def fit(self, log, amount):
        future = np.zeros(len(amount))
        for r in reversed(range(ROUNDS)):
            s = log[r]
            y = s["reward"] + np.where(s["still"], future, 0)
            # costs are known, so learn only the part that isn't
            y = y + COST[s["a"]] / amount
            for a in range(len(ACTIONS)):
                m = s["open"] & (s["a"] == a)
                self.models[r, a] = HistGradientBoostingRegressor(
                    max_iter=120, learning_rate=.06, max_leaf_nodes=15, min_samples_leaf=80,
                    l2_regularization=5, random_state=self.seed).fit(s["x"][m], y[m])
            future = np.where(s["ok"], self.values(r, s["x"], amount), -np.inf).max(1)
        return self

    def values(self, r, x, amount):
        """Value per rupee owed, one column per action."""
        q = np.column_stack([self.models[r, a].predict(x) for a in range(len(ACTIONS))])
        return q - COST / np.asarray(amount)[:, None]


def assign_calls(gain, ok, open_, capacity):
    """Give the few available calls to the cases where a call adds the most rupees."""
    want = np.flatnonzero(ok[:, PERSON] & open_ & (gain > 0))
    return want[np.argsort(-gain[want])][:capacity]


def uplift_policy(model):
    """Act only when it beats waiting."""
    def policy(b, ok):
        amount = b.seen.amount.to_numpy()
        q = np.where(ok, model.values(b.round, b.features(), amount), -np.inf)
        cheap = q.copy()
        cheap[:, PERSON] = -np.inf
        a = cheap.argmax(1)
        gain = (q[:, PERSON] - cheap.max(1)) * amount
        a[assign_calls(gain, ok, b.open, int(CALL_CAPACITY * b.n))] = PERSON
        return a
    return policy


def no_control_policy(model):
    """The same model, but blind to what happens if you do nothing, as when a pilot has no untouched group.
    It credits every payment to its own action, so it acts whenever that looks worth more than its cost."""
    def policy(b, ok):
        amount = b.seen.amount.to_numpy()
        q = np.where(ok, model.values(b.round, b.features(), amount), -np.inf)
        q[:, WAIT] = 0
        cheap = q.copy()
        cheap[:, PERSON] = -np.inf
        a = cheap.argmax(1)
        a[assign_calls(q[:, PERSON] * amount, ok, b.open, int(CALL_CAPACITY * b.n))] = PERSON
        return a
    return policy


def play(policy, n, seed, settings=BASE):
    b = Batch(n, seed, settings)
    for _ in range(ROUNDS):
        ok = b.allowed()
        a = np.where(b.open, policy(b, ok), WAIT)
        assert ok[np.arange(n), a].all(), "a policy chose an action the rules forbid"
        b.step(a)
    return b.result()
