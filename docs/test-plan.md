# Test plan

Written and committed before the final test was run. Everything before this used development seeds (1 to 99).

**Setting.** 50,000 simulated failed debits, seed 2026. Every method faces the same customers with the same luck.
The agent learns from a pilot of 80,000 other cases (seed 1), where each case got a random permitted action, including nothing.

**Score.** Net rupees per 1,000 failed debits: money received, minus the cost of acting, minus three instalments for each
mandate the customer cancels. Intervals are 95%, from 2,000 bootstrap resamples of customers, paired.

**Claims**

1. The agent beats doing nothing.
2. The agent beats retrying straight away every time.
3. The agent beats the best hand-written rule: payday retries, links, and the same number of calls spent on the biggest debts. *This is the main claim.*
4. The agent beats the same model when it can't see what happens if you do nothing.
5. In a world where customers behave differently, the agent still beats doing nothing **without** a new pilot.
6. In that world, after a new pilot, it beats doing nothing.

A claim passes only if the whole interval is above zero. All six get reported.

**What I already expect.** In development, 1 to 4 passed and 5 was about even, so 5 may well fail.

**Also reported, without claims:** smaller pilots (5,000 and 20,000), and worlds with more or less unprompted payment and different mandate values.
