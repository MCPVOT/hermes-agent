"""A slash handler missing from the runner must not brick every messaging turn (#143844).

``_command_handler_table`` resolved each listed command name to its ``_handle_<name>_command``
method with a bare ``getattr``. One drifted name (in ``_PLAIN_COMMANDS`` / ``_IDLE_COMMANDS`` with no
method on ``GatewayRunner``) made the table build raise ``AttributeError`` on every idle-dispatched
message — before the text was even classified as a command — so every inbound message on every
messaging platform failed. A name with no handler is now omitted with a warning naming the command
and the attribute it expected: that one command is unavailable, the rest of the table still
dispatches, and ``slash.exec`` answers its existing unknown-command notice instead of raising.
"""

from types import SimpleNamespace

import pytest
import pytest_asyncio

from gateway.run import GatewayRunner
from tests.gateway.test_unknown_command import _make_event, _make_runner


def test_the_table_omits_a_name_with_no_handler_and_keeps_the_rest(monkeypatch, caplog):
    runner = _make_runner()
    monkeypatch.setattr(GatewayRunner, "_PLAIN_COMMANDS", (*GatewayRunner._PLAIN_COMMANDS, "no-such"))

    with caplog.at_level("WARNING"):
        table = runner._gateway_plain_command_handlers()

    assert "no-such" not in table
    assert {"status", "help"} <= set(table)
    assert all(callable(handler) for handler in table.values())
    assert any("no-such" in record.getMessage() and "_handle_no_such_command" in record.getMessage()
               for record in caplog.records), [record.getMessage() for record in caplog.records]


def test_the_alias_target_is_the_expected_attribute(monkeypatch, caplog):
    """A missing aliased handler names the method the alias points at, not the synthetic default."""
    runner = _make_runner()
    monkeypatch.setattr(GatewayRunner, "_COMMAND_HANDLER_ALIASES",
                        {**GatewayRunner._COMMAND_HANDLER_ALIASES, "ghost": "_handle_ghost_command"})

    with caplog.at_level("WARNING"):
        table = runner._command_handler_table(("ghost", "status"))

    assert set(table) == {"status"}
    assert any("ghost" in record.getMessage() and "_handle_ghost_command" in record.getMessage()
               for record in caplog.records)


@pytest.mark.asyncio
async def test_a_known_plain_command_still_dispatches_with_a_drifted_name_listed(monkeypatch):
    runner = _make_runner()
    monkeypatch.setattr(GatewayRunner, "_PLAIN_COMMANDS", (*GatewayRunner._PLAIN_COMMANDS, "no-such"))

    result = await runner._handle_message(_make_event("/version"))

    assert isinstance(result, str) and result
    assert "Unknown command" not in result
    assert "Sorry, I encountered an error" not in result


class _RecordingAdapter:
    def __init__(self):
        self.sent = []

    async def send(self, chat_id, content, reply_to=None, metadata=None):
        self.sent.append((chat_id, content))
        return SimpleNamespace(success=True, message_id="fixture")


@pytest_asyncio.fixture
async def owner(tmp_path, monkeypatch):
    from gateway import run
    from gateway.config import GatewayConfig, Platform
    from gateway.session_authority import initialize_session_authority
    from gateway.session_controls import AuthorityConnection

    home = tmp_path / "home"
    home.mkdir()
    (home / "config.yaml").write_text(
        'model: {default: fake-model, provider: custom, base_url: "http://127.0.0.1:9/v1"}\n'
        "gateway: {multiplex_profiles: false}\n")
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(run, "_hermes_home", home)
    runner = run.GatewayRunner(GatewayConfig(sessions_dir=tmp_path / "sessions", multiplex_profiles=False))
    adapter = _RecordingAdapter()
    runner.adapters[Platform.TELEGRAM] = adapter
    authority = await initialize_session_authority(runner, profile_id=str(home), instance_id="table-missing")
    connection = AuthorityConnection(authority, object(), {"user_id": "human"})

    async def dispatch(method, **params):
        return await connection.dispatch({"id": 1, "method": method, "params": params})

    yield SimpleNamespace(dispatch=dispatch, authority=authority, adapter=adapter,
                          runner=runner, home=home, connection=connection, workdir=tmp_path)
    await connection.close()


@pytest.mark.asyncio
async def test_slash_exec_answers_unavailable_when_the_handler_is_omitted(owner, monkeypatch):
    """The single-name table lookup answers the unavailable-command notice instead of KeyError."""
    from gateway.config import Platform
    from gateway.session import SessionSource

    ref = owner.authority.register(SessionSource(
        platform=Platform.TELEGRAM, chat_id="owned-chat", chat_type="dm", user_id="human"))
    monkeypatch.setattr(GatewayRunner, "_command_handler_table", lambda self, names: {})

    reply = await owner.dispatch("slash.exec", session_id=ref.session_id, command="status")

    assert "result" in reply, reply
    output = reply["result"].get("output") or ""
    assert "status" in output and "Unknown command" in output
