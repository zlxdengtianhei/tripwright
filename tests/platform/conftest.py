"""The hosted site answers with real sources by default; its tests must not reach them."""
from __future__ import annotations

import pytest


@pytest.fixture(scope="session", autouse=True)
def no_lookup_leaves_the_machine():
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("TRIPWRIGHT_PROVIDERS", "synthetic")
        yield
