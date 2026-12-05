"""Keep pytest out of tests/load.

The load scripts need a running, seeded stack and minutes of wall time, so they
must never run in the unit suite or in CI. ``testpaths = ["tests"]`` would
otherwise walk into this folder; ignoring every file here stops that even if a
script is one day named ``test_*.py``. The percentile math they share is unit
tested from tests/core/test_load_stats.py instead.
"""

collect_ignore_glob = ["*"]
