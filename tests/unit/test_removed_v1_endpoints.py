"""Fallbacks for Confluence Cloud sites that removed v1 endpoints (HTTP 410), see #383."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import MagicMock
from unittest.mock import patch

import pytest
from requests import HTTPError
from requests import Response

from confluence_markdown_exporter.confluence import Attachment
from confluence_markdown_exporter.confluence import Folder
from confluence_markdown_exporter.confluence import Organization
from confluence_markdown_exporter.confluence import Page
from confluence_markdown_exporter.confluence import Space
from confluence_markdown_exporter.confluence import _export_page_worker
from confluence_markdown_exporter.confluence import _render_path_template
from confluence_markdown_exporter.utils.rich_console import reset_stats

if TYPE_CHECKING:
    from collections.abc import Iterator

BASE_URL = "https://example.atlassian.net"
MODULE = "confluence_markdown_exporter.confluence"


def _http_error(status: int) -> HTTPError:
    response = Response()
    response.status_code = status
    return HTTPError(f"HTTP {status}", response=response)


GONE = _http_error(410)


@pytest.fixture(autouse=True)
def _clear_caches() -> Iterator[None]:
    for cached in (Space.from_key, Folder.from_id, Organization.from_url, Page.from_id):
        cached.cache_clear()
    yield
    for cached in (Space.from_key, Folder.from_id, Organization.from_url, Page.from_id):
        cached.cache_clear()


@pytest.fixture
def client() -> Iterator[MagicMock]:
    mock = MagicMock()
    with patch(f"{MODULE}.get_thread_confluence", return_value=mock):
        yield mock


class TestSpace:
    def test_falls_back_to_v2_space_on_410(self, client: MagicMock) -> None:
        client.get_space.side_effect = GONE
        client.get.return_value = {
            "results": [
                {
                    "key": "DEV",
                    "name": "Development",
                    "homepageId": "42",
                    "description": {"plain": {"value": "About"}},
                }
            ]
        }
        space = Space.from_key("DEV", BASE_URL)
        assert (space.key, space.name, space.description, space.homepage) == (
            "DEV",
            "Development",
            "About",
            42,
        )
        assert client.get.call_args.kwargs["params"]["keys"] == "DEV"

    def test_other_errors_are_not_swallowed(self, client: MagicMock) -> None:
        client.get_space.side_effect = _http_error(500)
        with pytest.raises(HTTPError):
            Space.from_key("DEV", BASE_URL)
        client.get.assert_not_called()


class TestOrganization:
    def test_falls_back_to_v2_space_list_on_410(self, client: MagicMock) -> None:
        client.get_all_spaces.side_effect = GONE
        client.url = f"{BASE_URL}/wiki"
        client.get.return_value = {
            "results": [
                {"key": "A", "name": "A", "type": "global", "homepageId": "1"},
                {"key": "~me", "name": "Me", "type": "personal", "homepageId": "2"},
            ]
        }
        org = Organization.from_url(BASE_URL)
        assert [space.key for space in org.spaces] == ["A"]


class TestFolder:
    def test_falls_back_to_v2_folder_on_410(self, client: MagicMock) -> None:
        def get(path: str, **_kwargs: object) -> dict:
            if path.startswith("rest/api/content/"):
                raise GONE
            return {"id": "7", "title": "Docs"}

        client.get.side_effect = get
        folder = Folder.from_id(7, BASE_URL)
        assert (folder.id, folder.title) == (7, "Docs")


class TestPage:
    def test_falls_back_to_cql_search_on_410(self, client: MagicMock) -> None:
        client.get_page_by_id.side_effect = GONE
        client.get_space.return_value = {"key": "DEV", "name": "Dev", "homepage": {"id": "1"}}
        client.get.return_value = {
            "results": [
                {
                    "id": "123",
                    "type": "page",
                    "title": "Found",
                    "_expandable": {"space": "/rest/api/space/DEV"},
                }
            ]
        }
        with patch(f"{MODULE}.Attachment.from_page_id", return_value=[]):
            page = Page.from_id(123, BASE_URL)
        assert page.title == "Found"
        assert client.get.call_args.kwargs["params"]["cql"] == "id=123"

    def test_missing_page_is_inaccessible(self, client: MagicMock) -> None:
        client.get_page_by_id.side_effect = GONE
        client.get.return_value = {"results": []}
        assert Page.from_id(123, BASE_URL).title == "Page not accessible"


class TestAttachments:
    def test_falls_back_to_cql_search_on_410(self, client: MagicMock) -> None:
        client.get_attachments_from_content.side_effect = GONE
        client.get_space.return_value = {"key": "DEV", "name": "Dev", "homepage": {"id": "1"}}
        client.get.return_value = {"results": [{"id": "att1", "title": "a.png"}]}
        attachments = Attachment.from_page_id(123, BASE_URL)
        assert [att.id for att in attachments] == ["att1"]
        assert client.get.call_args.kwargs["params"]["cql"] == ("type=attachment AND container=123")


class TestInaccessiblePage:
    def test_counts_as_failed_and_is_not_recorded(self) -> None:
        stats = reset_stats(total=1)
        inaccessible = MagicMock(title="Page not accessible")
        with (
            patch(f"{MODULE}.Page.from_id", return_value=inaccessible),
            patch(f"{MODULE}.LockfileManager.record_page") as record,
        ):
            _export_page_worker(MagicMock(id=1, base_url=BASE_URL), stats)
        assert (stats.exported, stats.failed) == (0, 1)
        record.assert_not_called()
        inaccessible.export.assert_not_called()


class TestRenderPathTemplate:
    @pytest.mark.parametrize(
        ("template", "expected"),
        [
            ("{ancestor_titles}/{page_title}.md", "Title.md"),
            ("{space}/{ancestor_titles}/{page_title}.md", "S/Title.md"),
            ("{ancestor_titles}/{page_title}/README.md", "Title/README.md"),
            ("{space}/{parent}/{page_title}.md", "S/P/Title.md"),
        ],
    )
    def test_empty_segments_are_dropped(self, template: str, expected: str) -> None:
        values = {"ancestor_titles": "", "page_title": "Title", "space": "S", "parent": "P"}
        path = _render_path_template(template, values)
        assert path == Path(expected)
        assert not path.is_absolute()
