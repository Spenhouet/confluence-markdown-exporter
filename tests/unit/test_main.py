"""Unit tests for main module."""

from unittest.mock import patch

import pytest
import typer

from confluence_markdown_exporter.main import app
from confluence_markdown_exporter.main import version


class TestVersionCommand:
    """Test cases for version command."""

    def test_version_output(self, capsys: pytest.CaptureFixture[str]) -> None:
        """Test that version command outputs correct format."""
        version()

        captured = capsys.readouterr()
        assert "confluence-markdown-exporter" in captured.out
        # Should contain version information
        assert len(captured.out.strip()) > len("confluence-markdown-exporter")


class TestAppConfiguration:
    """Test cases for the Typer app configuration."""

    def test_app_is_typer_instance(self) -> None:
        """Test that app is a Typer instance."""
        assert isinstance(app, typer.Typer)

    def test_app_has_commands(self) -> None:
        """Test that app has expected top-level commands."""
        commands = [
            callback.callback.__name__.replace("_", "-")
            for callback in app.registered_commands
            if callback.callback is not None
        ]

        expected_commands = ["pages", "pages-with-descendants", "spaces", "orgs", "version"]
        for expected_command in expected_commands:
            assert expected_command in commands

    def test_app_has_config_group(self) -> None:
        """Test that the config sub-app is registered as a command group."""
        group_names = [group.name for group in app.registered_groups]
        assert "config" in group_names


