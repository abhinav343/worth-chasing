import hashlib, hmac, json, sys
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
import httpx, numpy as np, pytest
from fastapi.testclient import TestClient
sys.path.insert(0, str(Path(__file__).parents[1]))
import app as webapp
from chase import gate, policy as P, replies as R, world as W
from chase.agent import Agent, demo_cases
from chase.ledger import Ledger
from chase.razorpay import Razorpay, Unconfirmed

T0 = datetime(2026, 11, 4, 9)
NOW = T0 + timedelta(hours=2)
CASE = gate.Case("c", 500, "insufficient_funds", T0)

def retry(at=None, notice=None, amount=500):
    at = at or datetime(2026, 11, 5, 14)
    return gate.Plan("retry_now", amount, at, notice or at - timedelta(hours=24))

def broken(case, plan, now=NOW):
    return {r["id"] for r in gate.check(case, plan, now) if not r["ok"]}

# gate
def test_good_retry_passes(): assert broken(CASE, retry()) == set()
@pytest.mark.parametrize("change,rule", [(dict(retries=3), "cap"), (dict(cause="account_blocked"), "cause"), (dict(mandate_active=False), "active"),
    (dict(mandate_max=400), "limit"), (dict(paid=True), "open"), (dict(hold="stop"), "hold"), (dict(not_before=datetime(2026, 11, 9)), "promise")])
def test_retry_refused(change, rule): assert rule in broken(replace(CASE, **change), retry())
@pytest.mark.parametrize("h,m,ok", [(9, 59, 1), (10, 0, 0), (12, 59, 0), (13, 0, 1), (16, 59, 1), (17, 0, 0), (21, 29, 0), (21, 30, 1)])
def test_peak_edges(h, m, ok): assert ("offpeak" not in broken(CASE, retry(datetime(2026, 11, 6, h, m)))) == bool(ok)
def test_short_notice():
    at = datetime(2026, 11, 5, 14); assert "notice" in broken(CASE, retry(at, at - timedelta(hours=23, minutes=59)))
def test_wrong_amount(): assert "exact" in broken(CASE, retry(amount=501))
def test_after_window(): assert "window" in broken(CASE, gate.Plan("link", 500), T0 + timedelta(days=31))
def test_links(): assert {"links", "risk"} <= broken(replace(CASE, links=2, cause="risk_declined"), gate.Plan("link", 500))
def test_quiet_hours(): assert "hours" in broken(CASE, gate.Plan("link", 500), datetime(2026, 11, 4, 19))
def test_unknown_action(): assert "known" in broken(CASE, gate.Plan("refund", 500))

# simulator
def test_matches_npci():
    _, target, got = W.strain_by_bank(); assert np.abs(target - got).max() < .005
def test_same_luck():
    a, b = (P.play(P.do_nothing, 500, 5) for _ in range(2)); assert a.equals(b)
def test_policies_cannot_see_hidden():
    b = W.Batch(50, 5); assert not {"payday", "self_pay", "temper", "dormant", "link", "call"} & set(b.features())
def test_money_adds_up():
    b = W.Batch(3000, 6); total = 0
    for _ in range(W.ROUNDS): total = total + b.step(P.fixed_retries(b, b.allowed()))
    assert np.allclose(total, b.result().net) and b.retries.max() <= 3 and b.links.max() <= 2
@pytest.fixture(scope="module")
def model(): return P.ValueModel().fit(*P.pilot(12000, 11))
def test_simulator_and_gate_agree(model):
    """Every action in 2,000 simulated cases must also pass the separate gate, with real clock times."""
    b, pol, n = W.Batch(2000, 12), P.uplift_policy(model), 0
    for r in range(W.ROUNDS):
        a = np.where(b.open, pol(b, b.allowed()), 0); off = b.payday_offset()
        for i in np.flatnonzero(a):
            now = NOW + timedelta(days=5 * r)
            c = gate.Case(str(i), int(b.seen.amount[i]), W.CAUSES[b.seen.cause[i]], T0, retries=int(b.retries[i]), links=int(b.links[i]), calls=int(b.calls[i]))
            at = gate.next_debit_slot(now + timedelta(days=int(1 if a[i] == 1 else off[i])))
            assert gate.passes(c, gate.Plan(W.ACTIONS[a[i]], c.amount, at, at - timedelta(hours=24)), now); n += 1
        b.step(a)
    assert n > 1500

# replies
D = datetime(2026, 12, 2, 12)
def test_reply_only_restricts():
    assert R.apply(CASE, dict(meaning="promise", day="2026-12-05")).not_before == datetime(2026, 12, 5, 8)
    for m in R.MEANINGS[1:]: assert R.apply(CASE, dict(meaning=m, day=None)).hold
def test_model_output_not_trusted():
    assert R.validate({"meaning": "refund"}, D)["meaning"] == "other"
    assert R.validate({"meaning": "promise", "day": "2030-01-01"}, D)["day"] is None
    assert R.validate({"meaning": "promise", "day": "rm -rf"}, D)["day"] is None
    assert R.validate(["x"], D)["meaning"] == "other"
