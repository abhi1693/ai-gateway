"""Keep public Grok release parsing limited to ASCII version numbers."""

import pytest
from catalog_sync.model_facts import grok_version


def test_grok_release_requires_ascii_digits():
    assert grok_version("1.0.116") == {"version": "1.0.116"}

    with pytest.raises(ValueError, match="Invalid Grok release"):
        grok_version("١.0.116")
