"""The web app. Run: python app.py, then open http://127.0.0.1:5570"""
import json
import os
import threading
from pathlib import Path

import httpx
import joblib
from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from pydantic import BaseModel, Field

from chase import policy
from chase.agent import Agent, demo_cases
from chase.ledger import Ledger
from chase.razorpay import Razorpay, signature_ok

HERE = Path(__file__).parent
MODEL = HERE / "results" / "model.joblib"


def load_model():
    if not MODEL.exists():
        print("Training the model once. This takes about half a minute.")
        joblib.dump(policy.ValueModel().fit(*policy.pilot(80_000, 1)), MODEL)
    return joblib.load(MODEL)


def build(model=None, razorpay=None, ledger=None):
    app = FastAPI(title="Worth Chasing")
    agent = Agent(model or load_model(), ledger or Ledger(), razorpay or Razorpay())
    app.state.agent, app.state.cases = agent, demo_cases()

    lock = threading.Lock()          # one change at a time, so a double click can't act twice

    @app.middleware("http")
    async def same_site(req, call_next):
        """Another website open in this browser must not be able to press Approve."""
        origin = req.headers.get("origin")
        if req.method == "POST" and origin and origin.split("://")[-1] != req.headers.get("host"):
            return JSONResponse(dict(detail="Wrong site"), 403)
        return await call_next(req)

    def get(id):
        if id not in app.state.cases:
            raise HTTPException(404, "No such case")
        return app.state.cases[id]

    def view(s):
        p = s.proposal and {**{k: s.proposal[k] for k in ("action", "name", "why")},
                            "options": [{k: v for k, v in o.items() if k != "plan"} for o in s.proposal["options"]]}
        c, r = s.case, s.row
        return dict(id=c.id, amount=c.amount, cause=c.cause, bank=r["bank_name"], sector=r["sector_name"], status=s.status,
                    now=s.now, day=(s.now - c.failed_at).days, retries=c.retries, links=c.links, calls=c.calls, hold=c.hold,
                    not_before=c.not_before, busy=bool(c.busy_until and s.now < c.busy_until and not c.hold), proposal=p, facts=dict(paid_by_debit=r["paid_by_debit"], self_paid=r["self_paid"],
                    links_paid=r["links_paid"], links_sent=r["links_sent"], payday=r["payday_guess"], app=r["days_since_app"], complaints=r["complaints"]),
                    ledger=agent.ledger.entries(c.id))

    @app.get("/")
    def home():
        return FileResponse(HERE / "site" / "index.html")

    @app.get("/api/results")
    def results():
        return {k: json.loads((HERE / "results" / f"{k}.json").read_text(encoding="utf-8")) for k in ("test", "extra")}

    @app.get("/api/cases")
    def cases():
        return dict(mode=agent.rzp.mode, broken=agent.ledger.first_broken(), cases=[
            dict(id=s.case.id, amount=s.case.amount, cause=s.case.cause, bank=s.row["bank_name"], sector=s.row["sector_name"], status=s.status, hold=s.case.hold)
            for s in app.state.cases.values()])

    @app.get("/api/cases/{id}")
    def one(id: str):
        return view(get(id))

    class Reply(BaseModel):
        text: str = Field(min_length=1, max_length=500)

    def guarded(f):
        try:
            with lock:
                return f()
        except ValueError as e:
            raise HTTPException(409, str(e))
        except httpx.HTTPError as e:
            raise HTTPException(502, f"Razorpay refused or didn't answer ({type(e).__name__})")

    @app.post("/api/cases/{id}/decide")
    def decide(id: str):
        s = get(id); guarded(lambda: agent.decide(s)); return view(s)

    @app.post("/api/cases/{id}/approve")
    def approve(id: str):
        s = get(id); out = guarded(lambda: agent.approve(s)); return view(s) | dict(result=out)

    @app.post("/api/cases/{id}/reply")
    def reply(id: str, body: Reply):
        s = get(id); out = guarded(lambda: agent.reply(s, body.text)); return view(s) | dict(reading=out)

    @app.post("/api/cases/{id}/next")
    def move(id: str):
        s = get(id); guarded(lambda: agent.move_on(s)); return view(s)

    @app.get("/register", response_class=HTMLResponse)
    def register():
        """Sets up one test mandate through Razorpay's own checkout, so planned retries can be sent."""
        if not agent.rzp.live:
            raise HTTPException(409, "Set Razorpay test keys first")
        m = guarded(lambda: agent.rzp.new_mandate_order(15000))
        options = json.dumps(dict(key=agent.rzp.key, order_id=m["order"], customer_id=m["customer"], recurring="1", name="Worth Chasing (test)"))
        return f"""<!doctype html><title>Test mandate</title><body style="font:18px system-ui;padding:40px">
<h1>Set up a test mandate</h1><p>Test mode only. No money moves.</p><button id=b style="font:inherit;padding:10px 18px">Open Razorpay checkout</button><p id=o></p>
<script src="https://checkout.razorpay.com/v1/checkout.js"></script><script>
const o={options};o.handler=async r=>{{const x=await fetch("/api/mandate",{{method:"POST",headers:{{"content-type":"application/json"}},body:JSON.stringify({{payment:r.razorpay_payment_id}})}});
document.getElementById("o").textContent=x.ok?"Done. Planned retries will now be sent in test mode.":"That didn't work: "+(await x.json()).detail}};
document.getElementById("b").onclick=()=>new Razorpay(o).open()</script>"""

    class Mandate(BaseModel):
        payment: str = Field(pattern=r"^pay_[A-Za-z0-9]+$")

    @app.post("/api/mandate")
    def mandate(body: Mandate):
        customer, token = guarded(lambda: agent.rzp.token_of(body.payment))
        if not (customer and token):
            raise HTTPException(409, "Razorpay gave no mandate for that payment")
        agent.mandate = (customer, token)
        return dict(ok=True)

    @app.post("/webhook")
    async def webhook(req: Request):
        raw = await req.body()
        if not signature_ok(raw, req.headers.get("x-razorpay-signature", ""), os.environ.get("RAZORPAY_WEBHOOK_SECRET", "")):
            raise HTTPException(400, "Bad signature")
        event = json.loads(raw)
        if event.get("event") != "payment_link.paid":
            return dict(used=False)
        link = event["payload"]["payment_link"]["entity"]
        s = app.state.cases.get(str(link.get("reference_id", "")).rsplit("-", 1)[0])
        if not s or link.get("amount_paid") != s.case.amount * 100:
            return dict(used=False)
        # the link id, not the event id: cancelling a paid link also finds out, and must not count it twice
        return dict(used=await run_in_threadpool(guarded, lambda: agent.paid(s, link["id"], "Razorpay webhook")))

    return app


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(build(), host="127.0.0.1", port=5570)
