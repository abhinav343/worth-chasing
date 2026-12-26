"""Notice when the agent has gone stale.

A tenth of customers, picked at random, are always left alone. After each batch we compare the agent's gain over
them with the gain it had when it was launched. If the drop is too big to be luck, the alarm asks for a new pilot.
Results are per rupee owed, so a few large debts can't decide the answer.
"""
import math
from dataclasses import dataclass

import numpy as np

LEFT_ALONE = 0.10
ALARM_Z = 2.33          # about a 1% false alarm rate per batch, if nothing has changed


@dataclass
class Check:
    gain: float          # share of money owed, compared with leaving people alone
    expected: float
    z: float
    alarm: bool


def check(agent, untouched, expected):
    """`agent` and `untouched` are net results per rupee owed; `expected` is the gain at launch."""
    agent, untouched = np.asarray(agent, float), np.asarray(untouched, float)
    if min(len(agent), len(untouched)) < 100:
        raise ValueError("Too few cases to judge")
    gain = agent.mean() - untouched.mean()
    se = math.sqrt(agent.var(ddof=1) / len(agent) + untouched.var(ddof=1) / len(untouched))
    z = (gain - expected) / se
    return Check(gain, expected, z, z < -ALARM_Z)
