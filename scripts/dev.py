"""Development runs only. Seeds 1-99. The test seeds are never used here."""
import sys, time
import numpy as np
sys.path.insert(0, ".")
from chase import policy as P, world as W
t = time.time()
s, target, got = W.strain_by_bank()
print("largest gap to NPCI rate", np.abs(target - got).max())
n = 20000
log, amt = P.pilot(80000, 1)
m = P.ValueModel().fit(log, amt)
print("fit", round(time.time() - t, 1))
for st, name in [(W.BASE, "base"), (W.SHIFTED, "shifted")]:
    print(name)
    for k, p in dict(nothing=P.do_nothing, fixed=P.fixed_retries, payday=P.payday_rule,
                     nocontrol=P.no_control_policy(m), uplift=P.uplift_policy(m)).items():
        r = P.play(p, n, 2, st)
        print(f"{k:10} net/1000 {r.net.mean()*1000:9.0f} recovered {(r.amount*r.paid).sum()/r.amount.sum():.3f} cancel {r.cancelled.mean():.3f} retries {r.retries.mean():.2f} links {r.links.mean():.2f} calls {r.calls.mean():.3f} contacts {(r.retries+r.links+r.calls).mean():.2f}")
print(round(time.time() - t, 1), "s")
