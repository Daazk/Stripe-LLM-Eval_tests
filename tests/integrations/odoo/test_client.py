"""Клиент Odoo: деление ошибок на временные (повторять) и постоянные (не повторять)."""

import http.client
import socket
import xmlrpc.client

import pytest

from app.core.config import settings
from app.integrations.odoo import client as ow


@pytest.mark.parametrize("error,expected", [
    (xmlrpc.client.ProtocolError("u", 429, "Too Many", {}), ow.TransientError),
    (xmlrpc.client.ProtocolError("u", 502, "Bad Gateway", {}), ow.TransientError),
    (xmlrpc.client.ProtocolError("u", 503, "Unavailable", {}), ow.TransientError),
    (xmlrpc.client.ProtocolError("u", 404, "Not Found", {}), ow.PermanentError),
    (xmlrpc.client.ProtocolError("u", 403, "Forbidden", {}), ow.PermanentError),
    (ConnectionRefusedError("refused"), ow.TransientError),
    (socket.timeout("timed out"), ow.TransientError),
    (TimeoutError("t"), ow.TransientError),
    (http.client.RemoteDisconnected("x"), ow.TransientError),
    (xmlrpc.client.Fault(1, "psycopg2.errors.SerializationFailure: could not serialize access"), ow.TransientError),
    (xmlrpc.client.Fault(1, "odoo.exceptions.AccessError: нет прав"), ow.PermanentError),
    (xmlrpc.client.Fault(2, "odoo.exceptions.ValidationError: bad"), ow.PermanentError),
])
def test_error_classification(error, expected):
    def boom():
        raise error
    with pytest.raises(expected):
        ow.OdooClient._guard(boom)


def test_disabled_client_raises_odoo_disabled(monkeypatch):
    monkeypatch.setattr(settings, "odoo_url", "")
    with pytest.raises(ow.OdooDisabled):
        ow.OdooClient()


