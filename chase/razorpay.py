"""Payment links and AutoPay debits in Razorpay test mode. Refuses live keys. With no keys it runs dry and says so.

Debits use Razorpay's two-step flow: an order carries the 24-hour notice, and the debit is a second request.
In that flow Razorpay doesn't retry on its own, so our count of three retries is the real count.
"""
import hashlib
import hmac
import os
import time

import httpx

API = "https://api.razorpay.com/v1"
URL = API + "/payment_links"


TEST_EMAIL, TEST_PHONE = "customer@example.com", "9000090000"     # placeholders, no real person


class Unconfirmed(Exception):
    """We can't tell whether the link was made, so a person must look before anything else is sent."""


class Razorpay:
    def __init__(self, key=None, secret=None, client=None):
        self.key = key if key is not None else os.environ.get("RAZORPAY_KEY_ID", "")
        secret = secret if secret is not None else os.environ.get("RAZORPAY_KEY_SECRET", "")
        if self.key and not self.key.startswith("rzp_test_"):
            raise ValueError("Only Razorpay test keys (rzp_test_...) are allowed")
        self.live = bool(self.key and secret)
        self.http = client or httpx.Client(auth=(self.key, secret), timeout=10)

    @property
    def mode(self):
        return "Razorpay test mode" if self.live else "Dry run, no Razorpay keys set"

    def _find(self, reference):
        r = self.http.get(URL, params={"reference_id": reference})
        r.raise_for_status()
        return next((x for x in r.json().get("payment_links", []) if x.get("reference_id") == reference), None)

    def create_link(self, reference, rupees, description):
        """Make one link per reference. After a timeout, look before trying again, so nobody gets two."""
        if not self.live:
            return dict(id="dry-run", url=None, note="No Razorpay keys, so no link was made")
        body = dict(amount=int(rupees) * 100, currency="INR", reference_id=reference, description=description,
                    notify=dict(sms=False, email=False), reminder_enable=False,
                    # dead before the next action can start, so a link and a retry can't both collect
                    expire_by=int(time.time()) + 5 * 24 * 3600 - 600)
        for _ in range(2):
            try:
                r = self.http.post(URL, json=body)
                if r.status_code < 500:
                    r.raise_for_status()
                    return dict(id=r.json()["id"], url=r.json()["short_url"], note="Made in test mode")
            except httpx.TransportError:
                pass
            try:
                found = self._find(reference)
            except httpx.HTTPError as e:
                raise Unconfirmed("Razorpay didn't answer, and we couldn't check whether the link exists") from e
            if found:
                return dict(id=found["id"], url=found["short_url"], note="Razorpay timed out, but the link was already made")
        raise Unconfirmed("Razorpay failed twice")

    def cancel_link(self, id):
        """Raises if the link can't be shown to be dead. Returns True if it had already been paid."""
        r = self.http.post(f"{URL}/{id}/cancel")
        if r.status_code < 400:
            return False
        state = self._json("GET", f"/payment_links/{id}")["status"]
        if state not in ("paid", "cancelled", "expired"):
            raise Unconfirmed("The old link may still work")
        return state == "paid"

    # --- AutoPay debits ---------------------------------------------------------------
    def _json(self, method, path, **kw):
        r = self.http.request(method, API + path, **kw)
        r.raise_for_status()
        return r.json()

    def new_mandate_order(self, max_rupees):
        """Step one of a test mandate. The checkout page on /register does the rest."""
        c = self._json("POST", "/customers", json=dict(name="Test Customer", email=TEST_EMAIL, contact=TEST_PHONE, fail_existing="0"))
        o = self._json("POST", "/orders", json=dict(amount=100, currency="INR", customer_id=c["id"], method="upi", token=dict(
            max_amount=int(max_rupees) * 100, expire_at=int(time.time()) + 365 * 86400, frequency="as_presented")))
        return dict(customer=c["id"], order=o["id"])

    def token_of(self, payment_id):
        p = self._json("GET", f"/payments/{payment_id}")
        return p.get("customer_id"), p.get("token_id")

    def send_notice(self, reference, rupees, token, seconds_ahead):
        """Creates the order, which makes Razorpay send the notice. Moves no money."""
        o = self._json("POST", "/orders", json=dict(amount=int(rupees) * 100, currency="INR", payment_capture=True, receipt=reference,
                       notification=dict(token_id=token, payment_after=int(time.time() + seconds_ahead))))
        return o["id"]

    def debit(self, order, rupees, customer, token):
        """One request, never repeated. If the answer is lost, look at the order instead of trying again."""
        try:
            r = self.http.post(API + "/payments/create/recurring", json=dict(
                email=TEST_EMAIL, contact=TEST_PHONE, amount=int(rupees) * 100, currency="INR", order_id=order,
                customer_id=customer, token=token, recurring=True, description="Retry of a missed AutoPay debit"))
            if r.status_code < 500:
                r.raise_for_status()
                return r.json().get("razorpay_payment_id")
        except httpx.TransportError:
            pass
        try:
            seen = self._json("GET", f"/orders/{order}/payments").get("items", [])
        except httpx.HTTPError as e:
            raise Unconfirmed("Can't tell whether the debit was sent") from e
        if not seen:
            raise Unconfirmed("Razorpay didn't answer and shows no debit yet")
        return seen[0]["id"]

    def outcome(self, order):
        """paid, failed, or pending."""
        states = {p["status"] for p in self._json("GET", f"/orders/{order}/payments").get("items", [])}
        return "paid" if "captured" in states else "failed" if states == {"failed"} else "pending"


def signature_ok(body: bytes, signature: str, secret: str) -> bool:
    if not secret or not signature:
        return False
    return hmac.compare_digest(hmac.new(secret.encode(), body, hashlib.sha256).hexdigest(), signature)
