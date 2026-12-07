# Changelog

## Unreleased

### Added

- Python 3 syntax and interface compatibility.
- Support for PyMongo 3.x while retaining compatibility with older PyMongo releases.
- Support for PyMongo 4.x, including URI-based authentication and handling of the legacy `slaveok` URL option.
- GitHub Actions CI running the test suite on Python 3.10 through 3.15 against MongoDB, with Codecov coverage reporting.
- Type checking with `ty`, Ruff linting and formatting, shared pytest configuration, and a `py.typed` marker.
- Regression tests for connection handling and cache-key normalization.

### Changed

- Renamed the package to `mongodb-gridfs-beaker`.
- Migrated packaging from `setup.py` to `pyproject.toml`
- Versions are now derived from Git tags using `versioningit`.
- Standardized development tasks with `poethepoet`.
- Converted the README from reStructuredText to Markdown.
- Raised the minimum supported Python version to 3.10 and removed Python 2 support.

### Fixed

- Replaced PyMongo APIs removed in 4.x with `create_index` and `delete_many`, and corrected replica set and `slaveOk` handling.
- Fixed authentication and URL option parsing with PyMongo 4.x.
- Normalized Beaker's ASCII byte cache keys before passing them to GridFS with PyMongo 4.20.2.
- Fixed the software test suite and CI for current dependency versions.

## 0.5.4 - 2012-10-22

### Fixed

- Corrected replica set option handling from MongoDB URLs, including empty replica set names.

## 0.5.3 - 2012-10-18

### Added

- Support for `slaveOk` and `replicaSet` options in MongoDB connection URLs.

## 0.5.2 - 2012-09-04

### Fixed

- Fixed reading pickled Unicode values from GridFS; added test coverage for Unicode cache values.

## 0.5.1 - 2012-09-04

### Fixed

- Fixed exception logging when a cached value could not be unpickled.

## 0.5 - 2012-09-04

### Fixed

- Create GridFS indexes only after authentication, allowing use with authenticated MongoDB databases.

## 0.4 - 2012-09-03

### Added

- Support for explicit `data_dir` and `lock_dir` creation locks.
- Test coverage for cache expiration.

### Changed

- Refactored MongoDB connection and namespace manager internals.
- Removed the README caveat stating that cache expiration was unsupported.

## 0.3 - 2012-09-03

### Fixed

- Include `README.rst` in the package and source distribution.

## 0.2 - 2012-09-03

### Added

- Initial test suite covering cache and session behavior.
- MongoDB indexes on `(namespace, filename)` and `namespace`.

### Fixed

- Fixed cache-key deletion so setting or removing one key no longer wiped other sessions in the namespace.

## 0.1 - 2012-09-03

### Added

- Initial Beaker backend for MongoDB GridFS, supporting cache and session storage.
- MongoDB URL parsing, authentication, namespaced storage, pickled values, and cached connections.
