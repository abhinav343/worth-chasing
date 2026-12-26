"""Payment links in Razorpay test mode. Refuses live keys. With no keys it runs dry and says so."""
import hashlib
import hmac
import os
import time

import httpx

URL = "https://api.razorpay.com/v1/payment_links"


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


def signature_ok(body: bytes, signature: str, secret: str) -> bool:
    if not secret or not signature:
        return False
    return hmac.compare_digest(hmac.new(secret.encode(), body, hashlib.sha256).hexdigest(), signature)
