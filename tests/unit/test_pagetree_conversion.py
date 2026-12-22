"""Unit tests for the content-tree / page-tree macro conversion."""

import logging
from collections.abc import Callable
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import MagicMock
from unittest.mock import patch

import pytest
from bs4 import BeautifulSoup

from confluence_markdown_exporter.confluence import Descendant
from confluence_markdown_exporter.confluence import Page
from confluence_markdown_exporter.confluence import Space
from confluence_markdown_exporter.utils.page_registry import PageTitleRegistry


@pytest.fixture(autouse=True)
def _link_target_via_from_id() -> Iterator[None]:
    """Resolve link targets through Page.from_id, which these tests patch."""
    from confluence_markdown_exporter import confluence

    def resolve(page_id: int, base_url: str) -> object:
        return confluence.Page.from_id(page_id, base_url)

    with patch.object(confluence, "_link_target", side_effect=resolve):
        yield


BASE_URL = "https://example.atlassian.net/wiki"


def _ancestor(page_id: int) -> MagicMock:
    anc = MagicMock()
    anc.id = page_id
    return anc


def _descendant(page_id: int, title: str, ancestors: list[int]) -> MagicMock:
    desc = MagicMock()
    desc.id = page_id
    desc.title = title
    desc.ancestors = [_ancestor(a) for a in ancestors]
    return desc


def _make_page(
    editor2: str,
    descendants: list[MagicMock] | None = None,
    homepage: int | None = None,
) -> MagicMock:
    page = MagicMock(spec=Page)
    page.id = 100
    page.title = "Root Page"
    page.html = "<h1>Root Page</h1>"
    page.labels = []
    page.ancestors = []
    page.attachments = []
    page.editor2 = editor2
    page.body_storage = ""
    page.base_url = BASE_URL
    page.descendants = descendants or []
    page.space = MagicMock()
    page.space.key = "TEST"
    page.space.homepage = homepage
    return page


def _content_tree_editor2(
    root: str = "@self", depth: str | None = None, space_key: str | None = None
) -> str:
    """Build a page-tree macro in the real storage format.

    The `root` value is carried in a nested `ri:page` `ri:content-title` attribute, as
    Confluence actually stores it (verified against a live page), not as element text. A
    cross-space root also carries a `ri:space-key`.
    """
    depth_param = f'<ac:parameter ac:name="startDepth">{depth}</ac:parameter>' if depth else ""
    space_attr = f' ri:space-key="{space_key}"' if space_key else ""
    return (
        '<ac:structured-macro ac:name="content-tree" ac:macro-id="ct-1">'
        '<ac:parameter ac:name="root">'
        f'<ac:link><ri:page ri:content-title="{root}"{space_attr} /></ac:link>'
        "</ac:parameter>"
        f"{depth_param}"
        "</ac:structured-macro>"
    )


CT_DIV = '<div data-macro-name="content-tree" data-macro-id="ct-1"></div>'
CHILDREN_DIV = '<div data-macro-name="children" data-macro-id="ct-1"></div>'


def _children_editor2(all_param: str | None = None, depth: str | None = None) -> str:
    extra = ""
    if all_param is not None:
        extra += f'<ac:parameter ac:name="all">{all_param}</ac:parameter>'
    if depth is not None:
        extra += f'<ac:parameter ac:name="depth">{depth}</ac:parameter>'
    return (
        f'<ac:structured-macro ac:name="children" ac:macro-id="ct-1">{extra}</ac:structured-macro>'
    )


def _linked_page(page_id: int, title: str) -> MagicMock:
    page = MagicMock(spec=Page)
    page.id = page_id
    page.title = title
    return page


def _from_id_factory(titles: dict[int, str]) -> Callable[[int, str], MagicMock]:
    def _from_id(page_id: int, _base_url: str) -> MagicMock:
        return _linked_page(page_id, titles.get(page_id, "Unknown"))

    return _from_id


def _converter(mock_settings: MagicMock, page: MagicMock) -> Page.Converter:
    PageTitleRegistry.reset()
    mock_settings.export.include_document_title = False
    mock_settings.export.page_breadcrumbs = False
    mock_settings.export.page_href = "wiki"
    return Page.Converter(page)


TITLES = {1: "Child A", 2: "Child B", 3: "Grandchild B1"}


def _el() -> BeautifulSoup:
    return BeautifulSoup(CT_DIV, "html.parser").find("div")


def _children_el() -> BeautifulSoup:
    return BeautifulSoup(CHILDREN_DIV, "html.parser").find("div")


NESTED_DESCENDANTS = [
    _descendant(1, "Child A", [100]),
    _descendant(2, "Child B", [100]),
    _descendant(3, "Grandchild B1", [100, 2]),
]


