"""Smoke tests verifying core backend packages import cleanly."""

import app
import workers


def test_packages_import_cleanly() -> None:
    """Verify app and workers packages expose expected version metadata."""
    assert app.__version__ == "0.1.0"
    assert workers.__version__ == "0.1.0"
