import os
import sys
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtWidgets import QApplication


@pytest.fixture(scope="session")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


@pytest.fixture()
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("BILI_ORDER_DATA_DIR", str(tmp_path))
    from app.config import ConfigStore

    return ConfigStore(data_dir=tmp_path)