@patch("confluence_markdown_exporter.confluence.Page.from_id")
@patch("confluence_markdown_exporter.confluence.settings")
def test_content_tree_renders_nested_list(
    mock_settings: MagicMock, mock_from_id: MagicMock
) -> None:
    mock_from_id.side_effect = _from_id_factory(TITLES)
    descendants = [
        _descendant(1, "Child A", [100]),
        _descendant(2, "Child B", [100]),
        _descendant(3, "Grandchild B1", [100, 2]),
    ]
    converter = _converter(mock_settings, _make_page(_content_tree_editor2(), descendants))

    result = converter.convert_pagetree(_el(), "", [])

    assert result == "\n- [[Child A]]\n- [[Child B]]\n  - [[Grandchild B1]]\n\n"


@pytest.mark.parametrize(
    ("href_style", "space_key", "ancestor_gate", "expected_link"),
    [
        ("wiki", "TEST", None, "[[Child A]]"),
        ("relative", "TEST", None, "[Child A](Child%20A.md)"),
        ("relative", "OTHER", 100, "[Child A](../OTHER/Child%20A.md)"),
        ("absolute", "OTHER", None, "[Child A](/OTHER/Child%20A.md)"),
        ("relative", "OTHER", 999, "[Child A](https://example.atlassian.net/wiki/pages/1)"),
    ],
)
@patch("confluence_markdown_exporter.confluence.settings")
def test_content_tree_uses_descendant_details_without_refetching_pages(
    mock_settings: MagicMock,
    href_style: str,
    space_key: str,
    ancestor_gate: int | None,
    expected_link: str,
) -> None:
    mock_settings.export.ancestors_include_homepage = False
    space = Space(base_url=BASE_URL, key=space_key, name=space_key, description="", homepage=None)
    with patch("confluence_markdown_exporter.confluence.Space.from_key", return_value=space):
        descendant = Descendant.from_json(
            {
                "id": "1",
                "title": "Child A",
                "_expandable": {"space": f"/rest/api/space/{space_key}"},
                "_links": {"base": BASE_URL, "webui": "/pages/1"},
                "ancestors": [
                    {"id": "999", "title": "Homepage"},
                    {"id": "100", "title": "Root Page"},
                ],
            },
            BASE_URL,
        )
    page = _make_page(_content_tree_editor2())
    page.descendants = [descendant]
    page.export_path = Path("TEST/Root Page.md")
    converter = _converter(mock_settings, page)
    mock_settings.export.page_href = href_style
    mock_settings.export.page_href_relative_only_if_ancestor_of = ancestor_gate
    mock_settings.export.page_path = "{space_key}/{page_title}.md"
    mock_settings.export.page_path_if_parent = None

    with patch(
        "confluence_markdown_exporter.confluence._link_target",
        side_effect=AssertionError("descendant details are already available"),
    ):
        result = converter.convert_pagetree(_el(), "", [])

    assert result == f"\n- {expected_link}\n\n"


@patch("confluence_markdown_exporter.confluence.settings")
def test_repeated_content_tree_reuses_descendants(
    mock_settings: MagicMock,
) -> None:
    descendants = [_descendant(1, "Child A", [100])]
    page = _make_page(_content_tree_editor2(), descendants)

    class CountingPage:
        def __init__(self) -> None:
            self.descendants_calls = 0

        def __getattr__(self, name: str) -> object:
            return getattr(page, name)

        @property
        def descendants(self) -> list[MagicMock]:
            self.descendants_calls += 1
            return descendants

    counting_page = CountingPage()
    converter = _converter(mock_settings, counting_page)

    converter.convert_pagetree(_el(), "", [])
    converter.convert_pagetree(_el(), "", [])

    assert counting_page.descendants_calls == 1


@patch("confluence_markdown_exporter.confluence.Page.from_id")
@patch("confluence_markdown_exporter.confluence.settings")
def test_content_tree_depth_limits_nesting(
    mock_settings: MagicMock, mock_from_id: MagicMock
) -> None:
    mock_from_id.side_effect = _from_id_factory(TITLES)
    descendants = [
        _descendant(1, "Child A", [100]),
        _descendant(2, "Child B", [100]),
        _descendant(3, "Grandchild B1", [100, 2]),
    ]
    converter = _converter(mock_settings, _make_page(_content_tree_editor2(depth="1"), descendants))

    result = converter.convert_pagetree(_el(), "", [])

    assert result == "\n- [[Child A]]\n- [[Child B]]\n\n"
    assert "Grandchild" not in result


