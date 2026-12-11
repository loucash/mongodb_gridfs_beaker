import logging
from unittest import mock

import pymongo
import pytest
from gridfs.errors import FileExists, NoFile
from pymongo.errors import DuplicateKeyError

import mongodb_gridfs_beaker
from mongodb_gridfs_beaker import MongoDBGridFSNamespaceManager, _pop_slaveok


@pytest.fixture
def connect(tmp_path):
    counter = [0]

    def _connect(url_template):
        # Clients are cached per database and collection.
        counter[0] += 1
        url = url_template % (f"test.conn{counter[0]}_{tmp_path.name}")
        MongoDBGridFSNamespaceManager("ns", url=url, lock_dir=str(tmp_path))
        return client

    with (
        mock.patch.object(mongodb_gridfs_beaker, "Connection") as client,
        mock.patch.object(mongodb_gridfs_beaker, "GridFS"),
    ):
        yield _connect


def test_plain_url(connect):
    client = connect("mongodb://localhost/%s")
    client.assert_called_once_with("mongodb://localhost:27017")


def test_credentials_go_into_client_uri(connect):
    client = connect("mongodb://us%%40er:p%%2Fw%%2Bd@localhost:27017/%s")
    client.assert_called_once_with("mongodb://us%40er:p%2Fw%2Bd@localhost:27017/test")
    client.return_value.__getitem__.return_value.authenticate.assert_not_called()


def test_password_is_not_logged(connect, caplog):
    with caplog.at_level(logging.DEBUG, logger="mongodb_gridfs_beaker"):
        connect("mongodb://user:s3cret@localhost/%s")
    assert "user" in caplog.text
    assert "s3cret" not in caplog.text


def test_slaveok(connect):
    client = connect("mongodb://localhost/%s?slaveok=true")
    client.assert_called_once_with(
        "mongodb://localhost:27017", readPreference="secondaryPreferred"
    )


def test_slaveok_false(connect):
    client = connect("mongodb://localhost/%s?slaveOk=false")
    client.assert_called_once_with("mongodb://localhost:27017")


def test_replicaset(connect):
    client = connect("mongodb://host1,host2:27018/%s?replicaSet=rs0")
    client.assert_called_once_with(
        "mongodb://host1:27017,host2:27018", replicaset="rs0"
    )


def test_slaveok_and_replicaset(connect):
    client = connect("mongodb://localhost/%s?slaveok=true&replicaSet=rs0")
    client.assert_called_once_with(
        "mongodb://localhost:27017",
        readPreference="secondaryPreferred",
        replicaset="rs0",
    )


@pytest.mark.parametrize(
    "url, expected",
    [
        ("mongodb://h/db.c", ("mongodb://h/db.c", False)),
        ("mongodb://h/db.c?slaveok=true", ("mongodb://h/db.c", True)),
        (
            "mongodb://h/db.c?slaveOk=1&replicaSet=rs0",
            ("mongodb://h/db.c?replicaSet=rs0", True),
        ),
        (
            "mongodb://h/db.c?replicaSet=rs0;slaveok=false",
            ("mongodb://h/db.c?replicaSet=rs0", False),
        ),
    ],
)
def test_pop_slaveok(url, expected):
    assert _pop_slaveok(url) == expected


def test_client_accepts_the_arguments():
    client = pymongo.MongoClient(
        "mongodb://us%40er:p%2Fw%2Bd@localhost:27017/test",
        readPreference="secondaryPreferred",
        replicaset="rs0",
        connect=False,
    )
    assert client.read_preference.mongos_mode == "secondaryPreferred"


def test_bytes_keys_are_stored_as_text(tmp_path):
    with (
        mock.patch.object(mongodb_gridfs_beaker, "Connection") as client,
        mock.patch.object(mongodb_gridfs_beaker, "GridFS") as gridfs,
    ):
        manager = MongoDBGridFSNamespaceManager(
            "ns",
            url=f"mongodb://localhost/test.keys_{tmp_path.name}",
            lock_dir=str(tmp_path),
        )
        manager.set_value(b"key", 1)
        assert b"key" in manager

    query = {"namespace": "ns", "filename": "key"}
    files = client.return_value.__getitem__.return_value.__getitem__.return_value
    files.find.assert_called_once_with(query)
    gridfs.return_value.put.assert_called_once_with(mock.ANY, **query)
    gridfs.return_value.get_last_version.assert_called_once_with(**query)


def test_bytes_keys_read_legacy_binary_filenames(tmp_path):
    with (
        mock.patch.object(mongodb_gridfs_beaker, "Connection"),
        mock.patch.object(mongodb_gridfs_beaker, "GridFS") as gridfs,
    ):
        manager = MongoDBGridFSNamespaceManager(
            "ns",
            url=f"mongodb://localhost/test.legacy_{tmp_path.name}",
            lock_dir=str(tmp_path),
        )
        gridfs.return_value.get_last_version.side_effect = NoFile("missing")
        gridfs.return_value.find_one.return_value = mock.sentinel.legacy_file

        assert b"key" in manager

    gridfs.return_value.find_one.assert_called_once_with(
        {"namespace": "ns", "filename": b"key"},
        sort=[("uploadDate", pymongo.DESCENDING)],
    )


def test_text_keys_have_no_legacy_binary_representation(tmp_path):
    with (
        mock.patch.object(mongodb_gridfs_beaker, "Connection"),
        mock.patch.object(mongodb_gridfs_beaker, "GridFS") as gridfs,
    ):
        manager = MongoDBGridFSNamespaceManager(
            "ns",
            url=f"mongodb://localhost/test.text_{tmp_path.name}",
            lock_dir=str(tmp_path),
        )
        gridfs.return_value.get_last_version.side_effect = NoFile("missing")

        assert manager.has_key("missing") is False

    gridfs.return_value.find_one.assert_not_called()


def test_set_value_retries_after_file_exists(tmp_path):
    with (
        mock.patch.object(mongodb_gridfs_beaker, "Connection"),
        mock.patch.object(mongodb_gridfs_beaker, "GridFS") as gridfs,
    ):
        manager = MongoDBGridFSNamespaceManager(
            "ns",
            url=f"mongodb://localhost/test.retry_{tmp_path.name}",
            lock_dir=str(tmp_path),
        )
        gridfs.return_value.put.side_effect = [FileExists("key"), None]

        manager.set_value(b"key", 1)

    assert gridfs.return_value.put.call_count == 2


def test_set_value_retries_repeated_write_conflicts(tmp_path):
    with (
        mock.patch.object(mongodb_gridfs_beaker, "Connection"),
        mock.patch.object(mongodb_gridfs_beaker, "GridFS") as gridfs,
    ):
        manager = MongoDBGridFSNamespaceManager(
            "ns",
            url=f"mongodb://localhost/test.retry_more_{tmp_path.name}",
            lock_dir=str(tmp_path),
        )
        gridfs.return_value.put.side_effect = [
            FileExists("key"),
            DuplicateKeyError("key"),
            None,
        ]

        manager.set_value(b"key", 1)

    assert gridfs.return_value.put.call_count == 3
