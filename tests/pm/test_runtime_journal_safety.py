"""Recovery refuses corrupted metadata and never overwrites unrelated config."""
import json

import pytest

from pm.environments import install_state_dir
from hermes_cli.runtime_state import finish_publication, recover_publication, runtime_lock


def test_invalid_journal_cannot_write_outside_home(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))
    repo = tmp_path / "repo"
    outside = tmp_path / "outside" / "config.yaml"
    outside.parent.mkdir()
    outside.write_text("untouched")
    state = install_state_dir(repo)
    state.mkdir(parents=True)
    journal = state / "publication.json"
    journal.write_text(json.dumps({"config": str(outside), "previous": "eA==", "facts_before": None}))
    with runtime_lock(repo), pytest.raises(RuntimeError, match="outside Hermes state"):
        recover_publication(repo)
    assert outside.read_text() == "untouched"
    assert journal.exists()


def test_recovery_skips_rewriting_untouched_config_and_metadata(tmp_path, monkeypatch):
    """#166016: a publication that failed before modifying an unwritable config.yaml (e.g.
    chattr +i) or plugin metadata must clear publication.json without rewriting the file."""
    import base64
    import hashlib
    from hermes_cli import runtime_state

    home = tmp_path / "home"
    profile = home / "profiles" / "immutable"
    profile.mkdir(parents=True)
    monkeypatch.setenv("HERMES_HOME", str(home))
    repo = tmp_path / "repo"
    repo.mkdir()
    state = install_state_dir(repo)
    state.mkdir(parents=True)
    journal = state / "publication.json"

    config = profile / "config.yaml"
    original = b"plugins:\n  enabled: []\n"
    config.write_bytes(original)
    journal.write_text(json.dumps({
        "config": str(config),
        "previous": base64.b64encode(original).decode(),
        "config_after": hashlib.sha256(b"plugins:\n  enabled: [x]\n").hexdigest(),
        "facts_before": None,
    }))

    def fail_write(path, _data):
        raise PermissionError(1, "Operation not permitted", str(path))

    monkeypatch.setattr(runtime_state, "_atomic_bytes", fail_write)
    with runtime_lock(repo):
        recover_publication(repo)
    assert config.read_bytes() == original
    assert not journal.exists()

    plugins = profile / "plugins"
    target = plugins / "example"
    target.mkdir(parents=True)
    metadata = plugins / ".install-metadata.json"
    old_meta = b"{}\n"
    metadata.write_bytes(old_meta)
    journal.write_text(json.dumps({
        "kind": "plugin",
        "target": str(target),
        "backup": str(plugins / ".previous-unused"),
        "metadata": str(metadata),
        "target_existed": True,
        "facts_before": None,
        "metadata_before": base64.b64encode(old_meta).decode(),
        "metadata_after": base64.b64encode(b'{"example":{}}\n').decode(),
    }))
    with runtime_lock(repo):
        recover_publication(repo)
    assert metadata.read_bytes() == old_meta
    assert not journal.exists()


@pytest.mark.parametrize("payload", [b"{bad", b"[]", b"5", b'"x"', b"null", b"true"], ids=["invalid", "list", "number", "string", "null", "bool"])
def test_both_publication_readers_report_a_corrupt_journal_with_the_same_controlled_error(
        tmp_path, monkeypatch, payload):
    """#179365: one decode rule for the publication journal. A corrupt or non-object publication.json
    makes finish_publication raise the same controlled RuntimeError recover_publication raises —
    never a leaked JSONDecodeError, TypeError or AttributeError — and leaves the file as found."""
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))
    repo = tmp_path / "repo"
    state = install_state_dir(repo)
    state.mkdir(parents=True)
    journal = state / "publication.json"
    journal.write_bytes(payload)

    with pytest.raises(RuntimeError) as recovered:
        recover_publication(repo)
    with pytest.raises(RuntimeError) as finished:
        finish_publication(repo)

    prefix = f"cannot recover dependency publication: {journal}:"
    assert str(recovered.value).startswith(prefix)
    assert str(finished.value).startswith(prefix)
    if payload != b"{bad":
        assert "not a JSON object" in str(finished.value)
        assert "not a JSON object" in str(recovered.value)
    assert journal.read_bytes() == payload


def test_a_valid_publication_journal_still_commits_and_clears(tmp_path, monkeypatch):
    """Valid-input behaviour is unchanged: finish_publication marks the row committed and recovery
    rolls back nothing and removes the journal."""
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))
    repo = tmp_path / "repo"
    state = install_state_dir(repo)
    state.mkdir(parents=True)
    journal = state / "publication.json"
    journal.write_text(json.dumps({"kind": "config", "configs": [], "committed": False, "facts_before": None}))

    finish_publication(repo)

    assert not journal.exists()


def test_missing_publication_journal_keeps_each_readers_contract(tmp_path, monkeypatch):
    """No journal: recover_publication is a no-op; finish_publication keeps its FileNotFoundError
    contract (callers only finish a publication that wrote the journal)."""
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))
    repo = tmp_path / "repo"

    recover_publication(repo)

    with pytest.raises(FileNotFoundError):
        finish_publication(repo)