def test_falls_back(monkeypatch):
    monkeypatch.setenv("USE_GEMINI", "1"); monkeypatch.setenv("GEMINI_API_KEY", "x")
    monkeypatch.setattr(R, "read_with_gemini", lambda *a: 1 / 0)
    assert R.read("band karo", D)["meaning"] == "stop"

# ledger
def test_ledger_shows_edits():
    l = Ledger(); [l.add("c", "e", NOW, i=i) for i in range(4)]; assert l.first_broken() is None
    l.db.execute("update ledger set body=replace(body,'\"i\": 1','\"i\": 9') where n=2"); assert l.first_broken() == 2

# razorpay
def rz(handler): return Razorpay("rzp_test_x", "s", httpx.Client(transport=httpx.MockTransport(handler)))
def test_live_keys_refused():
    with pytest.raises(ValueError): Razorpay("rzp_live_x", "s")
def test_timeout_does_not_make_two():
    made = []
    def h(req):
        if req.method == "POST": made.append(1); raise httpx.ReadTimeout("slow")
        return httpx.Response(200, json=dict(payment_links=[dict(id="pl1", short_url="u", reference_id="c-1")]))
    assert rz(h).create_link("c-1", 5, "d")["id"] == "pl1" and len(made) == 1
def test_link_expires_before_next_action():
    import time
    seen = {}
    def h(req): seen.update(json.loads(req.content)); return httpx.Response(200, json=dict(id="p", short_url="u"))
    rz(h).create_link("c-1", 5, "d")
    assert seen["amount"] == 500 and 0 < seen["expire_by"] - time.time() < 5 * 86400
def test_unconfirmed():
    def h(req): raise httpx.ConnectError("down")
    with pytest.raises(Unconfirmed): rz(h).create_link("c-1", 5, "d")
def test_failed_link_goes_to_person(model):
    def h(req): raise httpx.ConnectError("down")
    a, s = Agent(model, Ledger(), rz(h)), demo_cases(3)["case-001"]
    s.now = s.now.replace(hour=11); s.proposal = dict(name="x", plan=gate.Plan("link", s.case.amount))
    out = a.approve(s); assert not out["done"] and s.case.hold and s.case.links == 1
    assert a.decide(s)["action"] == "person"

def fake_bank(state, calls, lose=False):
    def h(req):
        p = req.url.path
        if p.endswith("/recurring"):
            calls.append("debit")
            if lose: raise httpx.ReadTimeout("slow")
            return httpx.Response(200, json=dict(razorpay_payment_id="pay_1"))
        if p.endswith("/payments"): return httpx.Response(200, json=dict(items=[] if state is None else [dict(id="pay_1", status=state)]))
        body = json.loads(req.content); calls.append(body); return httpx.Response(200, json=dict(id="order_1"))
    return rz(h)
def planned(model, bank):
    a, s = Agent(model, Ledger(), bank), demo_cases(3)["case-001"]; a.mandate = ("cust_1", "token_1")
    at = gate.next_debit_slot(s.now + timedelta(days=1))
    s.proposal = dict(name="x", plan=gate.Plan("retry_now", s.case.amount, at, at - timedelta(hours=24)))
    assert a.approve(s)["done"]; s.order_due = 0; return a, s
def test_debit_paid(model):
    calls = []; a, s = planned(model, fake_bank("captured", calls))
    assert calls[0]["notification"]["token_id"] == "token_1" and calls[0]["amount"] == s.case.amount * 100
    assert "debit" not in calls; a.move_on(s); assert calls.count("debit") == 1 and s.status == "paid"
def test_debit_failed_then_goes_on(model):
    a, s = planned(model, fake_bank("failed", [])); a.move_on(s)
    assert s.status == "open" and not s.case.debit_pending and s.case.retries == 1 and a.decide(s)
def test_pending_debit_blocks_everything_automatic(model):
    a, s = planned(model, fake_bank("created", [])); a.move_on(s); assert s.case.debit_pending
    assert {o["action"] for o in a.decide(s)["options"] if o["ok"]} <= {"wait", "person"}
def test_lost_debit_is_never_repeated(model):
    calls = []; a, s = planned(model, fake_bank(None, calls, lose=True)); a.move_on(s)
    assert calls.count("debit") == 1 and s.case.hold
def test_stop_means_no_debit(model):
    calls = []; a, s = planned(model, fake_bank("captured", calls)); a.reply(s, "band karo"); a.move_on(s); assert "debit" not in calls

def test_debit_waits_for_real_notice_and_reply_still_stops_it(model):
    calls = []; a, s = planned(model, fake_bank("captured", calls)); s.order_due = 9e12; a.move_on(s)
    assert "debit" not in calls and s.case.debit_pending
    a.reply(s, "band karo"); s.order_due = 0; a.move_on(s); assert "debit" not in calls and s.status == "open"
