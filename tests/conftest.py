import os
import tempfile

# Keep tests away from the real shared Graph cache and pause in ~/.cache/hit/graph.
os.environ["HIT_GRAPH_STATE"] = tempfile.mkdtemp(prefix="hit-graph-test-")
