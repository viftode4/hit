import os
import tempfile

# Keep tests away from the real shared Graph cache and pause in ~/.cache/hit/graph.
os.environ["HIT_GRAPH_STATE"] = tempfile.mkdtemp(prefix="hit-graph-test-")

import pytest
from pathlib import Path


@pytest.fixture(autouse=True)
def _fresh_refused_memo():
    """The remembered-refusals cache (api.media_insights) must not leak between tests."""
    (Path(os.environ["HIT_GRAPH_STATE"]) / "insights-refused.json").unlink(missing_ok=True)
    yield
