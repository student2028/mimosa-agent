"""Shared test configuration for all tests in the tests/ directory."""

import pytest
from tests.helpers import AuthedTestClient


@pytest.fixture
def auth_headers():
    """Return auth headers with the server's token."""
    import server
    return {"Authorization": f"Bearer {server.AUTH_TOKEN}"}


@pytest.fixture
def authed_client():
    """Return an authenticated TestClient for the server app."""
    import server
    return AuthedTestClient(server.app, server.AUTH_TOKEN)
