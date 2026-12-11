#
# * Beaker plugin for MongoDB GridFS support
#
# Lukasz Biedrycki <lukasz.biedrycki@gmail.com>
#
"""
=====================
mongodb-gridfs-beaker
=====================

MongoDBGridFS backend for Beaker's caching / session system.

Based upon `mongodb_beaker` code.
"""

import logging
from importlib.metadata import version
from typing import Any

__version__ = version("mongodb-gridfs-beaker")

log = logging.getLogger(__name__)

import pymongo
from beaker.container import Container, NamespaceManager
from beaker.exceptions import MissingCacheParameter
from beaker.synchronization import file_synchronizer
from beaker.util import SyncDict, verify_directory
from verlib2.distutils.version import LooseVersion

try:
    from pymongo import MongoClient as Connection
except ImportError:
    from pymongo.connection import Connection  # ty: ignore[import-not-found]

import pickle
from urllib.parse import quote_plus

from gridfs import GridFS
from gridfs.errors import FileExists, NoFile
from pymongo import ASCENDING
from pymongo.errors import DuplicateKeyError, OperationFailure
from pymongo.uri_parser import parse_uri

IS_PYMONGO3 = LooseVersion(pymongo.version) >= LooseVersion("3.0.0")

# Cache entries are replaced with a delete-then-insert cycle, so concurrent
# writers can briefly race. Retry a few times before giving up.
MAX_WRITE_ATTEMPTS = 5

_KEY_INDEX_FIELDS = [("namespace", ASCENDING), ("filename", ASCENDING)]
# Use a distinct name for the non-unique index. Older versions of this backend
# create a unique index with the auto-generated name "namespace_1_filename_1",
# and keeping that name occupied makes them fail with IndexKeySpecsConflict.
_KEY_INDEX_NAME = "namespace_1_filename_1_nonunique"
_LEGACY_KEY_INDEX_NAME = "namespace_1_filename_1"

_INDEX_CONFLICT_CODES = {85, 86}  # IndexOptionsConflict, IndexKeySpecsConflict


def _pop_slaveok(url):
    # pymongo 4 rejects a URL that has the legacy `slaveok` option.
    base, _sep, query = url.partition("?")
    slaveok = False
    kept = []
    for part in query.replace(";", "&").split("&"):
        name, _, value = part.partition("=")
        if name.lower() == "slaveok":
            slaveok = value.lower() in ("true", "1", "yes")
        elif part:
            kept.append(part)
    if kept:
        base += "?" + "&".join(kept)
    return base, slaveok


def _filename(key):
    # Beaker's Cache passes keys as ASCII bytes; GridFS takes text only.
    if isinstance(key, bytes):
        return key.decode("ascii", "backslashreplace")
    return key


def _legacy_filename(key):
    # Older versions stored Beaker's byte keys as-is, so they ended up in
    # GridFS as BSON binary data instead of text. Text keys were already
    # stored as text and have no separate legacy representation.
    if isinstance(key, bytes):
        return key
    return None


def _index_fields(index):
    return [field for field, _direction in index.get("key", [])]


def _is_key_index(index):
    fields = _index_fields(index)
    return len(fields) == 2 and set(fields) == {"namespace", "filename"}


def _operation_failure_code(exc):
    code = getattr(exc, "code", None)
    if code is not None:
        return code
    details = getattr(exc, "details", None) or {}
    return details.get("code")


