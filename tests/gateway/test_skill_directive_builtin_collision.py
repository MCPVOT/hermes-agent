"""Regression for #177953: explicit ``/skill <name>`` for an installed skill whose slash slug is a
core command name.

The built-in keeps ``/handoff`` (the scan deliberately skips the collided slug), and the notice
sent users to the explicit form — which must therefore load the installed skill by name, alone and
in a stacked invocation, while unknown names still refuse with ``unsupported_command``.
"""
import pytest

from gateway.session_commands import _skill_directive


def _make_skill(skills_dir, name, body=None):
    skill_dir = skills_dir / name
    skill_dir.mkdir(parents=True, exist_ok=True)
    text = body or f"BODY_OF_{name.upper().replace('-', '_')}"
    (skill_dir / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: Synthetic {name} skill\n---\n\n# {name}\n\n{text}\n",
        encoding="utf-8",
    )


@pytest.fixture
def collision_home(tmp_path, monkeypatch):
    """A disposable profile home with real installed skills, discovered by the real scanner."""
    home = tmp_path / "home"
    (home / "skills").mkdir(parents=True)
    (home / "config.yaml").write_text("{}\n", encoding="utf-8")
    monkeypatch.setenv("HERMES_HOME", str(home))
    _make_skill(home / "skills", "handoff")
    _make_skill(home / "skills", "tidy-notes")
    return home


def test_the_builtin_wins_the_slash_name_while_the_skill_stays_installed(collision_home):
    """Precondition: the interactive table omits the collided skill; the built-in resolves."""
    from agent.skill_commands import get_interactive_skill_commands
    from hermes_cli.commands import resolve_command

    table = get_interactive_skill_commands()
    assert "/tidy-notes" in table and "/handoff" not in table
    assert resolve_command("handoff") is not None


def test_explicit_skill_loads_the_installed_skill_a_builtin_command_shadows(collision_home):
    result = _skill_directive("handoff", "", "test-route")
    assert result["type"] == "skill" and result["name"] == "handoff"
    assert "BODY_OF_HANDOFF" in result["message"]


def test_explicit_skill_name_is_normalized_like_the_skill_table(collision_home):
    """``_``/``-`` and case fold to the same installed skill, as the slash table does."""
    _make_skill(collision_home / "skills", "reload_skills")  # slug reload-skills is a reserved name

    result = _skill_directive("Reload_Skills", "", "test-route")
    assert result["type"] == "skill" and result["name"] == "reload_skills"
    assert "BODY_OF_RELOAD_SKILLS" in result["message"]


@pytest.mark.parametrize("first,second", [("handoff", "tidy-notes"), ("tidy-notes", "handoff")])
def test_explicit_skill_stacks_with_a_collision_skill_in_either_order(collision_home, first, second):
    result = _skill_directive(first, f"/{second} do the thing", "test-route")
    assert result["type"] == "skill"
    assert "BODY_OF_HANDOFF" in result["message"] and "BODY_OF_TIDY_NOTES" in result["message"]
    assert "do the thing" in result["message"]


def test_explicit_skill_unknown_name_still_refuses(collision_home):
    from persistence.core.errors import AuthorityRefusal

    with pytest.raises(AuthorityRefusal) as refusal:
        _skill_directive("not-installed", "", "test-route")
    assert refusal.value.reason == "unsupported_command"
