"""Webhook Stripe: подпись, обработка событий, передача оплаченного заказа в Odoo."""

import hashlib
import hmac
import json
import time
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.main import app
from tests.fakes.auth import make_user
from tests.fakes.orders import get_order, make_order

client = TestClient(app)
SECRET = "whsec_unit_test_secret"


@pytest.fixture(autouse=True)
def secret(monkeypatch):
    monkeypatch.setattr(settings, "stripe_webhook_secret", SECRET)


def signed(payload: dict, secret=SECRET, ts=None):
    body = json.dumps(payload).encode()
    ts = ts or int(time.time())
    sig = hmac.new(secret.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
    return body, {"Stripe-Signature": f"t={ts},v1={sig}", "Content-Type": "application/json"}


def event(order_id, kind="checkout.session.completed", **session):
    o = get_order(order_id)
    obj = {"id": o.stripe_session_id, "object": "checkout.session", "payment_status": "paid", "amount_total": o.amount_cents,
           "currency": o.currency, "payment_intent": "pi_9", "client_reference_id": str(o.id)}
    obj.update(session)
    return {"id": "evt_1", "object": "event", "type": kind, "data": {"object": obj}}


@pytest.fixture
def order_id():
    uid, _ = make_user(email="payer@example.com", name="Плательщик")
    return make_order(uid)


@pytest.fixture
def odoo_sync(monkeypatch):
    mock = MagicMock()
    monkeypatch.setattr("app.routers.webhooks.odoo.sync_paid_order", mock)
    return mock


def test_valid_payment_marks_paid_and_syncs_odoo(order_id, odoo_sync):
    body, headers = signed(event(order_id))
    assert client.post("/api/stripe/webhook", content=body, headers=headers).json() == {"received": True}
    assert get_order(order_id).status == "paid"
    args = odoo_sync.call_args.args
    assert args[0] == order_id and args[1] == "payer@example.com" and args[2] == "Плательщик" and args[3] == get_order(order_id).amount_cents


def test_duplicate_delivery_syncs_odoo_once(order_id, odoo_sync):
    body, headers = signed(event(order_id))
    client.post("/api/stripe/webhook", content=body, headers=headers)
    client.post("/api/stripe/webhook", content=body, headers=headers)
    assert odoo_sync.call_count == 1


def test_bad_signature_rejected_and_order_untouched(order_id, odoo_sync):
    body, headers = signed(event(order_id), secret="whsec_other")
    assert client.post("/api/stripe/webhook", content=body, headers=headers).status_code == 400
    assert get_order(order_id).status == "pending" and not odoo_sync.called


def test_missing_signature_rejected(order_id):
    body = json.dumps(event(order_id)).encode()
    assert client.post("/api/stripe/webhook", content=body).status_code == 400


def test_unhandled_event_type_is_acknowledged_and_ignored(order_id, odoo_sync):
    body, headers = signed(event(order_id, kind="charge.refunded"))
    assert client.post("/api/stripe/webhook", content=body, headers=headers).status_code == 200
    assert get_order(order_id).status == "pending" and not odoo_sync.called


def test_unpaid_completed_does_not_sync(order_id, odoo_sync):
    body, headers = signed(event(order_id, payment_status="unpaid"))
    client.post("/api/stripe/webhook", content=body, headers=headers)
    assert get_order(order_id).status == "pending" and not odoo_sync.called


def test_unconfigured_secret_is_500(monkeypatch, order_id):
    monkeypatch.setattr(settings, "stripe_webhook_secret", "whsec_replace_me")
    body, headers = signed(event(order_id))
    assert client.post("/api/stripe/webhook", content=body, headers=headers).status_code == 500
