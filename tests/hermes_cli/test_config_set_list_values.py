"""``hermes config set`` must parse list/mapping literals, not store them as strings.

Before this fix, ``hermes config set platform_toolsets.discord '["file","web"]'``
stored the value as a raw STRING. Every reader that gates on
``isinstance(..., list)`` — ``_get_platform_tools``, ``_get_enabled_set``,
``_get_disabled_set`` — then silently ignored it and fell back to its default,
so the setting looked saved but never took effect (observed in the wild as a
platform running on the wrong toolset bundle for weeks).
"""
import pytest


@pytest.fixture
def user_home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.delenv("HERMES_MANAGED_DIR", raising=False)
    import hermes_cli.config as cfg
    from hermes_cli import managed_scope

    cfg._LOAD_CONFIG_CACHE.clear()
    cfg._RAW_CONFIG_CACHE.clear()
    managed_scope.invalidate_managed_cache()
    return home


def test_list_literal_is_parsed_to_list(user_home):
    from hermes_cli.config import set_config_value, read_raw_config

    set_config_value("platform_toolsets.line", '["clarify", "file", "web"]')
    raw = read_raw_config()
    assert raw["platform_toolsets"]["line"] == ["clarify", "file", "web"]


def test_mapping_literal_is_parsed_to_dict(user_home):
    from hermes_cli.config import set_config_value, read_raw_config

    set_config_value("mcp_servers.demo.env", '{"terminal": "off"}')
    raw = read_raw_config()
    assert raw["mcp_servers"]["demo"]["env"] == {"terminal": "off"}


def test_yaml_flow_list_is_parsed(user_home):
    from hermes_cli.config import set_config_value, read_raw_config

    set_config_value("plugins.enabled", "[model-providers/gemini]")
    raw = read_raw_config()
    assert raw["plugins"]["enabled"] == ["model-providers/gemini"]


def test_invalid_list_literal_is_refused_and_nothing_written(user_home, capsys):
    # Was warn-and-store: every isinstance-gated reader ignored the string while
    # `config get` echoed it back (#114471). The writer now refuses the literal.
    from hermes_cli.config import set_config_value, read_raw_config

    with pytest.raises(SystemExit):
        set_config_value("platform_toolsets.line", '["unclosed')
    captured = capsys.readouterr()
    assert "not valid yaml/json" in captured.err.lower()
    assert "platform_toolsets" not in (read_raw_config() or {})


def test_scalar_values_unaffected(user_home):
    from hermes_cli.config import set_config_value, read_raw_config

    set_config_value("agent.max_turns", "300")
    set_config_value("display.compact", "true")
    set_config_value("tts.provider", "edge")
    raw = read_raw_config()
    assert raw["agent"]["max_turns"] == 300
    assert raw["display"]["compact"] is True
    assert raw["tts"]["provider"] == "edge"


# ---------------------------------------------------------------------------
# Consolidated-cluster additions: multi-line YAML blocks, string-typed-key
# guard, conservative trigger, and load_config round-trip.
# ---------------------------------------------------------------------------


def test_multiline_yaml_list_is_parsed(user_home):
    """A multi-line YAML block list must be stored as a real list."""
    from hermes_cli.config import set_config_value, read_raw_config

    set_config_value(
        "custom_providers",
        "- name: foo\n  base_url: https://foo.example/v1\n"
        "- name: bar\n  base_url: https://bar.example/v1",
    )
    raw = read_raw_config()
    assert raw["custom_providers"] == [
        {"name": "foo", "base_url": "https://foo.example/v1"},
        {"name": "bar", "base_url": "https://bar.example/v1"},
    ]


def test_multiline_yaml_mapping_is_parsed(user_home):
    from hermes_cli.config import set_config_value, read_raw_config

    set_config_value(
        "mcp_servers.demo.env",
        "terminal: off\nbrowser: on",
    )
    raw = read_raw_config()
    assert raw["mcp_servers"]["demo"]["env"] == {
        "terminal": False,
        "browser": True,
    }


def test_string_typed_key_bracket_value_stays_string(user_home):
    """Keys whose DEFAULT_CONFIG type is str must never be coerced —
    even when the value looks like a list literal."""
    from hermes_cli.config import set_config_value, read_raw_config

    set_config_value("approvals.mode", "[off]")
    raw = read_raw_config()
    assert raw["approvals"]["mode"] == "[off]"
    assert isinstance(raw["approvals"]["mode"], str)


def test_dash_prefixed_scalar_not_treated_as_list(user_home):
    """Single-line dash-prefixed scalars ('-5', '--flag') must stay strings
    for non-string-typed keys too — the over-broad leading '-' trigger from
    #88066 is deliberately avoided."""
    from hermes_cli.config import set_config_value, read_raw_config

    set_config_value("weird.flag", "--verbose")
    raw = read_raw_config()
    assert raw["weird"]["flag"] == "--verbose"


