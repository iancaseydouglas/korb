import shutil
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
EXAMPLES = ROOT / "examples"
BROKEN = Path(__file__).resolve().parent / "fixtures" / "broken"


@pytest.fixture
def broken(tmp_path):
    """Copy a broken fixture tree into tmp_path so the repo is never written to."""
    def _copy(name: str) -> Path:
        dest = tmp_path / name
        shutil.copytree(BROKEN / name, dest)
        return dest
    return _copy


@pytest.fixture
def examples(tmp_path):
    """A private copy of examples/ (cache_dir points one level up, so keep the same shape)."""
    dest = tmp_path / "repo"
    shutil.copytree(EXAMPLES, dest / "examples")
    return dest / "examples"
