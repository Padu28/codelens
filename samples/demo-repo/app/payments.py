"""Payment provider client."""
import os
import requests

PROVIDER_URL = "https://api.payments.example.com/v2"


def charge(customer_id: str, amount_cents: int) -> dict:
    resp = requests.post(
        f"{PROVIDER_URL}/charges",
        json={"customer": customer_id, "amount": amount_cents},
        headers={"Authorization": f"Bearer {os.environ['PAYMENTS_KEY']}"},
        timeout=10,
    )
    resp.raise_for_status()
    return resp.json()
