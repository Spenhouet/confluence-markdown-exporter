"""Lock file handling for tracking exported Confluence pages."""

from __future__ import annotations

import json
import logging
import tempfile
import threading
from datetime import datetime
from datetime import timezone
from pathlib import Path
from typing import TYPE_CHECKING
from typing import ClassVar

from pydantic import BaseModel
from pydantic import Field
from pydantic import ValidationError

from confluence_markdown_exporter.utils.database_cache import DatabaseDataCache
from confluence_markdown_exporter.utils.database_cache import PageMetadataCache
from confluence_markdown_exporter.utils.page_registry import PageTitleRegistry
from confluence_markdown_exporter.utils.rich_console import get_stats

if TYPE_CHECKING:
    from confluence_markdown_exporter.confluence import Descendant
    from confluence_markdown_exporter.confluence import Page

logger = logging.getLogger(__name__)

LOCKFILE_VERSION = 2


def _try_unlink(path: Path) -> bool:
    """Delete *path*, returning True if it existed. Never raises."""
    try:
        path.unlink()
    except FileNotFoundError:
        return False
    except OSError:
        logger.warning("Failed to delete stale file: %s", path)
        return False
    return True


def _exported_files(export_path: str, content_type: str) -> list[Path]:
    """List every file a page can be exported to, given its export path and content type.

    Only a database is also written as '.csv' and '.json'. Next to any other page, such a
    file is an attachment or the user's own.
    """
    page_file = Path(export_path)
    suffixes = [".comments.md"]
    if content_type == "database":
        suffixes += [".csv", ".json"]
    return [page_file, *(page_file.with_name(page_file.stem + suffix) for suffix in suffixes)]


class AttachmentEntry(BaseModel):
    """Entry for a single attachment tracked in the lock file."""

    version: int
    path: str


class PageEntry(BaseModel):
    """Entry for a single page in the lock file."""

    title: str
    version: int
    export_path: str
    type: str = ""  # Content type, such as "page" or "database". Empty in older lock files.
    attachments: dict[str, AttachmentEntry] = Field(default_factory=dict)


class SpaceEntry(BaseModel):
    """Lock file entry for a Confluence space."""

    pages: dict[str, PageEntry] = Field(default_factory=dict)


class OrgEntry(BaseModel):
    """Lock file entry for a Confluence organisation (base URL)."""

    spaces: dict[str, SpaceEntry] = Field(default_factory=dict)


def _drop_moved_entries(target: OrgEntry, current: OrgEntry) -> None:
    """Drop entries in *target* that list a page under a space it has moved out of.

    *current* holds the space each page belongs to now.
    """
    owner = {
        page_id: space_key
        for space_key, space_entry in current.spaces.items()
        for page_id in space_entry.pages
    }
    for space_key, space_entry in target.spaces.items():
        moved = [p for p in space_entry.pages if owner.get(p, space_key) != space_key]
        for page_id in moved:
            del space_entry.pages[page_id]


