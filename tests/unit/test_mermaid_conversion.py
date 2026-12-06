"""Tests for the Forge "Mermaid diagram" app on Confluence Cloud.

The app is rendered into body.view as Confluence's generic "We don't have a way to
export this macro." placeholder. The source lives in body.storage, in the
`guest-params.input` parameter of an `adf-extension`, HTML-escaped.
"""

from html import escape

from tests.unit.test_plantumlcloud_placeholders import FORGE_TEXT
from tests.unit.test_plantumlcloud_placeholders import UML_A
from tests.unit.test_plantumlcloud_placeholders import forge_extension
from tests.unit.test_plantumlcloud_placeholders import placeholder
from tests.unit.test_plantumlcloud_placeholders import render

MERMAID_KEY = "8c5438cd-app/f562d20f-env/static/mermaid-diagram"
GRAPH_A = 'flowchart TD\n    A["Start<br/>(Edge)"] -->|network| B[End]'
GRAPH_B = "sequenceDiagram\n    Alice->>Bob: Hi"


def mermaid_extension(source: str, local_id: str) -> str:
    """A Mermaid app extension in body.storage, with its `adf-fallback` copy."""
    node = (
        '<ac:adf-node type="extension">'
        f'<ac:adf-attribute key="extension-key">{MERMAID_KEY}</ac:adf-attribute>'
        '<ac:adf-attribute key="extension-type">com.atlassian.ecosystem</ac:adf-attribute>'
        '<ac:adf-attribute key="parameters">'
        f'<ac:adf-parameter key="local-id">{local_id}</ac:adf-parameter>'
        '<ac:adf-parameter key="extension-title">Mermaid diagram</ac:adf-parameter>'
        '<ac:adf-parameter key="guest-params">'
        f'<ac:adf-parameter key="input">{escape(source)}</ac:adf-parameter>'
        '<ac:adf-parameter key="url" /></ac:adf-parameter>'
        "</ac:adf-attribute>"
        f'<ac:adf-attribute key="local-id">node-{local_id}</ac:adf-attribute>'
        "</ac:adf-node>"
    )
    return f"<ac:adf-extension>{node}<ac:adf-fallback>{node}</ac:adf-fallback></ac:adf-extension>"


class TestMermaidForgeConversion:
    def test_diagrams_are_exported_in_order_as_mermaid_blocks(self) -> None:
        storage = (
            '<p local-id="p1" />'
            + mermaid_extension(GRAPH_A, "m1")
            + '<p local-id="p2" />'
            + mermaid_extension(GRAPH_B, "m2")
        )
        html = (
            '<p local-id="p1" />'
            + placeholder(FORGE_TEXT)
            + '<p local-id="p2" />'
            + placeholder(FORGE_TEXT)
        )

        markdown = render(storage, html)

        assert f"```mermaid\n{GRAPH_A}\n```" in markdown
        assert f"```mermaid\n{GRAPH_B}\n```" in markdown
        assert markdown.index(GRAPH_A) < markdown.index(GRAPH_B)
        assert FORGE_TEXT not in markdown

    def test_mermaid_and_plantuml_apps_on_one_page(self) -> None:
        storage = (
            '<p local-id="p1" />'
            + mermaid_extension(GRAPH_A, "m1")
            + '<p local-id="p2" />'
            + forge_extension(UML_A, "f1")
        )
        html = (
            '<p local-id="p1" />'
            + placeholder(FORGE_TEXT)
            + '<p local-id="p2" />'
            + placeholder(FORGE_TEXT)
        )

        markdown = render(storage, html)

        assert f"```mermaid\n{GRAPH_A}\n```" in markdown
        assert f"```plantuml\n{UML_A}\n```" in markdown

    def test_empty_source_leaves_a_marker(self) -> None:
        storage = '<p local-id="p1" />' + mermaid_extension("", "m1")
        html = '<p local-id="p1" />' + placeholder(FORGE_TEXT)

        markdown = render(storage, html)

        assert "<!-- Mermaid diagram (source not found) -->" in markdown
        assert "```" not in markdown
