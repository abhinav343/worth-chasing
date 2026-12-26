# Worth Chasing

**A UPI AutoPay debit fails. Should you retry, send a payment link, call, or leave the customer alone?**

Some customers pay on their own if you wait. Chasing them costs money, and every contact gives them a reason to cancel.
This agent estimates how much *extra* money each action would bring in, and acts only when that beats doing nothing.

Built for the Razorpay AI Buildathon, Track 3 (AI Revenue Recovery).

## Result

50,000 unseen simulated debits. Every method got the same customers with the same luck.

| Method | Net per 1,000 debits | Money recovered | Contacts each | Mandates cancelled |
|---|---:|---:|---:|---:|
| Do nothing | ₹5,67,134 | 35.5% | 0.00 | 0.0% |
| Retry straight away, every time | ₹6,15,646 | 64.8% | 2.82 | 8.6% |
| Payday rule | ₹7,03,860 | 55.0% | 1.43 | 3.6% |
| Payday rule, calls to the biggest debts | ₹6,87,185 | 58.1% | 1.55 | 4.2% |
| Same model, without a do-nothing group | ₹7,34,127 | 68.4% | 2.61 | 7.0% |
| **Worth Chasing** | **₹8,33,312** | 66.5% | 1.75 | 4.3% |

*Net* is money received, minus the cost of acting, minus three instalments for each mandate a customer cancels.

The model without a do-nothing group collects slightly more, but contacts people 49% more often and loses more mandates.
That is the point of the project.

**The [test plan](docs/test-plan.md) was committed before the final test.** Five of its six claims passed:

| Claim | Gain per 1,000 debits (95% range) | |
|---|---:|---|
| Beats doing nothing | ₹2,66,178 (2,47,766 to 2,84,589) | Passed |
| Beats retrying straight away | ₹2,17,666 (1,97,967 to 2,38,336) | Passed |
| Beats the payday rule with calls | ₹1,46,128 (1,28,254 to 1,65,310) | Passed |
| Beats the same model without a do-nothing group | ₹99,185 (81,461 to 1,17,110) | Passed |
| Customers change, no new pilot: beats doing nothing | ₹17,943 (−430 to 35,880) | **Failed** |
| Customers change, new pilot: beats doing nothing | ₹43,990 (26,192 to 60,539) | Passed |

I picked the payday rule with calls as the toughest rule. The plain payday rule turned out to be stronger, and the agent beats that by ₹1,29,452 (1,11,285 to 1,48,244).

## How it works

```mermaid
flowchart LR
  F[Failed debit] --> M[Model: extra rupees<br/>from each action]
  M --> G{Rules gate}
  G -->|allowed| H[A person approves]
  G -->|refused| L[(Audit trail)]
  H --> R[Payment link in<br/>Razorpay test mode,<br/>planned retry, or call]
  R --> L
  C[Customer reply] --> X[Reader: meaning<br/>and promised day] -->|can only add limits| G
```

1. **Pilot.** 80,000 simulated cases each get a random permitted action every five days, including nothing. This shows what happens to people you leave alone.
2. **Model.** Gradient boosting learns the value of each action from today to day 30, working backwards from the last decision. An action's score is its value minus the value of waiting.
3. **Gate.** [Plain code](chase/gate.py) checks every action, and checks again at approval. The model can't overrule it.
4. **Audit trail.** Every suggestion, refusal, approval and reply is stored in a hash chain, so later edits show.

### Where AI is used, and where it isn't

| Job | Done by |
|---|---|
| Estimating what an action is worth | Machine learning model |
| Reading replies in English, Hindi and Hinglish | Word rules by default, or Gemini if switched on |
| Deciding what is allowed, the amount and the time | Plain code |
| Approving anything that touches a customer | A person |

A reply can only make the agent do less: hold everything, or wait until a promised day.

### The rules

