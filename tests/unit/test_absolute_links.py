"""Absolute links use forward slashes on every platform."""

from pathlib import PureWindowsPath
from unittest.mock import MagicMock
from unittest.mock import patch

from confluence_markdown_exporter.confluence import Page

WINDOWS_PATH = PureWindowsPath("DEV", "Home", "Doc.md")


def test_absolute_href_uses_forward_slashes_for_windows_paths() -> None:
    """Page and attachment links do not contain backslashes on Windows."""
    href = Page.Converter._get_path_for_href(MagicMock(), WINDOWS_PATH, "absolute")

    assert href == "/DEV/Home/Doc.md"


@patch("confluence_markdown_exporter.confluence.settings")
def test_absolute_database_link_uses_forward_slashes_for_windows_paths(
    mock_settings: MagicMock,
) -> None:
    """Links between database entries do not contain backslashes on Windows."""
    mock_settings.export.page_href = "absolute"

    link = Page._format_in_scope_link(MagicMock(), WINDOWS_PATH, "Doc", "My label")

    assert link == "[My label](/DEV/Home/Doc.md)"