class ConfluenceLock(BaseModel):
    """Lock file tracking exported Confluence data."""

    lockfile_version: int = Field(default=LOCKFILE_VERSION)
    last_export: str = Field(default="")
    orgs: dict[str, OrgEntry] = Field(default_factory=dict)

    @classmethod
    def load(cls, lockfile_path: Path) -> ConfluenceLock:
        """Load lock file from disk, or return empty if not exists or outdated."""
        if lockfile_path.exists():
            try:
                content = lockfile_path.read_text(encoding="utf-8")
                data = json.loads(content)
                if not isinstance(data, dict):
                    logger.warning(
                        "Lock file does not contain a JSON object: %s. Starting fresh.",
                        lockfile_path,
                    )
                    return cls()
                version = data.get("lockfile_version", 1)
                # Only compare an integer version: a hand-edited "2" or null
                # must not crash here. model_validate either coerces such a
                # version or raises ValidationError, which starts fresh.
                if isinstance(version, int) and version < LOCKFILE_VERSION:
                    logger.info(
                        "Lock file format is outdated (v%s → v%s). Starting fresh.",
                        version,
                        LOCKFILE_VERSION,
                    )
                    return cls()
                return cls.model_validate(data)
            except (ValidationError, json.JSONDecodeError, UnicodeDecodeError):
                logger.warning("Failed to parse lock file: %s. Starting fresh.", lockfile_path)
        return cls()

    def all_pages(self) -> dict[str, PageEntry]:
        """Return all page entries as a flat dict keyed by page ID."""
        result: dict[str, PageEntry] = {}
        for org in self.orgs.values():
            for space in org.spaces.values():
                result.update(space.pages)
        return result

    def get_page(self, page_id: str) -> PageEntry | None:
        """Return the PageEntry for *page_id*, searching all orgs and spaces."""
        for org in self.orgs.values():
            for space in org.spaces.values():
                if page_id in space.pages:
                    return space.pages[page_id]
        return None

    def remove_page(self, page_id: str) -> None:
        """Remove *page_id* from whichever org/space entry holds it."""
        for org in self.orgs.values():
            for space in org.spaces.values():
                space.pages.pop(page_id, None)

    def add_page(
        self,
        page: Page,
        attachment_entries: dict[str, AttachmentEntry] | None = None,
    ) -> None:
        """Add or update a page entry, placed under its org and space."""
        if page.version is None:
            logger.warning("Page %s has no version info. Skipping lock entry.", page.id)
            return

        org_url = page.base_url
        space_key = page.space.key

        if org_url not in self.orgs:
            self.orgs[org_url] = OrgEntry()
        if space_key not in self.orgs[org_url].spaces:
            self.orgs[org_url].spaces[space_key] = SpaceEntry()
        # A page that moved to another space must not stay listed under the old one.
        for other_key, other_space in self.orgs[org_url].spaces.items():
            if other_key != space_key:
                other_space.pages.pop(str(page.id), None)

        self.orgs[org_url].spaces[space_key].pages[str(page.id)] = PageEntry(
            title=page.title,
            version=page.version.number,
            export_path=str(page.export_path),
            type=page.type,
            attachments=attachment_entries or {},
        )

    def save(  # noqa: C901
        self, lockfile_path: Path, *, delete_ids: set[str] | None = None
    ) -> None:
        """Save lock file to disk.

        To handle concurrent writes, this method reads the existing lock file
        and merges it with the current state before saving.
        """
        lockfile_path.parent.mkdir(parents=True, exist_ok=True)

        # Read existing lock file and merge to handle concurrent writes
        existing = ConfluenceLock.load(lockfile_path)
        for org_url, org_entry in self.orgs.items():
            if org_url not in existing.orgs:
                existing.orgs[org_url] = OrgEntry()
            for space_key, space_entry in org_entry.spaces.items():
                if space_key not in existing.orgs[org_url].spaces:
                    existing.orgs[org_url].spaces[space_key] = SpaceEntry()
                existing.orgs[org_url].spaces[space_key].pages.update(space_entry.pages)
            _drop_moved_entries(existing.orgs[org_url], org_entry)

        if delete_ids:
            for page_id in delete_ids:
                existing.remove_page(page_id)

        # Sort for deterministic output
        for org in existing.orgs.values():
            for space in org.spaces.values():
                space.pages = dict(sorted(space.pages.items()))
            org.spaces = dict(sorted(org.spaces.items()))
        existing.orgs = dict(sorted(existing.orgs.items()))

        existing.last_export = datetime.now(timezone.utc).isoformat()

        json_str = json.dumps(existing.model_dump(), indent=2, ensure_ascii=False)
        tmp_path = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                dir=lockfile_path.parent,
                suffix=".tmp",
                delete=False,
                encoding="utf-8",
            ) as fd:
                tmp_path = Path(fd.name)
                fd.write(json_str)
            try:
                tmp_path.replace(lockfile_path)
            except PermissionError:
                # Windows: MoveFileExW(MOVEFILE_REPLACE_EXISTING) can fail when
                # security software holds the destination. Fall back to non-atomic
                # unlink + rename.
                lockfile_path.unlink(missing_ok=True)
                tmp_path.rename(lockfile_path)
        except BaseException:
            if tmp_path is not None:
                tmp_path.unlink(missing_ok=True)
            raise

        # Update self to reflect merged state
        self.orgs = existing.orgs
        self.last_export = existing.last_export


