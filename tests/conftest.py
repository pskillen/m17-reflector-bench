"""Shared fixtures."""

from __future__ import annotations

from collections.abc import Callable

import pytest
from loopback.fake_reflector import FakeReflector


@pytest.fixture
def fake_reflector() -> Callable[..., FakeReflector]:
    """A factory for loopback fake reflectors. Tests run their own event loop, so they start and stop it there."""
    return FakeReflector
