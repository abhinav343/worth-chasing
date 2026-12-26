"""Score a reply reader. `python scripts/check_replies.py rules` or `gemini`."""
import json, sys, time
from datetime import datetime
sys.path.insert(0, ".")
from chase import replies as R
which = sys.argv[1] if len(sys.argv) > 1 else "rules"
today = datetime(2026, 12, 2, 12)
rows = json.load(open("data/replies.json", encoding="utf-8"))
SAFE = {"already_paid", "hardship", "stop", "dispute"}
out = {}
for split in ("dev", "test"):
    rs = [r for r in rows if r["split"] == split]
    got = []
    for r in rs:
        got.append(R.read_with_rules(r["text"], today) if which == "rules" else R.read_with_gemini(r["text"], today))
        if which != "rules": time.sleep(4.5)      # free tier
    # dangerous = the customer said stop, paid, can't pay or dispute, and the agent would carry on
    bad = [r["text"] for r, g in zip(rs, got) if r["meaning"] in SAFE and g["meaning"] == "promise" and g["day"]]
    out[split] = dict(n=len(rs), meaning_right=sum(r["meaning"] == g["meaning"] for r, g in zip(rs, got)),
                      promises=sum(r["meaning"] == "promise" for r in rs),
                      day_right=sum(r["meaning"] == "promise" and g["meaning"] == "promise" and r["day"] == g["day"] for r, g in zip(rs, got)),
                      agent_would_wrongly_continue=bad,
                      wrong=[[r["text"], r["meaning"], g["meaning"], g["day"]] for r, g in zip(rs, got) if r["meaning"] != g["meaning"] or r["day"] != g["day"]])
json.dump(out, open(f"results/replies_{which}.json", "w", encoding="utf-8"), ensure_ascii=False, indent=1)
print(json.dumps(out, ensure_ascii=False, indent=1))
