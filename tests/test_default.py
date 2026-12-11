import pickle
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from beaker.cache import Cache, clsmap
from beaker.exceptions import InvalidCacheBackendError
from beaker.middleware import CacheMiddleware, SessionMiddleware
from webtest import TestApp

from mongodb_gridfs_beaker import (
    _KEY_INDEX_NAME,
    _LEGACY_KEY_INDEX_NAME,
    MongoDBGridFSNamespaceManager,
)

# Compatibility between pymongo<>3.0.0.
try:
    from pymongo import MongoClient as Connection
except ImportError:
    from pymongo.connection import Connection  # ty: ignore[import-not-found]

try:
    clsmap["mongodb_gridfs"]._init_dependencies()
except InvalidCacheBackendError:
    raise pytest.skip(
        "an appropriate mongodb backend is not installed", allow_module_level=True
    )

uri = "mongodb://localhost/test.beaker"

_mongo = Connection("localhost").test


def setup():
    _mongo.beaker.chunks.drop()
    _mongo.beaker.files.drop()


def teardown():
    import shutil

    shutil.rmtree("./cache", True)
    _mongo.beaker.chunks.drop()
    _mongo.beaker.files.drop()


def simple_session_app(environ, start_response):
    session = environ["beaker.session"]
    sess_id = environ.get("SESSION_ID")
    if environ["PATH_INFO"].startswith("/invalid"):
        # Attempt to access the session
        session["value"] = 2
    else:
        if sess_id:
            session = session.get_by_id(sess_id)
        if not session:
            start_response("200 OK", [("Content-type", "text/plain")])
            return [f"No session id of {sess_id} found."]
        if not session.has_key("value"):
            session["value"] = 0
        session["value"] += 1
        if not environ["PATH_INFO"].startswith("/nosave"):
            session.save()
    start_response("200 OK", [("Content-type", "text/plain")])
    return [
        _b(
            "The current value is: {}, session id is {}".format(
                session["value"], session.id
            )
        )
    ]


def simple_app(environ, start_response):
    extra_args = {}
    clear = False
    if environ.get("beaker.clear"):
        clear = True
    extra_args["type"] = "mongodb_gridfs"
    extra_args["url"] = uri
    extra_args["expire"] = 86400
    extra_args["data_dir"] = "./cache"
    cache = environ["beaker.cache"].get_cache("testcache", **extra_args)
    if clear:
        cache.clear()
    try:
        value = cache.get_value("value")
    except:  # noqa: E722
        value = 0
    cache.set_value("value", value + 1)
    start_response("200 OK", [("Content-type", "text/plain")])
    return [_b("The current value is: {}".format(cache.get_value("value")))]


def using_none_app(environ, start_response):
    extra_args = {}
    clear = False
    if environ.get("beaker.clear"):
        clear = True
    extra_args["type"] = "mongodb_gridfs"
    extra_args["url"] = uri
    extra_args["expire"] = 86400
    extra_args["data_dir"] = "./cache"
    cache = environ["beaker.cache"].get_cache("testcache", **extra_args)
    if clear:
        cache.clear()
    try:
        value = cache.get_value("value")
    except:  # noqa: E722
        value = 10
    cache.set_value("value", None)
    start_response("200 OK", [("Content-type", "text/plain")])
    return [_b(f"The current value is: {value}")]


def cache_manager_app(environ, start_response):
    cm = environ["beaker.cache"]
    cm.get_cache("test")["test_key"] = "test value"

    start_response("200 OK", [("Content-type", "text/plain")])
    yield _b("test_key is: {}\n".format(cm.get_cache("test")["test_key"]))
    cm.get_cache("test").clear()

    try:
        cm.get_cache("test")["test_key"]
    except KeyError:
        yield _b("test_key cleared")
    else:
        yield _b(
            "test_key wasn't cleared, is: {}\n".format(cm.get_cache("test")["test_key"])
        )


def _b(value):
    # Utility function as WebTest and its machinery want
    # to yield byte-responses when running on Python3.
    return bytes(value, "ascii")


def test_session():
    app = TestApp(
        SessionMiddleware(
            simple_session_app, data_dir="./cache", type="mongodb_gridfs", url=uri
        )
    )
    res = app.get("/")
    assert "current value is: 1" in res
    res = app.get("/")
    assert "current value is: 2" in res
    res = app.get("/")
    assert "current value is: 3" in res


def test_session_invalid():
    app = TestApp(
        SessionMiddleware(
            simple_session_app, data_dir="./cache", type="mongodb_gridfs", url=uri
        )
    )
    res = app.get(
        "/invalid",
        headers={
            "Cookie": "beaker.session.id=df7324911e246b70b5781c3c58328442; Path=/"
        },
    )
    assert "current value is: 2" in res


def test_has_key():
    cache = Cache("test", data_dir="./cache", url=uri, type="mongodb_gridfs")
    o = object()
    cache.set_value("test", o)
    assert cache.has_key("test")
    assert "test" in cache
    assert not cache.has_key("unknown")
    assert "unknown" not in cache
    cache.remove_value("test")
    assert not cache.has_key("test")