class LockfileManager:
    """Manager for lock file operations during export."""

    _lockfile_path: ClassVar[Path | None] = None
    _lock: ClassVar[ConfluenceLock | None] = None
    _output_path: ClassVar[Path | None] = None
    _all_entries_snapshot: ClassVar[dict[str, PageEntry]] = {}
    _seen_page_ids: ClassVar[set[str]] = set()
    _skip_unchanged: ClassVar[bool] = True
    _thread_lock: ClassVar[threading.Lock] = threading.Lock()

    @classmethod
    def init(cls) -> None:
        """Initialize the lockfile manager.

        The lockfile is loaded and maintained even when skip_unchanged is disabled:
        a full export must still re-download attachments whose version changed and
        must leave an up-to-date lockfile behind. Only the page-level skip is
        turned off in that mode (see should_export).
        """
        from confluence_markdown_exporter.utils.app_data_store import get_settings

        settings = get_settings()
        cls._skip_unchanged = settings.export.skip_unchanged

        cls._output_path = settings.export.output_path
        cls._lockfile_path = cls._output_path / settings.export.lockfile_name
        cls._lock = ConfluenceLock.load(cls._lockfile_path)
        cls._all_entries_snapshot = dict(cls._lock.all_pages())
        cls._seen_page_ids = set()
        PageTitleRegistry.reset()
        DatabaseDataCache.reset()
        PageMetadataCache.reset()
        for pid, entry in cls._all_entries_snapshot.items():
            try:
                PageTitleRegistry.register(int(pid), entry.title)
            except (TypeError, ValueError):
                continue
        logger.debug(
            "Lockfile initialized: %s (%d tracked page(s))",
            cls._lockfile_path,
            len(cls._all_entries_snapshot),
        )

    @classmethod
    def get_page_attachment_entries(cls, page_id: str) -> dict[str, AttachmentEntry]:
        """Return attachment entries for *page_id* from the lock file, or empty dict."""
        if cls._lock is None:
            return {}
        entry = cls._lock.get_page(page_id)
        return entry.attachments if entry else {}

    @classmethod
    def record_page(
        cls,
        page: Page,
        attachment_entries: dict[str, AttachmentEntry] | None = None,
    ) -> None:
        """Record a page export to the lock file."""
        if cls._lock is None or cls._lockfile_path is None:
            return

        with cls._thread_lock:
            cls._lock.add_page(page, attachment_entries)
            cls._lock.save(cls._lockfile_path)
            cls._seen_page_ids.add(str(page.id))
        PageTitleRegistry.register(int(page.id), page.title)

    @classmethod
    def mark_seen(cls, page_ids: list[int]) -> None:
        """Mark page IDs as seen in the current export run.

        This avoids unnecessary API existence checks during cleanup for pages
        that were encountered but skipped (e.g. unchanged pages).
        """
        cls._seen_page_ids.update(str(pid) for pid in page_ids)

    @classmethod
    def should_export(cls, page: Page | Descendant) -> bool:
        """Check if a page should be exported based on lockfile state.

        Returns True if the page should be exported (not in lockfile or changed).
        """
        if cls._lock is None or not cls._skip_unchanged:
            return True

        page_id = str(page.id)
        entry = cls._lock.get_page(page_id)
        if entry is None:
            logger.debug("Page id=%s not in lockfile — will export", page_id)
            return True

        if page.version is None:
            logger.debug("Page id=%s has no version info — will export", page_id)
            return True

        # Re-export if the output file is missing from disk
        if cls._output_path is not None:
            primary_path = cls._output_path / entry.export_path
            if not primary_path.exists():
                csv_path = primary_path.with_suffix(".csv")
                json_path = primary_path.with_suffix(".json")
                if not (csv_path.exists() or json_path.exists()):
                    logger.debug("Page id=%s output file missing — will re-export", page_id)
                    return True

        # Export if version or export_path has changed
        if entry.version != page.version.number or entry.export_path != str(page.export_path):
            logger.debug(
                "Page id=%s changed (v%s -> v%s) — will export",
                page_id,
                entry.version,
                page.version.number,
            )
            return True

        logger.debug("Page id=%s unchanged (v%s) — skipping", page_id, entry.version)
        return False

    @classmethod
    def unseen_ids_by_space(cls, base_url: str) -> dict[str, set[str]]:
        """Return unseen page IDs of the org *base_url*, keyed by the space they are under."""
        if cls._lock is None or base_url not in cls._lock.orgs:
            return {}
        result: dict[str, set[str]] = {}
        for space_key, space in cls._lock.orgs[base_url].spaces.items():
            if unseen := set(space.pages) - cls._seen_page_ids:
                result[space_key] = unseen
        return result

    @classmethod
    def _unlink_page_files(cls, export_path: str, content_type: str) -> bool:
        """Delete every file the page at *export_path* was exported to.

        Returns True if any of them existed and was removed.
        """
        if cls._output_path is None:
            return False
        removed = False
        for file in _exported_files(export_path, content_type):
            removed |= _try_unlink(cls._output_path / file)
        return removed

    @classmethod
    def _resolves_to_same_file(cls, old_path: Path, new_path: Path) -> bool:
        """Check whether two export paths are the same file on disk.

        Paths are compared as strings elsewhere, but a case-only rename on a
        case-insensitive filesystem re-exports the page through the very file
        the old path points at. Deleting it would discard the new content.
        """
        if cls._output_path is None:
            return False
        try:
            return (cls._output_path / old_path).samefile(cls._output_path / new_path)
        except OSError:
            return False

    @classmethod
    def _remove_moved_page_files(
        cls,
        current_entries: dict[str, PageEntry],
        path_owners: dict[str, set[str]],
    ) -> None:
        """Delete the previous file of every seen page whose export path changed."""
        for page_id in cls._seen_page_ids:
            old_entry = cls._all_entries_snapshot.get(page_id)
            new_entry = current_entries.get(page_id)
            if old_entry is None or new_entry is None:
                continue
            if old_entry.export_path == new_entry.export_path:
                continue
            old_files = _exported_files(old_entry.export_path, new_entry.type)
            new_files = _exported_files(new_entry.export_path, new_entry.type)
            if any(map(cls._resolves_to_same_file, old_files, new_files)):
                logger.debug(
                    "Old and new path of page %s are the same file — keeping %s",
                    page_id,
                    old_entry.export_path,
                )
                continue
            if path_owners.get(old_entry.export_path, set()) - {page_id}:
                logger.debug(
                    "Old path of moved page %s is now used by another page — keeping %s",
                    page_id,
                    old_entry.export_path,
                )
                continue
            if cls._unlink_page_files(old_entry.export_path, new_entry.type):
                logger.info("Deleted old path for moved page: %s", old_entry.export_path)

    @classmethod
    def remove_pages(cls, deleted_ids: set[str]) -> None:
        """Remove files and lockfile entries for moved or deleted pages.

        Args:
            deleted_ids: Page IDs confirmed as deleted from Confluence.
        """
        if cls._lock is None or cls._lockfile_path is None or cls._output_path is None:
            return

        current_entries = cls._lock.all_pages()
        path_owners: dict[str, set[str]] = {}
        for page_id, entry in current_entries.items():
            path_owners.setdefault(entry.export_path, set()).add(page_id)

        cls._remove_moved_page_files(current_entries, path_owners)

        # Remove files and lockfile entries for pages deleted from Confluence
        result_delete_ids: set[str] = set()
        for page_id in deleted_ids:
            entry = current_entries.get(page_id)
            if entry is None:
                continue
            result_delete_ids.add(page_id)
            if path_owners.get(entry.export_path, set()) - {page_id}:
                logger.debug("Path of deleted page %s is claimed by another page.", page_id)
            elif cls._unlink_page_files(entry.export_path, entry.type):
                logger.info("Deleted removed page: %s", entry.export_path)

        if result_delete_ids:
            with cls._thread_lock:
                cls._lock.save(cls._lockfile_path, delete_ids=result_delete_ids)

        stats = get_stats()
        for _ in result_delete_ids:
            stats.inc_removed()
