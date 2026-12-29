"""Resolve listed slash-command names to their runner handlers, tolerating a missing handler.

``_command_handler_table`` on ``GatewayRunner`` builds this table eagerly for every idle-dispatched
message (``run_inbound.py::_hm_dispatch_canonical_command`` builds both the plain and idle tables
before looking the message's command up). A bare ``getattr`` meant one listed name whose
``_handle_<name>_command`` (or alias target) does not exist on the runner raised ``AttributeError``
for every message — before it was even classified as a command — turning a naming drift into a total
messaging outage (#143844).

A name with no handler is omitted here and logged with the attribute it expected, so handler drift
stays visible in ``gateway.log`` while only that one command is unavailable; the rest of the table
dispatches as before.
"""

from __future__ import annotations

import logging
from typing import Any, Callable, Iterable, Mapping

logger = logging.getLogger("gateway.run")


def command_handler_table(runner: Any, names: Iterable[str],
                          aliases: Mapping[str, str]) -> dict[str, Callable[..., Any]]:
    """``{name: bound handler}`` for the ``names`` that resolve on *runner*, skipping the rest.

    The attribute is ``aliases[name]`` when the name is aliased, else ``_handle_<name>_command``
    with ``-`` folded to ``_`` — the one naming rule both the idle and the busy dispatcher rely on.
    A missing attribute is logged at WARNING (command and expected attribute, never silent).
    """
    table: dict[str, Callable[..., Any]] = {}
    for name in names:
        attribute = aliases.get(name, f"_handle_{name.replace('-', '_')}_command")
        handler = getattr(runner, attribute, None)
        if handler is None:
            logger.warning(
                "Slash command /%s has no handler on this gateway (%s is missing) — it is unavailable, "
                "other commands still dispatch", name, attribute,
            )
            continue
        table[name] = handler
    return table
