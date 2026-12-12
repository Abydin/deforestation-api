import pytest

from app import limits


@pytest.fixture(autouse=True)
def fresh_limits():
    limits.limiter.hits.clear()
    limits.limiter.limit = 1000
    yield
    limits.limiter.hits.clear()
    limits.limiter.limit = None
