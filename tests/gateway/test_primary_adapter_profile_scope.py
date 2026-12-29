"""Regression for #178925: the primary (launch-profile) adapter's lifecycle runs in the launch scope.

In a single-container deployment the profile's `.env` holds the EMAIL_* values and the process
environment does not (the compose file injects none of them). Under multiplex the launch profile is
a tenant like any other: secondary adapters are built and connected inside their profile's runtime
scope, so their background tasks inherit the secret scope. The primary adapter was built and
connected on the unscoped gateway task, so its poll task read `EMAIL_ALLOWED_USERS` through
`get_scoped_secret`'s fail-closed fallback onto `os.environ` (empty), and `_sender_accepted` dropped
every allowlisted sender at DEBUG. Boot and the reconnect watcher now bind the default profile's
scope around the primary adapter create/connect, the way the mid-run hot start already did.
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from agent import secret_scope as ss
from gateway.config import GatewayConfig, Platform, PlatformConfig
from gateway.platforms._shared import get_scoped_secret
from gateway.run import GatewayRunner  # imported here: gateway.run loads the launch .env at import

ALLOWLIST = "alice@example.invalid"


@pytest.fixture
def launch_env(tmp_path, monkeypatch):
    """A launch profile whose only allowlist lives in its `.env`, not in os.environ."""
    home = tmp_path / "hermes"
    home.mkdir()
    (home / ".env").write_text(f"EMAIL_ALLOWED_USERS={ALLOWLIST}\n", encoding="utf-8")
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.delenv("EMAIL_ALLOWED_USERS", raising=False)
    ss.set_multiplex_active(False)
    yield home
    ss.set_multiplex_active(False)


def _runner(multiplex: bool):
    runner = object.__new__(GatewayRunner)
    runner.config = GatewayConfig(platforms={}, multiplex_profiles=multiplex)
    runner.config.platforms[Platform.TELEGRAM] = PlatformConfig(enabled=True, token="test")
    runner._running = False
    runner._shutdown_event = asyncio.Event()
    runner._failed_platforms = {}
    runner.adapters = {}
    runner._platform_lock_takeover_on_start = False
    runner._update_platform_runtime_status = MagicMock()
    runner._abort_startup_if_shutdown_requested = AsyncMock(return_value=False)
    runner._primary_build_print = lambda platform, config: "print"
    return runner


def _read_where():
    """(allowlist as the context sees it, whether a secret scope is installed)."""
    return get_scoped_secret("EMAIL_ALLOWED_USERS", ""), ss.current_secret_scope() is not None


@pytest.mark.asyncio
async def test_boot_builds_and_connects_the_primary_adapter_in_the_launch_profile_scope(launch_env):
    """The adapter's construction and its connect()-spawned task both see the profile's `.env`."""
    ss.set_multiplex_active(True)
    built = {}
    poll_task = {}

    async def _prepare(platform, platform_config, build_print, *, defer_install=False):
        built["allowlist"], built["scoped"] = _read_where()
        return SimpleNamespace(platform=platform)

    async def _connect_adapter(adapter, platform, *, is_reconnect=False, initial=False):
        async def poll():
            poll_task["allowlist"], poll_task["scoped"] = _read_where()

        await asyncio.create_task(poll())
        return True

    runner = _runner(multiplex=True)
    runner._prepare_primary_adapter = _prepare
    runner._connect_adapter_with_timeout = _connect_adapter

    aborted, enabled, skipped, pending = await runner._start_prefilter_platforms()
    raw = await runner._start_connect_pending(pending)

    assert (aborted, enabled, skipped) == (False, 1, [])
    assert (built["scoped"], built["allowlist"]) == (True, ALLOWLIST)
    assert (poll_task["scoped"], poll_task["allowlist"]) == (True, ALLOWLIST)
    assert [outcome for _p, _a, _c, outcome, _e in raw] == ["ok"]


@pytest.mark.asyncio
async def test_single_profile_boot_keeps_the_ambient_environ_and_installs_no_scope(launch_env, monkeypatch):
    """Multiplex off: the single-profile contract is unchanged (no scope, os.environ is the profile's)."""
    monkeypatch.setenv("EMAIL_ALLOWED_USERS", "bob@example.invalid")
    seen = {}

    async def _prepare(platform, platform_config, build_print, *, defer_install=False):
        seen["allowlist"], seen["scoped"] = _read_where()
        return SimpleNamespace(platform=platform)

    runner = _runner(multiplex=False)
    runner._prepare_primary_adapter = _prepare

    aborted, enabled, skipped, pending = await runner._start_prefilter_platforms()

    assert (aborted, enabled, skipped) == (False, 1, [])
    assert (seen["scoped"], seen["allowlist"]) == (False, "bob@example.invalid")
    assert pending[0][0] is Platform.TELEGRAM


@pytest.mark.asyncio
async def test_the_reconnect_watcher_rebuilds_a_primary_adapter_in_the_launch_profile_scope(launch_env):
    """A reconnect attempt's connect()-spawned task sees the same scope as a boot-time one."""
    ss.set_multiplex_active(True)
    rebuilt = {}

    async def _attempt(platform, now):
        async def poll():
            rebuilt["allowlist"], rebuilt["scoped"] = _read_where()

        await asyncio.create_task(poll())
        runner._failed_platforms.clear()
        runner._running = False

    runner = _runner(multiplex=True)
    runner._running = True
    runner._failed_platforms[Platform.TELEGRAM] = {
        "config": PlatformConfig(enabled=True, token="test"),
        "attempts": 1,
        "next_retry": 0.0,
        "queued_at": 0.0,
    }
    runner._reconnect_failed_platform = _attempt

    with patch("gateway.run_adapters.asyncio.sleep", new=AsyncMock(return_value=None)):
        await runner._platform_reconnect_watcher()

    assert (rebuilt["scoped"], rebuilt["allowlist"]) == (True, ALLOWLIST)
