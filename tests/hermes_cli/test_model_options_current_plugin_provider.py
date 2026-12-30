"""#165038: ``model.options`` returns a row for the session's current plugin provider.

A model-provider plugin can hold its credential outside env / ``auth.json`` / the credential pool
(an external-process CLI, or the plugin's own config), so ``list_authenticated_providers`` finds
no detectable credential and emits no row — even while the session runs on it. The payload then
has no row for ``ctx.current_provider``, and a client picker cannot show or keep the session's
model. The current provider's row is built from its profile, with the profile's catalog, as the
CLI ``/model`` picker lists it.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from hermes_cli.inventory import ConfigContext, build_model_options_payload, build_models_payload

PROVIDER = "acmeplugin"
SECOND = "acmeplugin-nocatalog"


def _install_plugin(home: Path, name: str, *, fallback_models: tuple[str, ...]) -> None:
    plugin = home / "plugins" / "model-providers" / name
    plugin.mkdir(parents=True)
    (plugin / "plugin.yaml").write_text(f"name: {name}\nkind: model-provider\n", encoding="utf-8")
    (plugin / "__init__.py").write_text(
        "from providers import register_provider\n"
        "from providers.base import ProviderProfile\n"
        f"register_provider(ProviderProfile(name={name!r}, display_name='Acme Plugin', "
        "auth_type='external_process', base_url='acp://acme', process_command='agy-not-installed', "
        f"fallback_models={fallback_models!r}))\n",
        encoding="utf-8")


@pytest.fixture
def plugin_provider(tmp_path):
    """A plugin model-provider whose CLI is not installed (no detectable credential) in HERMES_HOME."""
    import hermes_cli.models_catalog_static as cat
    import providers
    from hermes_cli import auth

    saved_auth = dict(auth.PROVIDER_REGISTRY)
    # Private copies of the shared tables: admission of the plugin stays inside this test.
    mp = pytest.MonkeyPatch()
    mp.setattr(cat, "CANONICAL_PROVIDERS", list(cat.CANONICAL_PROVIDERS))
    mp.setattr(cat, "_canonical_slugs", set(cat._canonical_slugs))
    mp.setattr(cat, "_PROVIDER_LABELS", dict(cat._PROVIDER_LABELS))
    mp.setattr(cat, "PROVIDER_GROUPS", {k: (lbl, desc, list(m)) for k, (lbl, desc, m) in cat.PROVIDER_GROUPS.items()})
    mp.setattr(cat, "_SLUG_TO_GROUP", dict(cat._SLUG_TO_GROUP))
    mp.setattr(cat, "_AGGREGATOR_PROVIDERS", set(cat._AGGREGATOR_PROVIDERS))

    home = Path(os.environ["HERMES_HOME"])
    home.mkdir(parents=True, exist_ok=True)
    _install_plugin(home, PROVIDER, fallback_models=("acme-m1", "acme-m2"))
    _install_plugin(home, SECOND, fallback_models=())
    (home / "config.yaml").write_text(f"model:\n  provider: {PROVIDER}\n  default: acme-m1\n", encoding="utf-8")
    providers.refresh_bound_home()
    assert providers.get_provider_profile(PROVIDER) is not None
    yield home
    mp.undo()
    auth.PROVIDER_REGISTRY.clear()
    auth.PROVIDER_REGISTRY.update(saved_auth)


def _ctx(provider: str = PROVIDER, model: str = "acme-m1", **kw) -> ConfigContext:
    return ConfigContext(
        current_provider=provider, current_model=model, current_base_url="",
        user_providers=kw.pop("user_providers", {}), custom_providers=[],
        excluded_providers=kw.pop("excluded_providers", None),
    )


def _rows(payload: dict, slug: str = PROVIDER) -> list[dict]:
    return [r for r in payload["providers"] if str(r.get("slug", "")).lower() == slug]


def test_model_options_lists_the_current_plugin_provider_with_its_catalog(plugin_provider):
    payload = build_model_options_payload(_ctx())

    rows = _rows(payload)
    assert len(rows) == 1
    row = rows[0]
    assert row["is_current"] is True
    assert row["models"] == ["acme-m1", "acme-m2"]
    assert row["total_models"] == 2
    assert row["name"] == "Acme Plugin"
    assert row["auth_type"] == "external_process"
    assert row["authenticated"] is False
    assert "agy-not-installed" in row["warning"]  # the next step stays visible


def test_the_catalog_falls_back_to_the_saved_model_when_the_profile_has_none(plugin_provider):
    payload = build_model_options_payload(_ctx(provider=SECOND, model="acme-only"))

    rows = _rows(payload, SECOND)
    assert [r["models"] for r in rows] == [["acme-only"]]
    assert rows[0]["total_models"] == 1 and rows[0]["is_current"] is True


def test_a_plugin_provider_that_is_not_current_and_has_no_credentials_gets_no_row(plugin_provider):
    payload = build_model_options_payload(_ctx(provider="openrouter", model="some/model"))

    assert _rows(payload) == []


def test_an_excluded_current_plugin_provider_gets_no_row(plugin_provider):
    payload = build_model_options_payload(_ctx(excluded_providers=[PROVIDER]))

    assert _rows(payload) == []


def test_a_disabled_current_plugin_provider_gets_no_row(plugin_provider):
    payload = build_model_options_payload(_ctx(user_providers={PROVIDER: {"enabled": False}}))

    assert _rows(payload) == []


def test_an_existing_credentialed_row_for_the_current_provider_is_left_alone(plugin_provider):
    """No duplicate or override when the provider already has a row with models."""
    existing = {"slug": PROVIDER, "name": "Acme Plugin", "models": ["live-1", "live-2"],
                "total_models": 2, "is_current": True, "is_user_defined": False, "source": "hermes",
                "authenticated": True}
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("hermes_cli.model_switch.list_authenticated_providers", lambda **_kw: [dict(existing)])
        payload = build_models_payload(_ctx())

    rows = _rows(payload)
    assert len(rows) == 1
    assert rows[0]["models"] == ["live-1", "live-2"]
    assert rows[0]["source"] == "hermes" and rows[0]["authenticated"] is True
