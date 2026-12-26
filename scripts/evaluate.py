"""The final test. `main` is the locked run; `extra` is the sensitivity checks."""
import json, sys, time
from dataclasses import replace
import joblib, numpy as np
sys.path.insert(0, ".")
from chase import policy as P, world as W

N, SEED, PILOT = 50_000, 2026, 80_000
t0 = time.time()

def fit(n=PILOT, seed=1, settings=W.BASE):
    return P.ValueModel().fit(*P.pilot(n, seed, settings))

def gap(a, b, reps=2000):
    d = (a.net - b.net).to_numpy()
    rng = np.random.default_rng(5)
    boots = [d[rng.integers(0, len(d), len(d))].mean() for _ in range(reps)]
    return dict(per_1000=round(d.mean() * 1000), low=round(np.quantile(boots, .025) * 1000), high=round(np.quantile(boots, .975) * 1000))

def summary(r):
    return dict(net_per_1000=round(r.net.mean() * 1000), money_recovered=round(float((r.amount * r.paid).sum() / r.amount.sum()), 4),
                cases_paid=round(float(r.paid.mean()), 4), cancelled=round(float(r.cancelled.mean()), 4),
                contacts=round(float((r.retries + r.links + r.calls).mean()), 3), retries=round(float(r.retries.mean()), 3),
                links=round(float(r.links.mean()), 3), calls=round(float(r.calls.mean()), 4), failed_debits=round(float(r.failed_debits.mean()), 3))

def save(name, x):
    json.dump(x, open(f"results/{name}.json", "w"), indent=1); print(json.dumps(x, indent=1)); print(round(time.time() - t0), "s")

if sys.argv[1] == "main":
    model = fit(); joblib.dump(model, "results/model.joblib")
    pol = dict(nothing=P.do_nothing, fixed=P.fixed_retries, payday=P.payday_rule, payday_calls=P.payday_rule_with_calls,
               no_control=P.no_control_policy(model), agent=P.uplift_policy(model))
    r = {k: P.play(p, N, SEED) for k, p in pol.items()}
    base = {f"agent_minus_{k}": gap(r["agent"], r[k]) for k in r if k != "agent"}
    moved = {k: P.play(pol[k], N, SEED + 1, W.SHIFTED) for k in ("nothing", "payday_calls", "agent")}
    new = P.uplift_policy(fit(seed=3, settings=W.SHIFTED))
    moved["agent_new_pilot"] = P.play(new, N, SEED + 1, W.SHIFTED)
    shift = {f"{k}_minus_nothing": gap(moved[k], moved["nothing"]) for k in moved if k != "nothing"}
    claims = {"1 beats nothing": base["agent_minus_nothing"], "2 beats fixed retries": base["agent_minus_fixed"],
              "3 beats best rule": base["agent_minus_payday_calls"], "4 beats no control group": base["agent_minus_no_control"],
              "5 changed world, no new pilot": shift["agent_minus_nothing"], "6 changed world, new pilot": shift["agent_new_pilot_minus_nothing"]}
    save("test", dict(cases=N, pilot=PILOT, policies={k: summary(v) for k, v in r.items()}, gaps=base,
         changed_world={k: summary(v) for k, v in moved.items()}, changed_gaps=shift,
         claims={k: v | dict(passed=v["low"] > 0) for k, v in claims.items()}))
else:
    n, out = 20_000, {}
    def compare(model, settings=W.BASE):
        a, b, c = (P.play(p, n, SEED + 2, settings) for p in (P.uplift_policy(model), P.payday_rule_with_calls, P.do_nothing))
        return dict(vs_best_rule=gap(a, b, 500), vs_nothing=gap(a, c, 500), contacts=round(float((a.retries + a.links + a.calls).mean()), 2))
    for size in (5_000, 20_000): out[f"pilot of {size}"] = compare(fit(size))
    for sp in (0.2, 1.0):
        s = replace(W.BASE, self_pay=sp); out[f"unprompted payment x{sp / .5:g}"] = compare(fit(40_000, settings=s), s)
    for v in (0.0, 6.0):
        W.MANDATE_VALUE = v; out[f"mandate worth {v:g} instalments"] = compare(fit(40_000))
    save("extra", out)
