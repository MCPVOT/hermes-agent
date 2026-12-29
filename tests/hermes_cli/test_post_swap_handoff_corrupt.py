"""A corrupt post-swap hand-off fails clearly instead of crashing bootstrap on every retry (#165424).

The legacy ``hermes update --post-swap FILE`` continuation read the hand-off with a bare
``json.loads`` and unlinked it only after a successful read; the writer wrote the final path in
place, so a hand-off truncated by a killed update raised ``JSONDecodeError`` out of
``hermes_bootstrap`` every time and the file was never cleaned up. The writer now renames a complete
temp file into place, the reader raises one typed error naming the file, and the continuation
removes the bad hand-off, prints one actionable line and exits non-zero.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from hermes_cli import update_handoff
from hermes_cli.update_handoff import _continue_legacy_post_swap, read_handoff, write_handoff


def _receipts(home: Path) -> Path:
    return home / "logs" / "update_receipts"


def test_write_handoff_renames_a_complete_file_into_place(tmp_path, monkeypatch):
    """A write that dies before the rename leaves nothing at the hand-off path a retry would read."""
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))

    def crash(*_args, **_kwargs):
        raise OSError("simulated kill before rename")

    monkeypatch.setattr(update_handoff.os, "replace", crash)
    with pytest.raises(OSError):
        write_handoff({"receipt": {"update_id": "x"}})

    receipts = _receipts(tmp_path)
    assert not list(receipts.glob("post_swap_*.json")) and not list(receipts.glob("*.tmp"))


def test_write_handoff_round_trips_through_read_handoff(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    payload = {"receipt": {"update_id": "x", "outcome": "running"}, "branch": "main",
               "plan": {"install_method": "git"}}

    path = write_handoff(payload)

    assert path.parent == _receipts(tmp_path) and path.name == f"post_swap_{os.getpid()}.json"
    assert read_handoff(path) == payload
    # The reader still accepts a BOM: earlier releases wrote utf-8-sig.
    bom = tmp_path / "bom.json"
    bom.write_text(json.dumps(payload), encoding="utf-8-sig")
    assert read_handoff(bom) == payload


@pytest.mark.parametrize("text", ['{"receipt": {"update_id": "x"', "not json at all", "[]"])
def test_read_handoff_raises_one_typed_error_for_a_damaged_file(tmp_path, text):
    path = tmp_path / "post_swap_123.json"
    path.write_text(text, encoding="utf-8")
    typed = getattr(update_handoff, "HandoffCorrupt", ())

    with pytest.raises(ValueError) as caught:
        read_handoff(path)

    assert isinstance(caught.value, typed), f"{type(caught.value).__name__}: {caught.value}"
    assert str(path) in str(caught.value)


def test_a_corrupt_handoff_is_removed_and_reported_once(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    path = _receipts(tmp_path) / "post_swap_123.json"
    path.parent.mkdir(parents=True)
    path.write_text('{"receipt": {"update_id": "x"', encoding="utf-8")

    code = _continue_legacy_post_swap(path, argv_tail=["--yes"])

    stderr = capsys.readouterr().err
    assert code == 1 and not path.exists()
    assert str(path) in stderr and "hermes update" in stderr and "Traceback" not in stderr


def test_a_retry_after_a_corrupt_handoff_continues_with_a_valid_one(tmp_path, monkeypatch):
    from hermes_cli import _old_updater

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    seen = []
    monkeypatch.setattr(_old_updater, "_run_child", lambda request: seen.append(request) or (0, {}))

    path = _receipts(tmp_path) / "post_swap_123.json"
    path.parent.mkdir(parents=True)
    path.write_text("{", encoding="utf-8")
    assert _continue_legacy_post_swap(path, argv_tail=["--yes"]) == 1

    payload = {"receipt": {"update_id": "ok"}, "plan": {"install_method": "git"}}
    path.write_text(json.dumps(payload), encoding="utf-8")

    assert _continue_legacy_post_swap(path, argv_tail=["--yes"]) == 0
    assert seen == [{**payload, "desktop": False, "windows_resume": None,
                     "assume_yes": True, "restart_update": False}]
    assert not path.exists()


@pytest.mark.live_system_guard_bypass
def test_bootstrap_reports_a_corrupt_handoff_without_a_traceback(tmp_path):
    """The shipped ``--post-swap`` argv on a truncated hand-off: exit 1, one clear line, no traceback,
    the bad file removed so the same command succeeds once a valid hand-off is there."""
    source = Path(__file__).resolve().parents[2]
    root = tmp_path / "updated checkout"
    package = root / "hermes_cli"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    (package / "main.py").write_text(
        "import hermes_bootstrap\nraise AssertionError('current CLI parsed a legacy continuation')\n",
        encoding="utf-8",
    )
    for relative in ("hermes_bootstrap.py", "hermes_cli/update_handoff.py", "hermes_cli/_old_updater.py"):
        shutil.copy2(source / relative, root / relative)
    shutil.copytree(source / "hermes_agent", root / "hermes_agent", ignore=shutil.ignore_patterns("__pycache__"))
    (package / "_update_takeover.py").write_text(
        "import json, sys\nfrom pathlib import Path\n"
        "request = json.loads(Path(sys.argv[1]).read_text())\n"
        "assert request['receipt']['update_id'] == 'old-correlation'\n"
        "Path(sys.argv[2]).write_text(json.dumps({'resume_handled': True}), encoding='utf-8')\n",
        encoding="utf-8",
    )
    home = tmp_path / "home"
    home.mkdir()
    handoff = home / "post_swap_3185.json"
    handoff.write_text('{"legacy_handoff": "truncated', encoding="utf-8")
    env = {key: value for key, value in os.environ.items()
           if not key.startswith(("HERMES_", "PYTHON", "UV_"))}
    env.update(HOME=str(home), HERMES_HOME=str(home))
    argv = [sys.executable, "-B", "-m", "hermes_cli.main", "update", "--yes",
            "--no-gateway-restart", "--branch", "main", "--post-swap", str(handoff)]

    broken = subprocess.run(argv, cwd=root, env=env, capture_output=True, text=True, timeout=30, check=False)

    output = broken.stdout + broken.stderr
    assert broken.returncode == 1, output
    assert "Traceback" not in output and "JSONDecodeError" not in output
    assert str(handoff) in broken.stderr and "hermes update" in broken.stderr
    assert not handoff.exists()

    payload = {"gateway_mode": False, "had_desktop_app_before_update": True, "windows_gateway_resume": None,
               "plan": {"install_method": "git"}, "receipt": {"update_id": "old-correlation", "outcome": "running"}}
    handoff.write_text(json.dumps(payload), encoding="utf-8")
    retried = subprocess.run(argv, cwd=root, env=env, capture_output=True, text=True, timeout=30, check=False)
    assert retried.returncode == 0, retried.stdout + retried.stderr
    assert not handoff.exists()
