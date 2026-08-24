"""Tests for multi-account support: _set_account selects URL + token per call."""
import main


def test_uchile_returns_its_base_url():
    assert main._set_account("uchile") == "https://canvas.fen.uchile.cl"


def test_udd_returns_its_base_url():
    assert main._set_account("udd") == "https://udd.instructure.com"


def test_unknown_account_returns_none():
    assert main._set_account("harvard") is None


def test_headers_follow_selected_account():
    main._set_account("uchile")
    uchile_auth = main._headers()["Authorization"]
    main._set_account("udd")
    udd_auth = main._headers()["Authorization"]

    # Each account produces its own bearer token, and they differ.
    assert uchile_auth.startswith("Bearer ")
    assert udd_auth.startswith("Bearer ")
    assert uchile_auth != udd_auth
    assert udd_auth.endswith(main.ACCOUNTS["udd"][1])


def test_account_without_token_returns_none(monkeypatch):
    monkeypatch.setitem(main.ACCOUNTS, "empty", ("https://x.instructure.com", ""))
    assert main._set_account("empty") is None
