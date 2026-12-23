import shutil

import pytest

from ops_agent import database, server


@pytest.fixture(scope="session")
def base_db(tmp_path_factory):
    return database.create(tmp_path_factory.mktemp("shop") / "base.db")


@pytest.fixture
def db(base_db, tmp_path, monkeypatch):
    path = tmp_path / "shop.db"
    shutil.copy(base_db, path)
    monkeypatch.setattr(server, "DB", str(path))
    return path
