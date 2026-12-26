"""How often does the alarm ring when it should, and when it shouldn't? Added after the final test, on new seeds."""
import json, sys
import joblib, numpy as np
sys.path.insert(0, ".")
from chase import monitor as M, policy as P, world as W
SIZE, BATCHES = 5_000, 30
agent = P.uplift_policy(joblib.load("results/model.joblib"))
per = lambda r: (r.net / r.amount).to_numpy()
def run(seed, s):
    n = SIZE * BATCHES
    return per(P.play(agent, n, seed, s)), per(P.play(P.do_nothing, n, seed, s))
a, u = run(50, W.BASE); expected = float(a.mean() - u.mean())      # launch measurement
out = dict(left_alone=M.LEFT_ALONE, gain_at_launch=round(expected, 4))
for name, seed, s in (("nothing changed", 3001, W.BASE), ("customers changed", 3002, W.SHIFTED)):
    a, u = run(seed, s); out[name] = {}
    for size in (1_000, SIZE):
        k = int(size * M.LEFT_ALONE)
        c = [M.check(a[i + k:i + size], u[i:i + k], expected) for i in range(0, SIZE * BATCHES, size)]
        out[name][f"batches of {size}"] = dict(alarms=int(sum(x.alarm for x in c)), of=len(c), average_gain=round(float(np.mean([x.gain for x in c])), 4))
json.dump(out, open("results/monitor.json", "w"), indent=1); print(json.dumps(out, indent=1))