class MongoDBGridFSNamespaceManager(NamespaceManager):
    clients = SyncDict()

    def __init__(self, namespace, url=None, data_dir=None, lock_dir=None, **params):
        NamespaceManager.__init__(self, namespace)

        if lock_dir:
            self.lock_dir = lock_dir
        elif data_dir:
            self.lock_dir = data_dir + "/container_mongodb_gridfs_lock"
        if self.lock_dir:
            verify_directory(self.lock_dir)

        if not url:
            raise MissingCacheParameter("MongoDB url is required")

        self.url_database: str
        self.url_nodelist: list
        self.url_collection: str
        self.url_username: str
        self.url_password: str
        self.url_options: dict
        self.url_slaveok: str

        url, self.url_slaveok = _pop_slaveok(url)
        for k, v in parse_uri(url).items():
            setattr(self, f"url_{k}", v)

        if not self.url_database or not self.url_nodelist:
            raise MissingCacheParameter("Invalid MongoDB url.")

        data_key = f"mongodb_gridfs:{self.url_database}:{self.url_collection}"
        self.gridfs = MongoDBGridFSNamespaceManager.clients.get(
            data_key, self._create_mongo_connection
        )

    def _create_mongo_connection(self):
        hosts = ",".join(["{}:{}".format(*h) for h in self.url_nodelist])
        log.info(f"[MongoDBGridFS] Hosts: {hosts}")

        if self.url_username:
            log.info(f"[MongoDBGridFS] Authenticating as {self.url_username}")
            host_uri = "mongodb://{}:{}@{}/{}".format(
                quote_plus(self.url_username),
                quote_plus(self.url_password or ""),
                hosts,
                self.url_database,
            )
        else:
            host_uri = f"mongodb://{hosts}"

        options = {k.lower(): v for k, v in self.url_options.items()}

        params: dict[str, Any] = {}
        if self.url_slaveok:
            if IS_PYMONGO3:
                params["readPreference"] = "secondaryPreferred"
            else:
                params["slaveok"] = True

        if "replicaset" in options:
            params["replicaset"] = options["replicaset"] or ""

        conn = Connection(host_uri, **params)
        db = conn[self.url_database]

        collection = db[f"{self.url_collection}.files"]

        # Older versions of this backend created a unique namespace/filename
        # index. GridFS supports multiple versions of a file, and Beaker
        # replaces values with a delete-then-insert cycle, so that constraint
        # makes concurrent writes fail with DuplicateKeyError/FileExists.
        # Migrate it to a non-unique index, which still supports fast lookups.
        try:
            indexes = collection.index_information()
        except OperationFailure:
            indexes = {}
        if isinstance(indexes, dict):
            for name, index in indexes.items():
                if not _is_key_index(index):
                    continue
                # Drop unique indexes and the old auto-named non-unique index.
                # Freeing the auto-generated name lets older versions of this
                # backend create their index without an IndexKeySpecsConflict.
                if index.get("unique") is True or name == _LEGACY_KEY_INDEX_NAME:
                    log.info(
                        "[MongoDBGridFS] Dropping obsolete index %r: %s",
                        name,
                        _index_fields(index),
                    )
                    try:
                        collection.drop_index(name)
                    except OperationFailure:
                        # Another process may have migrated it already.
                        pass

        for attempt in range(1, 3):
            try:
                collection.create_index(_KEY_INDEX_FIELDS, name=_KEY_INDEX_NAME)
                break
            except OperationFailure as exc:
                if (
                    attempt == 2
                    or _operation_failure_code(exc) not in _INDEX_CONFLICT_CODES
                ):
                    raise
                # An index with the same name but different options exists.
                # Drop it and recreate the index this backend expects.
                log.warning(
                    "[MongoDBGridFS] Replacing conflicting index %r",
                    _KEY_INDEX_NAME,
                )
                try:
                    collection.drop_index(_KEY_INDEX_NAME)
                except OperationFailure:
                    pass
        collection.create_index([("namespace", ASCENDING)])

        return (db, GridFS(db, self.url_collection))

    @property
    def collection(self):
        mongo = self.gridfs[0]
        return mongo[f"{self.url_collection}.files"]

    def get_creation_lock(self, key):
        return file_synchronizer(
            identifier=f"mongodb_gridfs_container/funclock/{self.namespace}",
            lock_dir=self.lock_dir,
        )

    def do_remove(self):
        log.debug(f"[MongoDBGridFS] Remove namespace: {self.namespace}")
        if IS_PYMONGO3:
            self.collection.delete_many({"namespace": self.namespace})
        else:
            self.collection.remove({"namespace": self.namespace})

    def _get_file_for_key(self, key):
        query = {"namespace": self.namespace, "filename": _filename(key)}
        log.debug("[MongoDBGridFS] Get Query: %s", query)
        try:
            result = self.gridfs[1].get_last_version(**query)
        except NoFile:
            # Fall back to the representation used by older versions of this
            # backend, where byte keys were stored as BSON binary data.
            legacy_filename = _legacy_filename(key)
            if legacy_filename is None:
                return None
            legacy_query = {
                "namespace": self.namespace,
                "filename": legacy_filename,
            }
            log.debug("[MongoDBGridFS] Legacy Get Query: %s", legacy_query)
            result = self.gridfs[1].find_one(
                legacy_query, sort=[("uploadDate", pymongo.DESCENDING)]
            )
        log.debug("[MongoDBGridFS] Get Result: %s", result)
        return result

    def __getitem__(self, key):
        query = {"namespace": self.namespace, "filename": _filename(key)}
        log.debug(f"[MongoDBGridFS {self.gridfs}] Get Key: {query}")

        result = self._get_file_for_key(key)
        if not result:
            return None

        value = result.read()
        if not value:
            return None

        try:
            value = pickle.loads(value)
        except Exception:
            log.exception("[MongoDBGridFS] Failed to unpickle value.")
            return None

        log.debug(f"[MongoDBGridFS] key: {key}; value: {value}")
        return value

    def __contains__(self, key):
        result = self._get_file_for_key(key)
        log.debug(f"[MongoDBGridFS] Has '{key}'? {result}")
        return result is not None

    def has_key(self, key):
        return key in self

    def set_value(self, key, value, expiretime=None):
        query = {"namespace": self.namespace, "filename": _filename(key)}
        log.debug(f"[MongoDBGridFS {self.gridfs}] Set Key: {query}")

        try:
            value = pickle.dumps(value)
        except Exception:
            log.exception("[MongoDBGridFS] Failed to pickle value.")
            return

        _mongo, gridfs = self.gridfs
        self.__delitem__(key)
        for attempt in range(1, MAX_WRITE_ATTEMPTS + 1):
            try:
                gridfs.put(value, **query)
                return
            except (DuplicateKeyError, FileExists):
                # Another writer may have inserted the same namespace/filename
                # between the deletion above and this write. Remove it and
                # retry. This can also happen once while an old unique index
                # is being migrated (see `_create_mongo_connection`).
                if attempt == MAX_WRITE_ATTEMPTS:
                    raise
                log.debug(
                    "[MongoDBGridFS] Write conflict for %r, retrying (%d/%d)",
                    key,
                    attempt + 1,
                    MAX_WRITE_ATTEMPTS,
                )
                self.__delitem__(key)

    def __setitem__(self, key, value):
        self.set_value(key, value)

    def __delitem__(self, key):
        query = {"namespace": self.namespace, "filename": _filename(key)}
        log.debug(f"[MongoDBGridFS {self.gridfs}] Del Key: {query}")

        for file_id in set(self.files_ids(key)):
            self.gridfs[1].delete(file_id)

    def keys(self):
        docs = self.collection.find({"namespace": self.namespace})
        return [_filename(f.get("filename", "")) for f in docs]

    def files_ids(self, key):
        query = {"namespace": self.namespace, "filename": _filename(key)}
        docs = self.collection.find(query)
        file_ids = [f.get("_id", "") for f in docs]

        # Also find files written by older versions, which used the raw byte
        # key as the filename.
        legacy_filename = _legacy_filename(key)
        if legacy_filename is not None:
            legacy_query = {
                "namespace": self.namespace,
                "filename": legacy_filename,
            }
            if legacy_query != query:
                file_ids.extend(self.collection.distinct("_id", legacy_query))
        return file_ids


class MongoDBGridFSContainer(Container):
    namespace_class = MongoDBGridFSNamespaceManager
