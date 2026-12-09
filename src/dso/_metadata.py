from functools import cache

PACKAGE_NAME = "dso-core"

__version__: str  # resolved lazily by `__getattr__`


@cache
def _get_version() -> str:
    # importlib.metadata is slow to import and to query, therefore only load it when the version is requested
    from importlib.metadata import version

    return version(PACKAGE_NAME)


def __getattr__(name: str):
    if name == "__version__":
        return _get_version()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