def test_clearing_cache():
    cache = Cache("test", data_dir="./cache", url=uri, type="mongodb_gridfs")
    cache.set_value("test", 20)
    cache.set_value("fred", 10)
    assert cache.has_key("test")
    assert "test" in cache
    assert cache.has_key("fred")

    cache.clear()
    assert not cache.has_key("test")


def test_expiretime():
    cache = Cache("test", data_dir="./cache", url=uri, type="mongodb_gridfs")
    cache.set_value("test", 20, expiretime=-10)
    cache.set_value("foo", 20)
    assert not cache.has_key("test")
    assert "test" not in cache
    assert cache.has_key("foo")
    assert "foo" in cache


def test_has_key_multicache():
    cache = Cache("test", data_dir="./cache", url=uri, type="mongodb_gridfs")
    o = object()
    cache.set_value("test", o)
    assert cache.has_key("test")
    assert "test" in cache
    cache = Cache("test", data_dir="./cache", url=uri, type="mongodb_gridfs")
    assert cache.has_key("test")


def test_unicode_keys():
    cache = Cache("test", data_dir="./cache", url=uri, type="mongodb_gridfs")
    o = object()
    cache.set_value("hiŏ", o)
    assert "hiŏ" in cache
    assert "hŏa" not in cache
    cache.remove_value("hiŏ")
    assert "hiŏ" not in cache


def test_unicode_values():
    cache = Cache("test", data_dir="./cache", url=uri, type="mongodb_gridfs")
    cache.set_value("test", "hiŏ")
    assert "test" in cache


def test_spaces_in_unicode_keys():
    cache = Cache("test", data_dir="./cache", url=uri, type="mongodb_gridfs")
    o = object()
    cache.set_value("hi ŏ", o)
    assert "hi ŏ" in cache
    assert "hŏa" not in cache
    cache.remove_value("hi ŏ")
    assert "hi ŏ" not in cache


def test_spaces_in_keys():
    cache = Cache("test", data_dir="./cache", url=uri, type="mongodb_gridfs")
    cache.set_value("has space", 24)
    assert cache.has_key("has space")
    assert 24 == cache.get_value("has space")
    cache.set_value("hasspace", 42)
    assert cache.has_key("hasspace")
    assert 42 == cache.get_value("hasspace")


def test_increment():
    app = TestApp(CacheMiddleware(simple_app))
    res = app.get("/", extra_environ={"beaker.clear": True})
    assert "current value is: 1" in res
    res = app.get("/")
    assert "current value is: 2" in res
    res = app.get("/")
    assert "current value is: 3" in res

    app = TestApp(CacheMiddleware(simple_app))
    res = app.get("/", extra_environ={"beaker.clear": True})
    assert "current value is: 1" in res
    res = app.get("/")
    assert "current value is: 2" in res
    res = app.get("/")
    assert "current value is: 3" in res


def test_cache_manager():
    app = TestApp(CacheMiddleware(cache_manager_app))
    res = app.get("/")
    assert "test_key is: test value" in res
    assert "test_key cleared" in res


def test_store_none():
    app = TestApp(CacheMiddleware(using_none_app))
    res = app.get("/", extra_environ={"beaker.clear": True})
    assert "current value is: 10" in res
    res = app.get("/")
    assert "current value is: None" in res


class TestMongoInit(unittest.TestCase):
    def test_uses_mongo_client(self):
        from mongodb_gridfs_beaker import MongoDBGridFSNamespaceManager

        cache = Cache("test", data_dir="./cache", url=uri, type="mongodb_gridfs")
        assert isinstance(cache.namespace, MongoDBGridFSNamespaceManager)

    def test_client(self):
        cache = Cache("test", data_dir="./cache", url=uri, type="mongodb_gridfs")
        o = object()
        cache.set_value("test", o)
        assert cache.has_key("test")
        assert "test" in cache
        assert not cache.has_key("unknown")
        assert "unknown" not in cache
        cache.remove_value("test")
        assert not cache.has_key("test")


def test_legacy_byte_keys_are_replaced_safely(tmp_path):
    collection = f"legacy_{uuid.uuid4().hex}"
    manager = MongoDBGridFSNamespaceManager(
        "legacy",
        url=f"mongodb://localhost/test.{collection}",
        lock_dir=str(tmp_path),
    )
    try:
        gridfs = manager.gridfs[1]
        query = {"namespace": "legacy", "filename": b"key"}
        file_id = gridfs.put(pickle.dumps("old"), **query)

        # Values written by older versions are still readable and deletable.
        assert manager[b"key"] == "old"
        assert manager.files_ids(b"key") == [file_id]

        # Replacing them using byte keys must not raise FileExists.
        manager.__delitem__(b"key")
        gridfs.put(pickle.dumps("new"), **query)
        assert manager[b"key"] == "new"
    finally:
        _mongo[f"{collection}.files"].drop()
        _mongo[f"{collection}.chunks"].drop()


