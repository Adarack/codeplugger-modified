"""Keep tests away from the developer's own database, caches and API key."""
import os
import tempfile

_home = tempfile.mkdtemp(prefix="codeplugger-test-")
os.environ["HOME"] = os.environ["USERPROFILE"] = _home
for _name in ("BM_API_KEY", "RADIOID_API_KEY", "REPEATERBOOK_API_TOKEN", "REPEATERBOOK_USER_AGENT",
              "REPEATERBOOK_KEEP_HOURS", "CODEPLUGGER_DATA"):
    os.environ.pop(_name, None)

import pytest


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    """RepeaterBook requests are spaced out; record the waits instead of sleeping."""
    from codeplug import fetchers
    waits = []
    monkeypatch.setattr(fetchers, "_sleep", waits.append)
    monkeypatch.setattr(fetchers, "_last_request", float("-inf"))
    return waits
