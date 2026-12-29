"""Regression for #178851 — a bundled Bash option's value is not a script path.

``bash -neuo pipefail -c ':'`` put the guard's shell option walk on ``pipefail``: the value-taking
test matched only the exact ``-o`` token, so a short-option cluster ending in ``o`` did not consume
its value and the value was resolved as a script in the cwd — refused outright when the cwd is a
cloud-synced path. The sibling rows pin the mirror misses from the same seam: a bundled ``-c``
(``bash -ec 'sh kill.sh'``) skipped the command-string recursion, and a ``+`` flag (``sh +e kill.sh``)
stopped the walk before the real script operand.
"""

import pytest

from cron.lifecycle_guard import _iter_shell_command_payloads, _references_at, scan_gateway_lifecycle

pytestmark = pytest.mark.platforms("posix")

CLOUD_CWDS = [
    "/Users/x/Library/Mobile Documents/com~apple~CloudDocs",
    "/Users/x/Library/CloudStorage/iCloud~DriveFS",
]
KILL_VERB = "launchctl bootout gui/$(id -u)/ai.hermes.gateway"


def _script(directory, name="kill.sh"):
    path = directory / name
    path.write_text(f"#!/bin/sh\n{KILL_VERB}\n", encoding="utf-8")
    return path


@pytest.mark.parametrize("cwd", CLOUD_CWDS, ids=["mobile-documents", "cloudstorage"])
@pytest.mark.parametrize("cluster,value", [
    ("-neuo", "pipefail"),
    ("-euo", "pipefail"),
    ("-xuo", "pipefail"),
    ("+euo", "pipefail"),
    ("-eO", "extglob"),
    ("+eO", "extglob"),
], ids=["neuo", "euo", "xuo", "plus-euo", "eO", "plus-eO"])
def test_a_bundled_option_value_is_not_a_script_operand(cluster, value, cwd):
    """The value of a cluster's trailing -o/-O is never resolved as a script in the cwd."""
    assert scan_gateway_lifecycle(f"bash {cluster} {value} -c ':'", cwd=cwd) == (False, None)
    assert list(_references_at(["bash", cluster, value, "-c", ":"], 0, cwd)) == []


def test_exact_token_forms_stay_refused_for_a_real_script(tmp_path):
    """`-o pipefail <script>` keeps reading the script operand, as before the cluster fix."""
    kill = _script(tmp_path)
    assert scan_gateway_lifecycle("bash -o pipefail -c ':'", cwd=CLOUD_CWDS[0]) == (False, None)
    for prefix in ("bash -o pipefail", "bash +o pipefail"):
        assert scan_gateway_lifecycle(f"{prefix} {kill}", cwd=str(tmp_path))[0] is True


@pytest.mark.parametrize("cluster", ["-neuo pipefail", "-euo pipefail", "-xuo pipefail"], ids=["neuo", "euo", "xuo"])
def test_a_script_operand_after_a_bundled_option_is_still_read(tmp_path, cluster):
    kill = _script(tmp_path)
    assert scan_gateway_lifecycle(f"bash {cluster} ./kill.sh", cwd=str(tmp_path))[0] is True


def test_a_plain_operand_ending_in_o_is_still_the_script(tmp_path):
    """A script named like an option letter is an operand, not the previous flag's value."""
    script = _script(tmp_path, "do")
    assert scan_gateway_lifecycle("bash -x ./do", cwd=str(tmp_path))[0] is True
    assert [path.name for path, _ in _references_at(["bash", "-n", "do"], 0, str(tmp_path))] == ["do"]


def test_double_dash_and_long_options_are_unchanged(tmp_path):
    kill = _script(tmp_path)
    option_like = _script(tmp_path, "-o")
    assert scan_gateway_lifecycle("bash -- -o", cwd=str(tmp_path))[0] is True
    assert scan_gateway_lifecycle(f"bash -euo pipefail -- {kill}", cwd=str(tmp_path))[0] is True
    assert scan_gateway_lifecycle("bash --norc --noprofile -c ':'", cwd=CLOUD_CWDS[0]) == (False, None)
    assert scan_gateway_lifecycle(f"bash --norc --noprofile {kill}", cwd=str(tmp_path))[0] is True
    assert option_like.exists()


def test_a_bundled_c_still_recurses_into_the_command_string(tmp_path):
    """Sibling miss: `bash -ec 'sh kill.sh'` skipped the -c payload walk (fail-open)."""
    _script(tmp_path)
    assert list(_iter_shell_command_payloads("bash -ec 'sh ./kill.sh'")) == ["sh ./kill.sh"]
    assert list(_iter_shell_command_payloads("bash -cx 'sh ./kill.sh'")) == ["sh ./kill.sh"]
    assert list(_iter_shell_command_payloads("bash -euo pipefail -c 'sh ./kill.sh'")) == ["sh ./kill.sh"]
    for command in ("bash -ec 'sh ./kill.sh'", "bash -cx 'sh ./kill.sh'", "bash -euo pipefail -c 'sh ./kill.sh'"):
        assert scan_gateway_lifecycle(command, cwd=str(tmp_path))[0] is True
    assert list(_references_at(["bash", "-ec", "sh ./kill.sh"], 0, str(tmp_path))) == []


def test_a_plus_flag_before_the_script_operand_is_skipped(tmp_path):
    """Sibling miss: `sh +e kill.sh` stopped the walk at `+e` and never read the script."""
    _script(tmp_path)
    assert [path.name for path, _ in _references_at(["sh", "+e", "./kill.sh"], 0, str(tmp_path))] == ["kill.sh"]
    assert scan_gateway_lifecycle("sh +e ./kill.sh", cwd=str(tmp_path))[0] is True
    assert scan_gateway_lifecycle("bash +e -c ':'", cwd=CLOUD_CWDS[0]) == (False, None)