def test_waiting_debit_goes_out_once(model):
    calls = []; a, s = planned(model, fake_bank("captured", calls)); s.order_due = 9e12; a.move_on(s); s.order_due = 0
    a.move_on(s); a.move_on(s); assert calls.count("debit") == 1 and s.status == "paid"
@pytest.mark.parametrize("code,state,status,held", [(200, "", "open", False), (400, "paid", "paid", False), (400, "created", "open", True)])
def test_old_link_is_closed_first(model, code, state, status, held):
    bank = rz(lambda q: httpx.Response(code, json={}) if q.url.path.endswith("/cancel") else httpx.Response(200, json=dict(status=state)))
    a, s = Agent(model, Ledger(), bank), demo_cases(3)["case-001"]; s.link_id = "plink_1"; a.move_on(s)
    assert s.status == status and bool(s.case.hold) == held
def test_second_payment_is_flagged(model):
    a, s = Agent(model, Ledger(), Razorpay("", "")), demo_cases(3)["case-001"]
    assert a.paid(s, "one", "x") and not a.paid(s, "one", "x") and not a.paid(s, "two", "x")
    assert [e["event"] for e in a.ledger.entries(s.case.id)] == ["paid", "paid_again"]
def test_other_sites_cannot_press_approve(web):
    assert web.post("/api/cases/case-002/next", headers=dict(origin="https://evil.example")).status_code == 403
    assert web.post("/api/cases/case-002/next", headers=dict(origin="http://testserver")).status_code == 200
def test_double_click_acts_once(web):
    from concurrent.futures import ThreadPoolExecutor
    u = "/api/cases/case-004"; web.post(u + "/decide")
    with ThreadPoolExecutor(8) as ex: codes = [r.status_code for r in ex.map(lambda _: web.post(u + "/approve"), range(8))]
    assert codes.count(200) == 1 and codes.count(409) == 7

def test_alarm():
    from chase import monitor as M
    r = np.random.default_rng(0); a, u = r.normal(.5, .5, 4500), r.normal(.3, .5, 500)
    assert not M.check(a, u, .2).alarm and M.check(a, u, .5).alarm
    with pytest.raises(ValueError): M.check(a, u[:50], .2)

# web app
@pytest.fixture
def web(model): return TestClient(webapp.build(model, Razorpay("", ""), Ledger()))
def test_full_case(web):
    for i in range(1, 41):
        u = f"/api/cases/case-{i:03}"
        for _ in range(6):
            assert web.post(u + "/decide").status_code == 200
            assert web.post(u + "/approve").json()["result"]["done"]
            v = web.post(u + "/next").json()
        assert v["status"] == "closed" and v["retries"] <= 3 and v["links"] <= 2 and v["calls"] <= 1
        assert web.post(u + "/decide").status_code == 409
    assert web.get("/api/cases").json()["broken"] is None
def test_stop_reply_stops(web):
    u = "/api/cases/case-002"; v = web.post(u + "/reply", json=dict(text="band karo")).json(); assert v["hold"]
    p = web.post(u + "/decide").json()["proposal"]
    assert p["action"] == "person" and "check" in p["name"] and "Nobody calls" in p["why"]
def test_reply_calls_off_planned_debit(model):
    for text, gone in [("band karo", True), ("will pay on 28th", True), ("kal pakka", False)]:
        a, s = Agent(model, Ledger(), Razorpay("", "")), demo_cases(3)["case-001"]
        at = gate.next_debit_slot(s.now + timedelta(days=1)); s.proposal = dict(name="x", plan=gate.Plan("retry_now", s.case.amount, at, at - timedelta(hours=24)))
        assert a.approve(s)["done"] and s.case.retries == 1
        a.reply(s, text); assert (s.case.debit_at is None) == gone and s.case.retries == (0 if gone else 1)
def test_one_action_at_a_time(web):
    u = "/api/cases/case-005"; web.post(u + "/decide"); web.post(u + "/approve")
    p = web.post(u + "/decide").json()["proposal"]; assert p["action"] == "wait"
    assert all(o["extra"] is None for o in p["options"] if not o["ok"])
def test_approve_twice(web):
    u = "/api/cases/case-003"; web.post(u + "/decide"); web.post(u + "/approve"); assert web.post(u + "/approve").status_code == 409
def test_webhook(web, monkeypatch):
    monkeypatch.setenv("RAZORPAY_WEBHOOK_SECRET", "w")
    amt = web.get("/api/cases/case-004").json()["amount"]
    def send(paise, sig=None):
        raw = json.dumps(dict(event="payment_link.paid", payload=dict(payment_link=dict(entity=dict(id="p", reference_id="case-004-1", amount_paid=paise))))).encode()
        return web.post("/webhook", content=raw, headers={"x-razorpay-signature": sig or hmac.new(b"w", raw, hashlib.sha256).hexdigest(), "x-razorpay-event-id": "e1"})
    assert send(amt * 100, "bad").status_code == 400
    assert send(100).json()["used"] is False
    assert send(amt * 100).json()["used"] is True
    assert send(amt * 100).json()["used"] is False
    assert web.post("/api/cases/case-004/decide").status_code == 409
