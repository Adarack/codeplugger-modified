"""Keep tests away from the developer's own database, caches and API key."""
import os
import tempfile

_home = tempfile.mkdtemp(prefix="codeplugger-test-")
os.environ["HOME"] = os.environ["USERPROFILE"] = _home
os.environ.pop("BM_API_KEY", None)
os.environ.pop("CODEPLUGGER_DATA", None)
