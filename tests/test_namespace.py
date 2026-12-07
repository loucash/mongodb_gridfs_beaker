"""Tests for MongoDBGridFSNamespaceManager behavior."""

import importlib.util
import logging
import sys
import types
from unittest import mock

import pymongo
import pytest
from beaker.exceptions import MissingCacheParameter
from gridfs.errors import NoFile

import mongodb_gridfs_beaker
from mongodb_gridfs_beaker import MongoDBGridFSNamespaceManager


@pytest.fixture
def manager(tmp_path):
    """Provide a namespace manager backed by mocked MongoDB clients."""
    with (
        mock.patch.object(mongodb_gridfs_beaker, "Connection"),
        mock.patch.object(mongodb_gridfs_beaker, "GridFS"),
    ):
        yield MongoDBGridFSNamespaceManager(
            "ns",
            url=f"mongodb://localhost/test.namespace_{tmp_path.name}",
            lock_dir=str(tmp_path),
        )


def test_url_is_required(tmp_path):
    """Reject a namespace without a MongoDB URL."""
    with pytest.raises(MissingCacheParameter, match="MongoDB url is required"):
        MongoDBGridFSNamespaceManager("ns", lock_dir=str(tmp_path))


def test_database_is_required(tmp_path):
    """Reject a MongoDB URL without a database name."""
    with pytest.raises(MissingCacheParameter, match="Invalid MongoDB url."):
        MongoDBGridFSNamespaceManager(
            "ns", url="mongodb://localhost", lock_dir=str(tmp_path)
        )


def test_data_dir_sets_lock_dir(tmp_path):
    """Derive the lock directory from data_dir when lock_dir is absent."""
    with (
        mock.patch.object(mongodb_gridfs_beaker, "Connection"),
        mock.patch.object(mongodb_gridfs_beaker, "GridFS"),
    ):
        manager = MongoDBGridFSNamespaceManager(
            "ns",
            url=f"mongodb://localhost/test.data_dir_{tmp_path.name}",
            data_dir=str(tmp_path),
        )

    assert manager.lock_dir == str(tmp_path / "container_mongodb_gridfs_lock")
    assert (tmp_path / "container_mongodb_gridfs_lock").is_dir()


def test_legacy_slaveok_option(tmp_path, monkeypatch):
    """Translate slaveok to the legacy PyMongo connection option."""
    monkeypatch.setattr(mongodb_gridfs_beaker, "IS_PYMONGO3", False)

    with (
        mock.patch.object(mongodb_gridfs_beaker, "Connection") as connection,
        mock.patch.object(mongodb_gridfs_beaker, "GridFS"),
    ):
        MongoDBGridFSNamespaceManager(
            "ns",
            url=f"mongodb://localhost/test.slaveok_{tmp_path.name}?slaveok=true",
            lock_dir=str(tmp_path),
        )

    connection.assert_called_once_with("mongodb://localhost:27017", slaveok=True)


def test_get_creation_lock(manager, tmp_path):
    """Create a file-based creation lock in the namespace lock directory."""
    lock = manager.get_creation_lock("key")

    assert lock.lock_dir.startswith(str(tmp_path))


def test_do_remove_with_legacy_pymongo(manager, monkeypatch):
    """Remove namespace documents with the legacy PyMongo API."""
    monkeypatch.setattr(mongodb_gridfs_beaker, "IS_PYMONGO3", False)
    collection = manager.collection

    manager.do_remove()

    collection.remove.assert_called_once_with({"namespace": "ns"})


def test_getitem_empty_value_returns_none(manager):
    """Treat an empty GridFS file as a missing value."""
    manager.gridfs[1].get_last_version.return_value.read.return_value = b""

    assert manager["key"] is None


def test_getitem_unpickle_error_returns_none(manager, caplog):
    """Return None and log when a stored value cannot be unpickled."""
    manager.gridfs[1].get_last_version.return_value.read.return_value = b"invalid"

    with caplog.at_level(logging.ERROR, logger="mongodb_gridfs_beaker"):
        assert manager["key"] is None

    assert "Failed to unpickle value" in caplog.text


def test_set_value_pickle_error_is_logged(manager, caplog):
    """Skip writing and log when a value cannot be pickled."""
    with (
        mock.patch.object(
            mongodb_gridfs_beaker.pickle, "dumps", side_effect=TypeError("boom")
        ),
        caplog.at_level(logging.ERROR, logger="mongodb_gridfs_beaker"),
    ):
        manager.set_value("key", object())

    manager.gridfs[1].put.assert_not_called()
    assert "Failed to pickle value" in caplog.text


def test_has_key(manager):
    """Report key presence through has_key."""
    manager.gridfs[1].get_last_version.return_value = object()
    assert manager.has_key("key") is True

    manager.gridfs[1].get_last_version.side_effect = NoFile("missing")
    assert manager.has_key("missing") is False


def test_keys(manager):
    """List stored filenames for the namespace."""
    manager.collection.find.return_value = [
        {"filename": "one"},
        {"filename": "two"},
        {},
    ]

    assert manager.keys() == ["one", "two", ""]
    manager.collection.find.assert_called_once_with({"namespace": "ns"})


def test_fallback_connection_import():
    """Use pymongo.connection.Connection when MongoClient is unavailable."""
    if not hasattr(pymongo, "MongoClient"):
        pytest.skip("pymongo already uses the legacy connection module")

    source = mongodb_gridfs_beaker.__file__
    assert source is not None

    original_client = pymongo.MongoClient
    original_module = sys.modules.get("pymongo.connection")
    original_attribute = getattr(pymongo, "connection", None)

    fake_connection = object()
    fake_module = types.ModuleType("pymongo.connection")
    vars(fake_module)["Connection"] = fake_connection

    spec = importlib.util.spec_from_file_location(
        "mongodb_gridfs_beaker_fallback", source
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)

    sys.modules["pymongo.connection"] = fake_module
    vars(pymongo)["connection"] = fake_module
    del pymongo.MongoClient
    try:
        spec.loader.exec_module(module)
        assert module.Connection is fake_connection
    finally:
        pymongo.MongoClient = original_client
        if original_module is None:
            sys.modules.pop("pymongo.connection", None)
        else:
            sys.modules["pymongo.connection"] = original_module
        if original_attribute is None:
            vars(pymongo).pop("connection", None)
        else:
            vars(pymongo)["connection"] = original_attribute
