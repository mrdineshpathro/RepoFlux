"""FluxPack — Isolated repository folder management, ZIP packaging, verification, and splitting."""

from repoflux.packaging.archive_splitter import (
    ArchivePart,
    SplitArchiveResult,
    split_directory_into_zips,
)
from repoflux.packaging.archive_validator import (
    ArchiveValidationResult,
    is_excluded_archive_path,
    safe_extract_zip,
    verify_zip_archive,
)
from repoflux.packaging.folder_manager import FolderManager, RepositoryFolder
from repoflux.packaging.zip_builder import PackageBuildResult, ZipBuilder

__all__ = [
    "ArchivePart",
    "ArchiveValidationResult",
    "FolderManager",
    "PackageBuildResult",
    "RepositoryFolder",
    "SplitArchiveResult",
    "ZipBuilder",
    "is_excluded_archive_path",
    "safe_extract_zip",
    "split_directory_into_zips",
    "verify_zip_archive",
]
