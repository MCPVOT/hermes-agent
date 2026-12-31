"""A pool row the credential pool marked terminally dead is not an available xAI credential.

``has_xai_credentials()`` is the cheap presence probe behind xAI tool discovery and web-search
provider availability. A sign-in the pool has already marked ``dead`` after a terminal refresh
failure can never serve a call — the full resolver skips ``STATUS_DEAD`` rows — so the probe
counted a credential the call path then refused ("No xAI credentials available"), and a dead
sign-in next to a working provider also made automatic provider selection ambiguous.
"""
from __future__ import annotations

import json

import pytest


def _row(**overrides):
    row = {"id": "o1", "label": "xai", "auth_type": "oauth", "priority": 0,
           "source": "device_code", "access_token": "pool-access-token",
           "refresh_token": "pool-refresh-token"}
    row.update(overrides)
    return row


@pytest.fixture
def xai_home(tmp_path, monkeypatch):
    root = tmp_path / "hermes-root"
    root.mkdir()
    fakehome = tmp_path / "fakehome"
    fakehome.mkdir()
    monkeypatch.setenv("HOME", str(fakehome))
    monkeypatch.setenv("HERMES_HOME", str(root))
    monkeypatch.delenv("XAI_API_KEY", raising=False)
    import hermes_cli.config as config_mod
    import hermes_cli.auth as auth_mod
    import hermes_constants
    hermes_constants._default_hermes_root_memo = None
    auth_mod._global_auth_store_cache = None
    config_mod.invalidate_env_cache()
    return root


def _write_pool(root, rows):
    (root / "auth.json").write_text(json.dumps({
        "version": 1, "providers": {}, "credential_pool": {"xai-oauth": rows},
    }), encoding="utf-8")


def test_a_dead_pool_row_is_not_an_available_credential(xai_home):
    _write_pool(xai_home, [_row(last_status="dead")])
    from hermes_cli.auth_xai import has_xai_credentials

    assert has_xai_credentials() is False


def test_a_live_pool_row_is_available(xai_home):
    _write_pool(xai_home, [_row()])
    from hermes_cli.auth_xai import has_xai_credentials

    assert has_xai_credentials() is True


def test_a_live_row_next_to_a_dead_one_keeps_the_probe_true(xai_home):
    _write_pool(xai_home, [_row(id="dead1", last_status="dead"), _row(id="live1")])
    from hermes_cli.auth_xai import has_xai_credentials

    assert has_xai_credentials() is True


def test_web_search_provider_is_unavailable_on_a_dead_pool_row(xai_home):
    _write_pool(xai_home, [_row(last_status="dead")])
    from plugins.web.xai.provider import XAIWebSearchProvider

    assert XAIWebSearchProvider().is_available() is False