def test_plain_scalar_that_parses_to_scalar_kept_as_string(user_home):
    """If yaml.safe_load of a structured-looking value yields a plain scalar,
    keep the original string."""
    from hermes_cli.config import set_config_value, read_raw_config

    # '{}' parses to an empty dict — that IS structured, so check a value
    # that starts with '[' but parses to a scalar is impossible in YAML;
    # instead use a multi-line value whose lines don't match list/dict shape.
    set_config_value("some.note", "line one\nline two without yaml shape")
    raw = read_raw_config()
    assert raw["some"]["note"] == "line one\nline two without yaml shape"


def test_bare_string_into_list_slot_absent_from_defaults_is_refused(user_home, capsys):
    """`plugins.enabled` / `model_catalog.excluded_providers` are omitted from DEFAULT_CONFIG, so the
    container guard did not know them and `config set plugins.enabled a,b` stored a string every
    isinstance(list) reader ignored (#83308, #105706)."""
    from hermes_cli.config import set_config_value, read_raw_config

    for key in ("plugins.enabled", "model_catalog.excluded_providers"):
        with pytest.raises(SystemExit):
            set_config_value(key, "a,b")
        assert "must be a list" in capsys.readouterr().err
    assert read_raw_config() in (None, {})


# ---------------------------------------------------------------------------
# Model-gate keys: the docs offer "auto" OR a list of model-name substrings (#179374)
# ---------------------------------------------------------------------------

GATE_KEYS = ("agent.tool_use_enforcement", "agent.execution_guidance", "agent.intent_ack_continuation")


@pytest.mark.parametrize("key", GATE_KEYS)
def test_model_gate_list_literal_is_parsed_to_list(user_home, key):
    from hermes_cli.config import read_raw_config, set_config_value

    set_config_value(key, '["gpt", "codex"]')
    raw = read_raw_config()
    assert raw["agent"][key.split(".", 1)[1]] == ["gpt", "codex"]


def test_tool_use_enforcement_list_gates_the_follow_through_block(user_home):
    from agent.model_guidance.follow_through import FOLLOW_THROUGH_MODELS
    from agent.system_prompt import _model_gate
    from hermes_cli.config import read_raw_config, set_config_value

    set_config_value("agent.tool_use_enforcement", '["acme"]')
    stored = read_raw_config()["agent"]["tool_use_enforcement"]

    assert _model_gate(stored, "acme-large-1", FOLLOW_THROUGH_MODELS) is True
    assert _model_gate(stored, "claude-opus-5.6", FOLLOW_THROUGH_MODELS) is False  # "auto" would match claude
    assert _model_gate("auto", "claude-opus-5.6", FOLLOW_THROUGH_MODELS) is True


def test_intent_ack_continuation_list_is_the_mode_that_gates(user_home):
    from types import SimpleNamespace

    from agent.agent_runtime_helpers import intent_ack_continuation_mode
    from hermes_cli.config import read_raw_config, set_config_value

    set_config_value("agent.intent_ack_continuation", '["acme"]')
    stored = read_raw_config()["agent"]["intent_ack_continuation"]

    def mode(model):
        return intent_ack_continuation_mode(SimpleNamespace(_intent_ack_continuation=stored, model=model,
                                                           api_mode="codex_responses"))

    assert mode("acme-large-1") == "all"
    assert mode("claude-opus-5.6") == "off"  # "auto" is codex_only for a codex model


def test_a_model_gate_string_form_still_stores_the_string(user_home):
    from hermes_cli.config import read_raw_config, set_config_value

    set_config_value("agent.tool_use_enforcement", '["acme"]')
    set_config_value("agent.tool_use_enforcement", "auto")
    assert read_raw_config()["agent"]["tool_use_enforcement"] == "auto"
    set_config_value("agent.tool_use_enforcement", "true")
    assert read_raw_config()["agent"]["tool_use_enforcement"] == "true"


def test_quoted_list_literal_on_a_gate_key_stays_a_string(user_home):
    from hermes_cli.config import read_raw_config, set_config_value

    set_config_value("agent.tool_use_enforcement", "'[text'")
    assert read_raw_config()["agent"]["tool_use_enforcement"] == "'[text'"


def test_invalid_list_literal_on_a_gate_key_is_refused_and_nothing_written(user_home, capsys):
    from hermes_cli.config import read_raw_config, set_config_value

    with pytest.raises(SystemExit):
        set_config_value("agent.tool_use_enforcement", '["unclosed')
    assert "not valid yaml/json" in capsys.readouterr().err.lower()
    assert "tool_use_enforcement" not in (read_raw_config() or {}).get("agent", {})


def test_plain_string_enum_keys_keep_their_string_form(user_home):
    from hermes_cli.config import read_raw_config, set_config_value

    set_config_value("approvals.mode", "off")
    assert read_raw_config()["approvals"]["mode"] == "off"