def test_unique_key_index_is_migrated_to_non_unique(tmp_path):
    collection = f"index_{uuid.uuid4().hex}"
    files = _mongo[f"{collection}.files"]
    files.create_index([("namespace", 1), ("filename", 1)], unique=True)

    try:
        MongoDBGridFSNamespaceManager(
            "legacy",
            url=f"mongodb://localhost/test.{collection}",
            lock_dir=str(tmp_path),
        )

        composite = [
            index
            for index in files.index_information().values()
            if {field for field, _direction in index["key"]}
            == {"namespace", "filename"}
        ]
        assert composite
        assert all(index.get("unique") is not True for index in composite)
    finally:
        _mongo[f"{collection}.files"].drop()
        _mongo[f"{collection}.chunks"].drop()


def test_legacy_auto_named_non_unique_index_is_replaced(tmp_path):
    collection = f"index_legacy_name_{uuid.uuid4().hex}"
    files = _mongo[f"{collection}.files"]
    files.create_index([("namespace", 1), ("filename", 1)])

    try:
        MongoDBGridFSNamespaceManager(
            "legacy",
            url=f"mongodb://localhost/test.{collection}",
            lock_dir=str(tmp_path),
        )

        indexes = files.index_information()
        assert _LEGACY_KEY_INDEX_NAME not in indexes
        assert indexes[_KEY_INDEX_NAME].get("unique") is not True
    finally:
        _mongo[f"{collection}.files"].drop()
        _mongo[f"{collection}.chunks"].drop()


def test_conflicting_index_name_is_replaced(tmp_path):
    collection = f"index_conflict_{uuid.uuid4().hex}"
    files = _mongo[f"{collection}.files"]
    files.create_index([("filename", 1)], name=_KEY_INDEX_NAME)

    try:
        MongoDBGridFSNamespaceManager(
            "legacy",
            url=f"mongodb://localhost/test.{collection}",
            lock_dir=str(tmp_path),
        )

        index = files.index_information()[_KEY_INDEX_NAME]
        assert index["key"] == [("namespace", 1), ("filename", 1)]
        assert index.get("unique") is not True
    finally:
        _mongo[f"{collection}.files"].drop()
        _mongo[f"{collection}.chunks"].drop()


def test_old_clients_can_create_their_index_name(tmp_path):
    collection = f"index_compat_{uuid.uuid4().hex}"
    files = _mongo[f"{collection}.files"]
    manager = MongoDBGridFSNamespaceManager(
        "legacy",
        url=f"mongodb://localhost/test.{collection}",
        lock_dir=str(tmp_path),
    )

    try:
        # Simulate an old client creating its unique index with the legacy
        # auto-generated name. It must not collide with the new index.
        files.create_index([("namespace", 1), ("filename", 1)], unique=True)
        assert _LEGACY_KEY_INDEX_NAME in files.index_information()

        # The next connection migrates it again.
        manager._create_mongo_connection()
        indexes = files.index_information()
        assert _LEGACY_KEY_INDEX_NAME not in indexes
        assert indexes[_KEY_INDEX_NAME].get("unique") is not True
    finally:
        _mongo[f"{collection}.files"].drop()
        _mongo[f"{collection}.chunks"].drop()


def test_concurrent_writes_do_not_raise_duplicate_key(tmp_path):
    collection = f"concurrent_{uuid.uuid4().hex}"
    files = _mongo[f"{collection}.files"]
    files.create_index([("namespace", 1), ("filename", 1)], unique=True)

    manager = MongoDBGridFSNamespaceManager(
        "legacy",
        url=f"mongodb://localhost/test.{collection}",
        lock_dir=str(tmp_path),
    )
    key = b"US1492023A 1"

    try:
        with ThreadPoolExecutor(max_workers=8) as executor:
            list(executor.map(lambda value: manager.set_value(key, value), range(50)))

        assert manager[key] in range(50)
    finally:
        _mongo[f"{collection}.files"].drop()
        _mongo[f"{collection}.chunks"].drop()


def test_concurrent_legacy_binary_writes_do_not_raise_duplicate_key(tmp_path):
    collection = f"concurrent_legacy_{uuid.uuid4().hex}"
    files = _mongo[f"{collection}.files"]
    files.create_index([("namespace", 1), ("filename", 1)], unique=True)

    manager = MongoDBGridFSNamespaceManager(
        "legacy",
        url=f"mongodb://localhost/test.{collection}",
        lock_dir=str(tmp_path),
    )
    gridfs = manager.gridfs[1]
    key = b"US1492023A 1"

    def write(value):
        gridfs.put(pickle.dumps(value), namespace="legacy", filename=key)

    try:
        with ThreadPoolExecutor(max_workers=8) as executor:
            list(executor.map(write, range(50)))

        assert manager[key] in range(50)
    finally:
        _mongo[f"{collection}.files"].drop()
        _mongo[f"{collection}.chunks"].drop()
