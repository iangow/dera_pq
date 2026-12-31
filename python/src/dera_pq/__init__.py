"""Download SEC DERA archives and convert financial statements to Parquet."""

from ._cache import dera_cache_dir
from ._http import dera_user_agent
from ._settings import dera_data_dir
from .config import configure, doctor, reset_config
from .convert import convert_dera_file, dera_file_metadata
from .download import (
    available_dera,
    available_dera_files,
    available_dera_notes,
    cached_dera,
    download_dera_file,
    update_dera,
    update_dera_file,
    update_dera_notes,
)
from .load import load_dera
from .periods import check_dera, local_dera_periods
from .sec import scan_dera_sec
from .zip import read_dera_zip, scan_dera_zip

__all__ = [
    "available_dera",
    "available_dera_files",
    "available_dera_notes",
    "cached_dera",
    "check_dera",
    "configure",
    "convert_dera_file",
    "dera_cache_dir",
    "dera_data_dir",
    "dera_file_metadata",
    "dera_user_agent",
    "doctor",
    "download_dera_file",
    "load_dera",
    "local_dera_periods",
    "read_dera_zip",
    "reset_config",
    "scan_dera_sec",
    "scan_dera_zip",
    "update_dera",
    "update_dera_file",
    "update_dera_notes",
]