@patch("confluence_markdown_exporter.confluence.Page.from_id")
@patch("confluence_markdown_exporter.confluence.settings")
def test_content_tree_no_descendants_returns_empty(
    mock_settings: MagicMock, mock_from_id: MagicMock
) -> None:
    mock_from_id.side_effect = _from_id_factory(TITLES)
    converter = _converter(mock_settings, _make_page(_content_tree_editor2(), []))

    assert converter.convert_pagetree(_el(), "", []) == ""


@patch("confluence_markdown_exporter.confluence.Page.from_id")
@patch("confluence_markdown_exporter.confluence.settings")
def test_content_tree_root_home_resolves_via_homepage(
    mock_settings: MagicMock, mock_from_id: MagicMock
) -> None:
    homepage_page = _make_page("", descendants=[_descendant(1, "Child A", [200])], homepage=None)
    homepage_page.id = 200

    def _from_id(page_id: int, _base_url: str) -> MagicMock:
        if page_id == 200:
            return homepage_page
        return _linked_page(page_id, TITLES.get(page_id, "Unknown"))

    mock_from_id.side_effect = _from_id
    page = _make_page(_content_tree_editor2(root="@home"), descendants=[], homepage=200)
    converter = _converter(mock_settings, page)

    result = converter.convert_pagetree(_el(), "", [])

    assert result == "\n- [[Child A]]\n\n"


@patch("confluence_markdown_exporter.confluence.settings")
def test_content_tree_root_home_without_homepage_returns_empty(
    mock_settings: MagicMock,
) -> None:
    page = _make_page(_content_tree_editor2(root="@home"), descendants=[], homepage=None)
    converter = _converter(mock_settings, page)

    assert converter.convert_pagetree(_el(), "", []) == ""


@patch("confluence_markdown_exporter.confluence.get_thread_confluence")
@patch("confluence_markdown_exporter.confluence.settings")
def test_content_tree_unresolvable_title_root_returns_empty(
    mock_settings: MagicMock, mock_client_factory: MagicMock
) -> None:
    client = MagicMock()
    client.get.return_value = {"results": []}
    mock_client_factory.return_value = client

    page = _make_page(_content_tree_editor2(root="Missing Page"), descendants=[])
    converter = _converter(mock_settings, page)

    assert converter.convert_pagetree(_el(), "", []) == ""


@patch("confluence_markdown_exporter.confluence.Page.from_id")
@patch("confluence_markdown_exporter.confluence.get_thread_confluence")
@patch("confluence_markdown_exporter.confluence.settings")
def test_content_tree_cross_space_root_uses_space_key(
    mock_settings: MagicMock, mock_client_factory: MagicMock, mock_from_id: MagicMock
) -> None:
    client = MagicMock()
    client.get.return_value = {"results": [{"id": 300, "title": "Other Root"}]}
    mock_client_factory.return_value = client

    other_root = _make_page("", descendants=[_descendant(5, "Other Child", [300])])
    other_root.id = 300

    def _from_id(page_id: int, _base_url: str) -> MagicMock:
        if page_id == 300:
            return other_root
        return _linked_page(page_id, {5: "Other Child"}.get(page_id, "Unknown"))

    mock_from_id.side_effect = _from_id
    page = _make_page(_content_tree_editor2(root="Other Root", space_key="OTHER"), descendants=[])
    converter = _converter(mock_settings, page)

    result = converter.convert_pagetree(_el(), "", [])

    assert result == "\n- [[Other Child]]\n\n"
    # The CQL lookup targets the referenced space, not the current page's space.
    cql = client.get.call_args.kwargs["params"]["cql"]
    assert 'space="OTHER"' in cql


@patch("confluence_markdown_exporter.confluence.get_thread_confluence")
@patch("confluence_markdown_exporter.confluence.settings")
def test_content_tree_title_mismatch_returns_empty(
    mock_settings: MagicMock, mock_client_factory: MagicMock
) -> None:
    # CQL returns a fuzzy match with a different title; it must be rejected.
    client = MagicMock()
    client.get.return_value = {"results": [{"id": 7, "title": "Design Notes"}]}
    mock_client_factory.return_value = client

    page = _make_page(_content_tree_editor2(root="Design"), descendants=[])
    converter = _converter(mock_settings, page)

    assert converter.convert_pagetree(_el(), "", []) == ""


@patch("confluence_markdown_exporter.confluence.Page.from_id")
@patch("confluence_markdown_exporter.confluence.settings")
def test_content_tree_dispatched_via_convert_div(
    mock_settings: MagicMock, mock_from_id: MagicMock
) -> None:
    mock_from_id.side_effect = _from_id_factory(TITLES)
    descendants = [_descendant(1, "Child A", [100])]
    converter = _converter(mock_settings, _make_page(_content_tree_editor2(), descendants))

    result = converter.convert_div(_el(), "", [])

    assert result == "\n- [[Child A]]\n\n"


