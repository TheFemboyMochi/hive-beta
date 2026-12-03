"""Shared test helpers."""

from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def persona_dir() -> Path:
    """Sample personas for tests.

    The public build ships with only the Hive persona, so its tests bring their
    own cast in tests/fixtures/personas. A full install tests against personas/.
    """
    fixtures = REPO / "tests" / "fixtures" / "personas"
    return fixtures if fixtures.is_dir() else REPO / "personas"
