import pytest
from fastapi.testclient import TestClient

from case_portal.api import create_app


@pytest.fixture()
def client() -> TestClient:
    # A fresh app per test: fresh in-memory store, fresh audit trail.
    return TestClient(create_app(seed=True))