@patch("confluence_markdown_exporter.confluence.Page.from_id")
@patch("confluence_markdown_exporter.confluence.settings")
def test_content_tree_plaintext_root_falls_back_to_text(
    mock_settings: MagicMock, mock_from_id: MagicMock
) -> None:
    # Some macro variants store `root` as plain element text instead of an ri:page link.
    mock_from_id.side_effect = _from_id_factory(TITLES)
    editor2 = (
        '<ac:structured-macro ac:name="content-tree" ac:macro-id="ct-1">'
        '<ac:parameter ac:name="root">@self</ac:parameter>'
        "</ac:structured-macro>"
    )
    descendants = [_descendant(1, "Child A", [100])]
    converter = _converter(mock_settings, _make_page(editor2, descendants))

    result = converter.convert_pagetree(_el(), "", [])

    assert result == "\n- [[Child A]]\n\n"


@patch("confluence_markdown_exporter.confluence.Page.from_id")
@patch("confluence_markdown_exporter.confluence.settings")
def test_children_macro_defaults_to_direct_children(
    mock_settings: MagicMock, mock_from_id: MagicMock
) -> None:
    mock_from_id.side_effect = _from_id_factory(TITLES)
    converter = _converter(mock_settings, _make_page(_children_editor2(), NESTED_DESCENDANTS))

    result = converter.convert_pagetree(_children_el(), "", [])

    assert result == "\n- [[Child A]]\n- [[Child B]]\n\n"
    assert "Grandchild" not in result


@patch("confluence_markdown_exporter.confluence.Page.from_id")
@patch("confluence_markdown_exporter.confluence.settings")
def test_children_macro_all_true_renders_full_tree(
    mock_settings: MagicMock, mock_from_id: MagicMock
) -> None:
    mock_from_id.side_effect = _from_id_factory(TITLES)
    converter = _converter(
        mock_settings, _make_page(_children_editor2(all_param="true"), NESTED_DESCENDANTS)
    )

    result = converter.convert_pagetree(_children_el(), "", [])

    assert result == "\n- [[Child A]]\n- [[Child B]]\n  - [[Grandchild B1]]\n\n"


@patch("confluence_markdown_exporter.confluence.Page.from_id")
@patch("confluence_markdown_exporter.confluence.settings")
def test_children_macro_explicit_depth_overrides_default(
    mock_settings: MagicMock, mock_from_id: MagicMock
) -> None:
    mock_from_id.side_effect = _from_id_factory(TITLES)
    converter = _converter(
        mock_settings, _make_page(_children_editor2(depth="2"), NESTED_DESCENDANTS)
    )

    result = converter.convert_pagetree(_children_el(), "", [])

    assert result == "\n- [[Child A]]\n- [[Child B]]\n  - [[Grandchild B1]]\n\n"


@patch("confluence_markdown_exporter.confluence.Page.from_id")
@patch("confluence_markdown_exporter.confluence.settings")
def test_unmatched_macro_id_warns_and_falls_back(
    mock_settings: MagicMock,
    mock_from_id: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    mock_from_id.side_effect = _from_id_factory(TITLES)
    # Storage macro has a different macro-id than the rendered div's data-macro-id.
    editor2 = (
        '<ac:structured-macro ac:name="content-tree" ac:macro-id="other-id">'
        '<ac:parameter ac:name="root">'
        '<ac:link><ri:page ri:content-title="@self" /></ac:link>'
        "</ac:parameter>"
        "</ac:structured-macro>"
    )
    descendants = [_descendant(1, "Child A", [100])]
    converter = _converter(mock_settings, _make_page(editor2, descendants))

    with caplog.at_level(logging.WARNING):
        result = converter.convert_pagetree(_el(), "", [])

    # Falls back to defaults (root=@self -> current page) and logs a warning.
    assert result == "\n- [[Child A]]\n\n"
    assert any("not found in storage XML" in rec.message for rec in caplog.records)


@patch("confluence_markdown_exporter.confluence.Page.from_id")
@patch("confluence_markdown_exporter.confluence.settings")
def test_descendant_with_zero_id_is_skipped(
    mock_settings: MagicMock, mock_from_id: MagicMock
) -> None:
    mock_from_id.side_effect = _from_id_factory(TITLES)
    descendants = [
        _descendant(1, "Child A", [100]),
        _descendant(0, "Broken", [100]),
    ]
    converter = _converter(mock_settings, _make_page(_content_tree_editor2(), descendants))

    result = converter.convert_pagetree(_el(), "", [])

    assert result == "\n- [[Child A]]\n\n"
    assert "Broken" not in result
