import os
import sys
from pathlib import Path

__all__ = [
    "convert_to_extended_path",
    "WINDOWS_EXTENDED_PATH_PREFIX",
]


#: The Windows extended-length path prefix (``\\?\``). The same value as
#: ``application_sdk.constants.WINDOWS_EXTENDED_PATH_PREFIX``, defined here so
#: this module does not import ``constants`` (and python-dotenv) on the API
#: host, which ships it with the object store's write path.
WINDOWS_EXTENDED_PATH_PREFIX = "\\\\?\\"


def convert_to_extended_path(path: str | Path) -> str:
    r"""
    Robust conversion to Windows extended-length path ({WINDOWS_EXTENDED_PATH_PREFIX}).

    On Windows, this prefixes the path with {WINDOWS_EXTENDED_PATH_PREFIX} to bypass the 260-character limit.
    It ensures the path is absolute and uses backslashes. A network path
    (``\\server\share\...``) gets the ``\\?\UNC\server\share\...`` form, and a
    device path (``\\.\...``) is returned unchanged.
    On non-Windows platforms, it returns the path as a string.

    Args:
        path: The path to convert (str or Path object).

    Returns:
        Optional[str]: The converted path string, or None if input is empty.
    """
    if not path:
        from application_sdk.common.errors import PathEmptyError  # noqa: PLC0415

        raise PathEmptyError()

    path_str = str(path)

    if sys.platform != "win32":
        return path_str

    # Already extended-length, or a device path (\\.\pipe\...): both bypass
    # normalisation already, and prefixing either would break it.
    if path_str.startswith((WINDOWS_EXTENDED_PATH_PREFIX, "\\\\.\\")):
        return path_str

    # Use os.path.abspath for better Windows reliability than Path.absolute()
    # It also handles normalization of separators to backslashes
    abs_path = os.path.abspath(path_str)

    if abs_path.startswith("\\\\"):
        # A network path (\\server\share\...) takes the \\?\UNC\ form;
        # \\?\ followed by \\server is not a valid path.
        return f"{WINDOWS_EXTENDED_PATH_PREFIX}UNC\\{abs_path[2:]}"
    return f"{WINDOWS_EXTENDED_PATH_PREFIX}{abs_path}"
