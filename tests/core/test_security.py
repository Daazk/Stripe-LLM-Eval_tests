"""Пароли и токены сессий."""

from app.core import security


def test_password_hash_and_verify():
    h = security.hash_password("correct horse battery")
    assert h.startswith("$argon2id$") and h != security.hash_password("correct horse battery")  # соль разная
    assert security.verify_password(h, "correct horse battery")
    assert not security.verify_password(h, "wrong")


def test_missing_user_never_verifies():
    assert security.verify_password(None, "anything") is False


def test_garbage_hash_does_not_raise():
    assert security.verify_password("not-a-hash", "x") is False


def test_rehash_detection():
    assert not security.password_needs_rehash(security.hash_password("x" * 12))
    assert security.password_needs_rehash("$argon2id$v=19$m=8,t=1,p=1$c29tZXNhbHQ$aGFzaGhhc2hoYXNo")  # слабые параметры


def test_tokens_are_random_and_hashed_deterministically():
    a, b = security.new_session_token(), security.new_session_token()
    assert a != b and len(a) >= 43
    assert security.hash_token(a) == security.hash_token(a) != security.hash_token(b) and len(security.hash_token(a)) == 64