| Rule | Source |
|---|---|
| One attempt and at most three retries | NPCI UPI Consolidated Circular, 18 Sep 2026, s.12.8 |
| No debits 10:00 to 13:00 or 17:00 to 21:30 | Same |
| 24 hours' notice before every debit | RBI E-mandate Framework, 21 Apr 2026, para 6(a) |
| At most two links and one call, 08:00 to 19:00, one action every five days, stop after 30 days | This project |

## What broke

- **The agent went stale.** When the simulated customers behaved differently, it was no longer clearly better than doing nothing. A new pilot fixed that. Then I built an [alarm](chase/monitor.py) that tells you when a new pilot is needed (below).
- **The page showed numbers that meant nothing.** It gave estimates for actions the pilot had never been allowed to try. Forbidden actions now show no estimate.
- **"Stop" didn't stop a planned debit.** A customer's reply blocked new actions, but not one already planned. Now it calls that debit off.
- **A customer could have been asked to pay twice.** A timeout, a double click on Approve, or an old payment link could each have caused it. Now the agent looks for the first link before trying again, sends each debit once, acts on one request at a time, and closes an old link before doing anything else. If it can't be sure, a person takes over. A second payment is flagged for a refund.
- **The word rules read new replies badly.** The first version got 17 of 40 new messages right, and once took "maine kal hi pay kiya tha" (I paid yesterday) as a promise to pay. I rewrote the rules using those messages, then wrote 40 more. They got 14 of 40. More rules don't fix this; it needs a language model. What did hold: no mistake on the second set would have let the agent wrongly carry on, because anything it doesn't understand goes to a person.

### The alarm

One customer in ten is picked at random and always left alone. After each batch, the agent's gain over them is compared with its gain at launch. I built this after the final test and tried it on new simulated customers:

| Batch size | False alarms, nothing changed | Alarms, customers changed |
|---:|---:|---:|
| 1,000 | 0 of 150 | 105 of 150 |
| 5,000 | 0 of 30 | 30 of 30 |

This was one large change in behaviour. A smaller one would take longer to notice. The alarm is a separate check and isn't connected to the web app.

## Limits

- **The customers are simulated.** Only each bank's decline rate is real: 50 banks, NPCI, November 2026. How people react is assumed, so this shows that the method works here, not what it would earn in a real business.
- **It needs a big pilot.** With 5,000 pilot cases it wasn't clearly better than the payday rule with calls. With 20,000 it was.
- **Costs are assumed:** ₹2 a retry, ₹1 a link, ₹40 a call, three instalments for a lost mandate. It still beat the payday rule with calls when a mandate was worth nothing, or six instalments.
- **Nothing has run with real Razorpay test keys yet.** Links and debits are written from Razorpay's documentation and tested against a stand-in server.
- **The Gemini reader hasn't been scored,** and I wrote both the messages and the word rules.
- **The audit trail shows edits, not everything.** Someone who can rewrite the whole file could rebuild the chain. It's also kept in memory, so it starts fresh with the app.
- In the big test, calls were limited to 3% of cases each round. The web app looks at one case at a time and has no such limit.

## Run it

```
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python app.py            # http://127.0.0.1:5570, trains the model the first time
pytest
python scripts/evaluate.py main     # repeats the final test, about 80 seconds
python scripts/monitor_test.py      # tests the alarm, about 45 seconds
```

For payment links, set `RAZORPAY_KEY_ID` and `RAZORPAY_KEY_SECRET` to test keys. Live keys are refused.
To send planned retries too, open `/register` once and set up a test mandate. Razorpay's 24-hour notice runs on the real clock, so "Skip ahead" doesn't speed it up.
For the Gemini reader, set `GEMINI_API_KEY` and `USE_GEMINI=1`.

## Data

NPCI's AutoPay table for November 2026, compiled by [Payments Report](https://payments.report) under CC BY 4.0. Not affiliated with NPCI, RBI, Razorpay or any bank.

The code is under the [MIT licence](LICENSE).