class TestNonInteractiveAuthFailure:
    """Auth failures must not open the interactive menu in CI or wrappers."""

    @staticmethod
    def _failing_app(service: str) -> typer.Typer:
        from confluence_markdown_exporter.api_clients import AuthNotConfiguredError
        from confluence_markdown_exporter.main import _CmeTyper

        failing = _CmeTyper()

        @failing.command()
        def export() -> None:
            url = "https://example.atlassian.net"
            raise AuthNotConfiguredError(url, service)

        return failing

    @pytest.mark.parametrize(
        ("env", "value"), [("CME_NON_INTERACTIVE", "1"), ("CI", "true")]
    )
    def test_exits_with_error_instead_of_menu(
        self,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
        env: str,
        value: str,
    ) -> None:
        monkeypatch.setenv(env, value)
        with (
            patch(
                "confluence_markdown_exporter.utils.config_interactive.main_config_menu_loop"
            ) as menu,
            pytest.raises(SystemExit) as exc,
        ):
            self._failing_app("Jira")([], standalone_mode=False)
        assert exc.value.code == 1
        menu.assert_not_called()
        err = capsys.readouterr().err
        assert "Jira credentials for https://example.atlassian.net" in err
        assert "export.enable_jira_enrichment=false" in err

    def test_interactive_terminal_opens_menu(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("CME_NON_INTERACTIVE", raising=False)
        monkeypatch.delenv("CI", raising=False)
        with (
            patch("confluence_markdown_exporter.main._is_interactive", return_value=True),
            patch(
                "confluence_markdown_exporter.utils.config_interactive.main_config_menu_loop"
            ) as menu,
            pytest.raises(SystemExit),
        ):
            self._failing_app("Confluence")([], standalone_mode=False)
        menu.assert_called_once_with(
            "auth.confluence", new_instance_url="https://example.atlassian.net"
        )


class TestSummaryExitCode:
    """The summary must signal failed pages or attachments via the exit code."""

    def test_success_does_not_exit(self) -> None:
        from confluence_markdown_exporter.main import _print_summary
        from confluence_markdown_exporter.utils.rich_console import reset_stats

        stats = reset_stats(total=2)
        stats.inc_exported()
        stats.inc_skipped()
        _print_summary()

    def test_failed_page_exits_non_zero(self) -> None:
        from confluence_markdown_exporter.main import _print_summary
        from confluence_markdown_exporter.utils.rich_console import reset_stats

        stats = reset_stats(total=2)
        stats.inc_exported()
        stats.inc_failed()
        with pytest.raises(typer.Exit) as exc:
            _print_summary()
        assert exc.value.exit_code == 1

    def test_failed_attachment_exits_non_zero(self) -> None:
        from confluence_markdown_exporter.main import _print_summary
        from confluence_markdown_exporter.utils.rich_console import reset_stats

        stats = reset_stats(total=1)
        stats.inc_exported()
        stats.inc_attachments_failed()
        with pytest.raises(typer.Exit) as exc:
            _print_summary()
        assert exc.value.exit_code == 1


class TestPagesInaccessiblePage:
    """`cme pages` must fail on a page it cannot read, like the tree export does.

    Page.from_url returns a "Page not accessible" placeholder when the page
    answers 403/404. Recording that placeholder in the lockfile replaces the
    page's real entry, so cleanup deletes the last good export as a moved
    page's old path while the summary still reports it as exported.
    """

    @staticmethod
    def _page(page_id: int, title: str) -> object:
        from unittest.mock import MagicMock

        page = MagicMock()
        page.id = page_id
        page.title = title
        page.base_url = "https://example.atlassian.net"
        page.export.return_value = []
        return page

    def _run_pages(self, fetched: list) -> tuple:
        from unittest.mock import patch

        from confluence_markdown_exporter.main import pages
        from confluence_markdown_exporter.utils.rich_console import get_stats

        urls = [f"https://example.atlassian.net/pages/{p.id}" for p in fetched]
        with (
            patch("confluence_markdown_exporter.main._init_logging"),
            patch("confluence_markdown_exporter.main.LockfileManager") as lockfile,
            patch(
                "confluence_markdown_exporter.confluence.Page.from_url",
                side_effect=fetched,
            ),
            patch("confluence_markdown_exporter.confluence.sync_removed_pages"),
        ):
            lockfile.should_export.return_value = True
            try:
                pages(urls)
                exit_code = 0
            except typer.Exit as exc:
                exit_code = exc.exit_code
        return get_stats(), lockfile, exit_code

    def test_inaccessible_page_counts_as_failed_and_is_not_recorded(self) -> None:
        inaccessible = self._page(123, "Page not accessible")

        stats, lockfile, exit_code = self._run_pages([inaccessible])

        assert exit_code == 1
        assert (stats.exported, stats.failed) == (0, 1)
        inaccessible.export.assert_not_called()
        lockfile.record_page.assert_not_called()
        lockfile.should_export.assert_not_called()

    def test_inaccessible_page_keeps_its_known_title(self) -> None:
        from confluence_markdown_exporter.utils.page_registry import PageTitleRegistry

        PageTitleRegistry.reset()
        PageTitleRegistry.register(123, "Runbook")

        self._run_pages([self._page(123, "Page not accessible")])

        assert PageTitleRegistry.get(123) == "Runbook"

    def test_accessible_pages_still_export_alongside_inaccessible(self) -> None:
        inaccessible = self._page(123, "Page not accessible")
        accessible = self._page(456, "Runbook")

        stats, lockfile, exit_code = self._run_pages([inaccessible, accessible])

        assert exit_code == 1
        assert (stats.exported, stats.failed) == (1, 1)
        accessible.export.assert_called_once_with()
        lockfile.record_page.assert_called_once_with(accessible, [])


class TestRedactConfig:
    """`_redact_config` must not leak credentials in bug report output."""

    @staticmethod
    def _config() -> dict:
        return {
            "auth": {
                "confluence": {
                    "https://example.atlassian.net": {
                        "api_token": "confluence-api-token",
                        "pat": "confluence-pat",
                        "username": "confluence-user",
                        "session_cookies": "confluence-cookie=secret",
                        "cloud_id": "confluence-cloud-id",
                    },
                    "https://confluence.example.com": {
                        "session_cookies": "",
                    },
                },
                "jira": {
                    "https://example.atlassian.net": {
                        "api_token": "jira-api-token",
                        "pat": "jira-pat",
                        "username": "jira-user",
                        "session_cookies": "jira-cookie=secret",
                        "cloud_id": "jira-cloud-id",
                    },
                    "https://jira.example.com": {
                        "session_cookies": "",
                    },
                },
            },
            "export": {"output_path": "export-path"},
        }

    @pytest.mark.parametrize("service", ["confluence", "jira"])
    def test_redacts_session_cookies(self, service: str) -> None:
        from confluence_markdown_exporter.main import _redact_config

        redacted = _redact_config(self._config())

        details = redacted["auth"][service]["https://******.atlassian.net"]
        assert details == {
            "api_token": "[redacted]",
            "pat": "[redacted]",
            "username": "[redacted]",
            "session_cookies": "[redacted]",
            "cloud_id": "[redacted]",
        }

    @pytest.mark.parametrize("service", ["confluence", "jira"])
    def test_keeps_empty_session_cookies_empty(self, service: str) -> None:
        from confluence_markdown_exporter.main import _redact_config

        redacted = _redact_config(self._config())

        assert redacted["auth"][service]["[redacted]"] == {"session_cookies": ""}
