"""Shared backend test fixtures."""

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from kosha_core.main import app


@pytest.fixture
def client() -> Iterator[TestClient]:
    """Provide an isolated HTTP test client."""
    with TestClient(app) as test_client:
        yield test_client