"""What every test here shares."""

from __future__ import annotations

import pytest

from tests._conventions import refuse_network_beyond_this_machine


@pytest.fixture(autouse=True)
def _no_network(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """No test reaches a host beyond this machine, but an integration one: it calls our API."""
    if request.node.get_closest_marker("integration") is None:
        refuse_network_beyond_this_machine(monkeypatch)
