"""#179477: an init-time fallback rung built from an agent-CLI plugin keeps its pooled login.

A model-provider plugin whose client hides the login behind a placeholder as ``client.api_key`` has
its pool row identity kept on the client by the router (``remember_pool_entry``). The init-fallback
client kwargs copied ``client.api_key`` (the placeholder) into ``agent.api_key``, so
``bind_init_fallback_runtime`` could not find the placeholder in the rung's pool, cleared the pool,
and a 429 plan limit on the first login never rotated to the second.
"""

from __future__ import annotations

import logging
from pathlib import Path
from unittest.mock import patch

import pytest

PROVIDER = "acme-hidden"
LOGIN_ONE = "login-one"
LOGIN_TWO = "login-two"
PLACEHOLDER = "placeholder"
PLUGIN = '''
import sys
from types import SimpleNamespace as NS
from providers import register_provider
from providers.base import ProviderProfile

LIMITED = {}


class Refused(Exception):
    def __init__(self, status):
        super().__init__("refused")
        self.status_code = status
        self.response = NS(status_code=status, headers={"retry-after": "3600"})


class Client:
    HERMES_SKIP_TRANSPORT_WRAP = True

    def __init__(self, login, base_url):
        self.login = login
        self.api_key, self.base_url = "placeholder", base_url

        def create(**_):
            if login in LIMITED:
                raise Refused(LIMITED[login])
            return NS(model="m", usage=None,
                      choices=[NS(finish_reason="stop", message=NS(role="assistant", content=login))])

        self.chat = NS(completions=NS(create=create))

    def close(self):
        pass

    class HERMES_ASYNC_CLIENT:
        def __init__(self, sync):
            self.api_key, self.base_url = sync.api_key, sync.base_url

            async def create(**kwargs):
                return sync.chat.completions.create(**kwargs)

            self.chat = NS(completions=NS(create=create))


class Profile(ProviderProfile):
    limited = LIMITED

    def create_client(self, *, api_key, base_url, **_):
        return Client(api_key, base_url)


register_provider(Profile(name="acme-hidden", base_url="acp://acme", auth_type="external_process",
                          process_command=sys.executable, default_aux_model="m"))
'''


def _install(home: Path, logins: tuple[str, ...]) -> dict:
    from agent.credential_pool import AUTH_TYPE_OAUTH, PooledCredential, load_pool
    from providers import get_provider_profile, refresh_bound_home

    plugin = home / "plugins" / "model-providers" / PROVIDER
    plugin.mkdir(parents=True)
    (plugin / "plugin.yaml").write_text(f"name: {PROVIDER}\nkind: model-provider\n", encoding="utf-8")
    (plugin / "__init__.py").write_text(PLUGIN, encoding="utf-8")
    refresh_bound_home()
    pool = load_pool(PROVIDER)
    for index, login in enumerate(logins):
        pool.add_entry(PooledCredential(
            provider=PROVIDER, id=f"row{index}", label=login, auth_type=AUTH_TYPE_OAUTH, priority=index,
            source="manual:acme", access_token=login, base_url="acp://acme"))
    profile = get_provider_profile(PROVIDER)
    assert profile is not None
    return profile.limited


def _benched() -> dict[str, object]:
    from agent.credential_pool import load_pool

    return {row.label: row.last_error_code for row in load_pool(PROVIDER).entries() if row.last_status}


def _build_agent(tmp_path, monkeypatch):
    from agent.credential_pool import CredentialPool
    from run_agent import AIAgent

    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    for var in ("ANTHROPIC_API_KEY", "ANTHROPIC_TOKEN", "OPENROUTER_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    tool_defs = [{"type": "function", "function": {
        "name": "web_search", "description": "search", "parameters": {"type": "object", "properties": {}}}}]
    with patch("tools.schemas.get_tool_definitions", return_value=tool_defs), \
         patch("tools.schemas.check_toolset_requirements", return_value={}):
        return AIAgent(
            provider="openai-codex", model="gpt-5.4", api_key=None, base_url=None,
            credential_pool=CredentialPool("openai-codex", []),
            quiet_mode=True, skip_context_files=True, skip_memory=True,
            fallback_model=[{"provider": PROVIDER, "model": "m"}],
        )


def _iterate(caplog, tmp_path, monkeypatch):
    from hermes_constants import get_hermes_home

    limited = _install(get_hermes_home(), (LOGIN_ONE, LOGIN_TWO))
    limited[PLACEHOLDER] = 429  # what the base placeholder client sends is refused on the same plan limit
    limited[LOGIN_ONE] = 429
    with caplog.at_level(logging.WARNING, logger="run_agent"):
        agent = _build_agent(tmp_path, monkeypatch)
    return agent, limited


def test_init_fallback_to_a_plugin_client_keeps_its_credential_pool_bound(caplog, tmp_path, monkeypatch):
    agent, _limited = _iterate(caplog, tmp_path, monkeypatch)

    assert (agent.provider, agent.model) == (PROVIDER, "m")
    assert agent._fallback_activated is True
    assert agent.api_key == LOGIN_ONE  # the pooled login the plugin client was built with, not the placeholder
    assert getattr(agent._credential_pool, "provider", None) == PROVIDER
    assert agent._credential_pool_entry_id == "row0"
    warnings = [record.getMessage() for record in caplog.records if record.levelname == "WARNING"]
    assert not [m for m in warnings if "its key is not in the" in m]


def test_a_429_on_the_first_login_rotates_to_the_next_pooled_login(caplog, tmp_path, monkeypatch):
    from agent.agent_runtime_helpers import recover_with_credential_pool

    agent, _limited = _iterate(caplog, tmp_path, monkeypatch)
    first = agent.client
    assert first.login == LOGIN_ONE
    with pytest.raises(Exception) as refused:
        first.chat.completions.create(messages=[])
    assert getattr(refused.value, "status_code", None) == 429

    recovered, has_retried = False, False
    for _ in range(2):  # first 429 retries once on the same login, then rotates
        recovered, has_retried = recover_with_credential_pool(agent, status_code=429, has_retried_429=has_retried)
        if recovered:
            break

    assert recovered is True
    assert _benched() == {LOGIN_ONE: 429}
    assert agent.api_key == LOGIN_TWO
    assert agent._credential_pool_entry_id == "row1"
    assert agent.client.login == LOGIN_TWO  # the rebuilt plugin client was created with the next login
    answer = agent.client.chat.completions.create(messages=[])
    assert answer.choices[0].message.content == LOGIN_TWO
