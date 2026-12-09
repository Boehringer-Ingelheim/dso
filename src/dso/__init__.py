from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ._metadata import __version__ as __version__
    from .api import CONFIG, WatermarkedFile, here, read_params, set_stage, stage_here

__all__ = ["read_params", "here", "stage_here", "set_stage", "CONFIG", "WatermarkedFile"]


def __getattr__(name: str):
    # Import lazily to keep the startup time of the `dso` CLI low
    if name == "__version__":
        from . import _metadata

        return _metadata.__version__
    if name in __all__:
        from . import api

        return getattr(api, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__():
    return sorted([*globals(), "__version__", *__all__])
