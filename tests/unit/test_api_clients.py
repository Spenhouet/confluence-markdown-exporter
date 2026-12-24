"""Unit tests for api_clients module."""

import urllib.parse
from unittest.mock import MagicMock
from unittest.mock import patch

import pytest
import requests
from atlassian.errors import ApiError
from pydantic import SecretStr

from confluence_markdown_exporter.api_clients import ApiClientFactory
from confluence_markdown_exporter.api_clients import AuthNotConfiguredError
from confluence_markdown_exporter.api_clients import ConfluenceRef
from confluence_markdown_exporter.api_clients import _get_confluence_sdk_url
from confluence_markdown_exporter.api_clients import _get_jira_sdk_url
from confluence_markdown_exporter.api_clients import decode_tiny_link_page_id
from confluence_markdown_exporter.api_clients import get_confluence_instance
from confluence_markdown_exporter.api_clients import parse_confluence_path
from confluence_markdown_exporter.api_clients import response_hook
from confluence_markdown_exporter.utils.app_data_store import ApiDetails
from confluence_markdown_exporter.utils.app_data_store import AtlassianSdkConnectionConfig
from confluence_markdown_exporter.utils.app_data_store import AuthConfig
from confluence_markdown_exporter.utils.app_data_store import ConfigModel
from confluence_markdown_exporter.utils.app_data_store import ConnectionConfig
from tests.conftest import SAMPLE_CONFLUENCE_URL

_PARSE_CONFLUENCE_PATH_CASES = [
    (
        "https://company.atlassian.net/wiki/spaces/SPACEKEY",
        ConfluenceRef(space_key="SPACEKEY"),
    ),
    (
        "https://company.atlassian.net/wiki/spaces/SPACEKEY/pages/123456789/Page+Title",
        ConfluenceRef(space_key="SPACEKEY", page_id=123456789, page_title="Page Title"),
    ),
    (
        "https://company.atlassian.net/wiki/spaces/SPACEKEY/pages/sddssd/Page+Title",
        None,
    ),
    (
        "https://company.atlassian.net/wiki/spaces/SPACEKEY/overview",
        ConfluenceRef(space_key="SPACEKEY"),
    ),
    (
        "https://api.atlassian.com/ex/confluence/CLOUDID/wiki/spaces/SPACEKEY/pages/123456789/Page+Title",
        ConfluenceRef(space_key="SPACEKEY", page_id=123456789, page_title="Page Title"),
    ),
    (
        "https://api.atlassian.com/ex/confluence/1232132-12312312-21321332/wiki/spaces/SPACEKEY",
        ConfluenceRef(space_key="SPACEKEY"),
    ),
    (
        "https://api.atlassian.com/ex/confluence/1232132-12312312-21321332/wiki/spaces/SPACEKEY/pages/123456789",
        ConfluenceRef(space_key="SPACEKEY", page_id=123456789),
    ),
    (
        "/wiki/spaces/SPACEKEY/",
        ConfluenceRef(space_key="SPACEKEY"),
    ),
    (
        "/wiki/spaces/SPACEKEY/overview",
        ConfluenceRef(space_key="SPACEKEY"),
    ),
    (
        "/wiki/spaces/SPACEKEY/pages/123456789/Page+Title",
        ConfluenceRef(space_key="SPACEKEY", page_id=123456789, page_title="Page Title"),
    ),
    (
        "/ex/confluence/CLOUDID/wiki/spaces/SPACEKEY/pages/123456789/Page+Title",
        ConfluenceRef(space_key="SPACEKEY", page_id=123456789, page_title="Page Title"),
    ),
    (
        "/ex/confluence/1232132-12312312-21321332/wiki/spaces/SPACEKEY",
        ConfluenceRef(space_key="SPACEKEY"),
    ),
    (
        "/ex/confluence/1232132-12312312-21321332/wiki/spaces/SPACEKEY/pages/123456789",
        ConfluenceRef(space_key="SPACEKEY", page_id=123456789),
    ),
    (
        "https://confluence.company.com/display/SPACEKEY",
        ConfluenceRef(space_key="SPACEKEY"),
    ),
    (
        "https://confluence.company.com/display/SPACEKEY/Page+Title",
        ConfluenceRef(space_key="SPACEKEY", page_title="Page Title"),
    ),
    (
        "https://confluence.company.com/SPACEKEY",
        ConfluenceRef(space_key="SPACEKEY"),
    ),
    (
        "https://confluence.company.com/SPACEKEY/Page+Title",
        ConfluenceRef(space_key="SPACEKEY", page_title="Page Title"),
    ),
    (
        "https://company.atlassian.net/display/SPACEKEY/Page+Title",
        ConfluenceRef(space_key="SPACEKEY", page_title="Page Title"),
    ),
    (
        "https://company.atlassian.net/SPACEKEY/Page+Title",
        ConfluenceRef(space_key="SPACEKEY", page_title="Page Title"),
    ),
    (
        "/display/SPACEKEY",
        ConfluenceRef(space_key="SPACEKEY"),
    ),
    (
        "/display/SPACEKEY/Page+Title",
        ConfluenceRef(space_key="SPACEKEY", page_title="Page Title"),
    ),
    (
        "/SPACEKEY",
        ConfluenceRef(space_key="SPACEKEY"),
    ),
    (
        "/SPACEKEY/Page+Title",
        ConfluenceRef(space_key="SPACEKEY", page_title="Page Title"),
    ),
    (
        "https://wiki.aaa.aaa/spaces/SPACEKEY/pages/123456789/Page+Title",
        ConfluenceRef(space_key="SPACEKEY", page_id=123456789, page_title="Page Title"),
    ),
    (
        "/spaces/SPACEKEY/pages/123456789/Page+Title",
        ConfluenceRef(space_key="SPACEKEY", page_id=123456789, page_title="Page Title"),
    ),
    # Personal space keys are derived from usernames and contain a dot
    # (~first.last). Follow-up to #204, which added "~" but not ".".
    (
        "https://company.atlassian.net/wiki/spaces/~jane.doe",
        ConfluenceRef(space_key="~jane.doe"),
    ),
    (
        "/spaces/~jane.doe/pages/123456789/Page+Title",
        ConfluenceRef(space_key="~jane.doe", page_id=123456789, page_title="Page Title"),
    ),
    (
        "/spaces/~jane.doe/overview",
        ConfluenceRef(space_key="~jane.doe"),
    ),
    # The same personal space key in a Server/DC URL: /display/~user/Title.
    # The cloud pattern accepts "~", the server pattern must too, otherwise
    # links to (and exports of) personal-space pages do not resolve.
    (
        "https://confluence.company.com/display/~jane.doe",
        ConfluenceRef(space_key="~jane.doe"),
    ),
    (
        "/display/~jane.doe/Page+Title",
        ConfluenceRef(space_key="~jane.doe", page_title="Page Title"),
    ),
    (
        "/~jane.doe/Page+Title",
        ConfluenceRef(space_key="~jane.doe", page_title="Page Title"),
    ),
    # Tiny links (the "Copy link" shortlink) carry an encoded page id and no space key.
    (
        "https://company.atlassian.net/wiki/x/Fc1bBw",
        ConfluenceRef(page_id=123456789),
    ),
    (
        "/wiki/x/Fc1bBw",
        ConfluenceRef(page_id=123456789),
    ),
    (
        "/x/Fc1bBw",
        ConfluenceRef(page_id=123456789),
    ),
    (
        "/ex/confluence/abc-123/wiki/x/Fc1bBw",
        ConfluenceRef(page_id=123456789),
    ),
    (
        "/wiki/x/FBqZvhw",
        ConfluenceRef(page_id=123456789012),
    ),
    (
        "/wiki/x/not-a-tiny-link-identifier",
        None,
    ),
    # The identifier is well-formed but decodes to a negative number, so it is not a page id.
    (
        "/wiki/x/----------8",
        None,
    ),
]


class TestDecodeTinyLinkPageId:
    """Test cases for decode_tiny_link_page_id function."""

    @pytest.mark.parametrize(
        ("identifier", "expected"),
        [
            ("AQ", 1),
            ("Fc1bBw", 123456789),
            ("6hawTAI", 9876543210),
            # Cloud page ids are around 12 digits
            ("FBqZvhw", 123456789012),
            # 11 characters is the longest identifier (no trailing "A" to strip)
            ("---------38", 9223372036854775807),
            # "-" and "_" stand in for the URL-unsafe base64 "/" and "+"
            ("-_", 57599),
        ],
    )
    def test_decodes_known_identifiers(self, identifier: str, expected: int) -> None:
        assert decode_tiny_link_page_id(identifier) == expected

    @pytest.mark.parametrize(
        "identifier",
        [
            "",
            "not-a-tiny-link-identifier",
            "Fc1b!w",
            # decodes to -1: a page id must be positive
            "----------8",
        ],
    )
    def test_rejects_invalid_identifiers(self, identifier: str) -> None:
        assert decode_tiny_link_page_id(identifier) is None


class TestParseConfluencePath:
    """Test cases for parse_confluence_path function."""

    @pytest.mark.parametrize(("url", "expected"), _PARSE_CONFLUENCE_PATH_CASES)
    def test_parse_confluence_path(self, url: str, expected: ConfluenceRef | None) -> None:
        path = urllib.parse.urlparse(url).path if "://" in url else url
        result = parse_confluence_path(path)
        if expected is None:
            assert result is None
        else:
            assert result is not None
            assert result.model_dump() == expected.model_dump()


class TestResponseHook:
    """Test cases for response_hook function."""

    def test_successful_response(self, caplog: pytest.LogCaptureFixture) -> None:
        """Test that successful responses don't log warnings."""
        response = MagicMock(spec=requests.Response)
        response.ok = True
        response.status_code = 200

        result = response_hook(response)

        assert result == response
        assert len(caplog.records) == 0

    def test_failed_response(self, caplog: pytest.LogCaptureFixture) -> None:
        """Test that failed responses log warnings."""
        response = MagicMock(spec=requests.Response)
        response.ok = False
        response.status_code = 404
        response.url = "https://test.atlassian.net/api/test"
        response.headers = {"Content-Type": "application/json"}

        result = response_hook(response)

        assert result == response
        assert len(caplog.records) == 1
        log_record = caplog.records[0]
        expected_msg = "Request to https://test.atlassian.net/api/test failed with status 404"
        assert expected_msg in log_record.message
        assert "Response headers: {'Content-Type': 'application/json'}" in log_record.message


class TestApiClientFactory:
    """Test cases for ApiClientFactory class."""

    def test_init(self) -> None:
        """Test ApiClientFactory initialization stores an AtlassianSdkConnectionConfig."""
        config = AtlassianSdkConnectionConfig()
        factory = ApiClientFactory(config)
        assert factory.connection_config == config
        assert isinstance(factory.connection_config, AtlassianSdkConnectionConfig)

    @patch("confluence_markdown_exporter.api_clients.ConfluenceApiSdk")
    def test_create_confluence_success(
        self, mock_confluence_sdk: MagicMock, sample_api_details: ApiDetails
    ) -> None:
        """Test successful Confluence client creation."""
        mock_instance = MagicMock()
        mock_instance.get_all_spaces.return_value = [{"key": "TEST"}]
        mock_confluence_sdk.return_value = mock_instance

        sdk_config = AtlassianSdkConnectionConfig()
        factory = ApiClientFactory(sdk_config)

        result = factory.create_confluence(SAMPLE_CONFLUENCE_URL, sample_api_details)

        assert result == mock_instance
        mock_confluence_sdk.assert_called_once_with(
            url=SAMPLE_CONFLUENCE_URL,
            username=sample_api_details.username.get_secret_value(),
            password=sample_api_details.api_token.get_secret_value(),
            token=sample_api_details.pat.get_secret_value(),
            **sdk_config.model_dump(),
        )
        mock_instance.get_all_spaces.assert_called_once_with(limit=1)

    @pytest.mark.parametrize(
        ("verify_ssl", "expected"), [(True, "/etc/ssl/internal-ca.pem"), (False, False)]
    )
    @patch("confluence_markdown_exporter.api_clients.ConfluenceApiSdk")
    def test_ca_bundle_is_passed_as_verify(
        self,
        mock_confluence_sdk: MagicMock,
        sample_api_details: ApiDetails,
        verify_ssl: bool,
        expected: object,
    ) -> None:
        config = ConnectionConfig(verify_ssl=verify_ssl, ca_bundle="/etc/ssl/internal-ca.pem")
        ApiClientFactory(config).create_confluence(SAMPLE_CONFLUENCE_URL, sample_api_details)
        assert mock_confluence_sdk.call_args.kwargs["verify_ssl"] == expected
        assert "ca_bundle" not in mock_confluence_sdk.call_args.kwargs

    @patch("confluence_markdown_exporter.api_clients.ConfluenceApiSdk")
    def test_create_confluence_fails_when_answered_as_anonymous(
        self, mock_confluence_sdk: MagicMock, sample_api_details: ApiDetails
    ) -> None:
        """An invalid token that Server/DC silently treats as anonymous is an error."""
        mock_instance = MagicMock()
        mock_instance.get.return_value = {"type": "anonymous"}
        mock_confluence_sdk.return_value = mock_instance

        factory = ApiClientFactory(AtlassianSdkConnectionConfig())

        with pytest.raises(ConnectionError, match="anonymous user"):
            factory.create_confluence(SAMPLE_CONFLUENCE_URL, sample_api_details)
        mock_instance.get.assert_called_once_with("rest/api/user/current")

    @patch("confluence_markdown_exporter.api_clients.ConfluenceApiSdk")
    def test_create_confluence_accepts_known_user(
        self, mock_confluence_sdk: MagicMock, sample_api_details: ApiDetails
    ) -> None:
        mock_instance = MagicMock()
        mock_instance.get.return_value = {"type": "known", "username": "me"}
        mock_confluence_sdk.return_value = mock_instance

        factory = ApiClientFactory(AtlassianSdkConnectionConfig())

        assert factory.create_confluence(SAMPLE_CONFLUENCE_URL, sample_api_details) is mock_instance

    @patch("confluence_markdown_exporter.api_clients.ConfluenceApiSdk")
    def test_create_confluence_skips_user_check_without_credentials(
        self, mock_confluence_sdk: MagicMock
    ) -> None:
        mock_instance = MagicMock()
        mock_instance.get.return_value = {"type": "anonymous"}
        mock_confluence_sdk.return_value = mock_instance

        factory = ApiClientFactory(AtlassianSdkConnectionConfig())

        assert factory.create_confluence(SAMPLE_CONFLUENCE_URL, ApiDetails()) is mock_instance
        mock_instance.get.assert_not_called()

    @patch("confluence_markdown_exporter.api_clients.ConfluenceApiSdk")
    def test_create_confluence_connection_failure(
        self, mock_confluence_sdk: MagicMock, sample_api_details: ApiDetails
    ) -> None:
        """Test Confluence client creation with connection failure."""
        mock_instance = MagicMock()
        mock_instance.get_all_spaces.side_effect = ApiError("Connection failed")
        mock_confluence_sdk.return_value = mock_instance

        factory = ApiClientFactory(AtlassianSdkConnectionConfig())

        with pytest.raises(ConnectionError, match="Confluence connection failed"):
            factory.create_confluence(SAMPLE_CONFLUENCE_URL, sample_api_details)

    @patch("confluence_markdown_exporter.api_clients.requests.Session")
    @patch("confluence_markdown_exporter.api_clients.ConfluenceApiSdk")
    def test_create_confluence_with_session_cookies_success(
        self, mock_confluence_sdk: MagicMock, mock_session_class: MagicMock
    ) -> None:
        """Test successful Confluence client creation using session cookies."""
        mock_instance = MagicMock()
        mock_instance.get_all_spaces.return_value = [{"key": "TEST"}]
        mock_confluence_sdk.return_value = mock_instance

        mock_session = MagicMock()
        mock_session_class.return_value = mock_session

        sdk_config = AtlassianSdkConnectionConfig()
        factory = ApiClientFactory(sdk_config)

        auth_details = ApiDetails(session_cookies=SecretStr("sid=12345; foo=bar"))

        result = factory.create_confluence(SAMPLE_CONFLUENCE_URL, auth_details)

        assert result == mock_instance
        mock_session.cookies.update.assert_called_once_with({"sid": "12345", "foo": "bar"})
        mock_confluence_sdk.assert_called_once_with(
            url=SAMPLE_CONFLUENCE_URL,
            session=mock_session,
            **sdk_config.model_dump(),
        )

    @patch("confluence_markdown_exporter.api_clients.JiraApiSdk")
    def test_create_jira_success(
        self, mock_jira_sdk: MagicMock, sample_api_details: ApiDetails
    ) -> None:
        """Test successful Jira client creation."""
        mock_instance = MagicMock()
        mock_instance.get_all_projects.return_value = [{"key": "TEST"}]
        mock_jira_sdk.return_value = mock_instance

        sdk_config = AtlassianSdkConnectionConfig()
        factory = ApiClientFactory(sdk_config)

        result = factory.create_jira(SAMPLE_CONFLUENCE_URL, sample_api_details)

        assert result == mock_instance
        mock_jira_sdk.assert_called_once_with(
            url=SAMPLE_CONFLUENCE_URL,
            username=sample_api_details.username.get_secret_value(),
            password=sample_api_details.api_token.get_secret_value(),
            token=sample_api_details.pat.get_secret_value(),
            **sdk_config.model_dump(),
        )
        mock_instance.get_all_projects.assert_called_once()

    @patch("confluence_markdown_exporter.api_clients.JiraApiSdk")
    def test_create_jira_connection_failure(
        self, mock_jira_sdk: MagicMock, sample_api_details: ApiDetails
    ) -> None:
        """Test Jira client creation with connection failure."""
        mock_instance = MagicMock()
        mock_instance.get_all_projects.side_effect = ApiError("Connection failed")
        mock_jira_sdk.return_value = mock_instance

        factory = ApiClientFactory(AtlassianSdkConnectionConfig())

        with pytest.raises(ConnectionError, match="Jira connection failed"):
            factory.create_jira(SAMPLE_CONFLUENCE_URL, sample_api_details)


class TestSdkUrl:
    """Test cases for the gateway selection of the SDK URL helpers."""

    BASE_URL = "https://example.atlassian.net"

    def test_gateway_used_with_cloud_id(self) -> None:
        auth = ApiDetails(cloud_id="abc-123")
        assert (
            _get_confluence_sdk_url(self.BASE_URL, auth)
            == "https://api.atlassian.com/ex/confluence/abc-123"
        )
        assert _get_jira_sdk_url(self.BASE_URL, auth) == "https://api.atlassian.com/ex/jira/abc-123"

    def test_confluence_gateway_skipped_for_session_cookies(self) -> None:
        auth = ApiDetails(cloud_id="abc-123", session_cookies=SecretStr("a=b; c=d"))
        assert _get_confluence_sdk_url(self.BASE_URL, auth) == self.BASE_URL

    def test_jira_gateway_kept_with_session_cookies(self) -> None:
        """The Jira client does not use session cookies, so they do not affect routing."""
        auth = ApiDetails(cloud_id="abc-123", session_cookies=SecretStr("a=b; c=d"))
        assert _get_jira_sdk_url(self.BASE_URL, auth) == "https://api.atlassian.com/ex/jira/abc-123"


class TestGetConfluenceInstance:
    """Test cases for get_confluence_instance function."""

    @patch("confluence_markdown_exporter.api_clients._confluence_clients", {})
    @patch("confluence_markdown_exporter.api_clients.get_settings")
    @patch("confluence_markdown_exporter.api_clients.ApiClientFactory")
    def test_successful_connection(
        self,
        mock_factory_class: MagicMock,
        mock_get_settings: MagicMock,
        sample_config_model: ConfigModel,
    ) -> None:
        """Test successful Confluence instance creation."""
        mock_get_settings.return_value = sample_config_model
        mock_factory = MagicMock()
        mock_confluence = MagicMock()
        mock_factory.create_confluence.return_value = mock_confluence
        mock_factory_class.return_value = mock_factory

        result = get_confluence_instance(SAMPLE_CONFLUENCE_URL)

        assert result == mock_confluence
        mock_factory_class.assert_called_once_with(sample_config_model.connection_config)
        mock_factory.create_confluence.assert_called_once_with(
            SAMPLE_CONFLUENCE_URL,
            sample_config_model.auth.get_instance(SAMPLE_CONFLUENCE_URL),
        )

    @patch("confluence_markdown_exporter.api_clients._confluence_clients", {})
    @patch("confluence_markdown_exporter.api_clients.get_settings")
    @patch("confluence_markdown_exporter.api_clients.ApiClientFactory")
    def test_connection_failure_raises(
        self,
        mock_factory_class: MagicMock,
        mock_get_settings: MagicMock,
        sample_config_model: ConfigModel,
    ) -> None:
        """Test that a Confluence connection failure raises AuthNotConfiguredError."""
        mock_get_settings.return_value = sample_config_model

        mock_factory = MagicMock()
        mock_factory.create_confluence.side_effect = ConnectionError("Connection failed")
        mock_factory_class.return_value = mock_factory

        with pytest.raises(AuthNotConfiguredError) as exc_info:
            get_confluence_instance(SAMPLE_CONFLUENCE_URL)

        assert exc_info.value.url == SAMPLE_CONFLUENCE_URL
        assert exc_info.value.service == "Confluence"
        assert mock_factory.create_confluence.call_count == 1


class TestAuthConfigContextPath:
    """Test auth lookup for instances deployed under a context path (e.g. /confluence)."""

    def _make_config(self, key: str) -> AuthConfig:
        details = ApiDetails(username=SecretStr("user"), api_token=SecretStr("token"))
        return AuthConfig(confluence={key: details})

    @pytest.mark.parametrize(
        ("stored_key", "lookup_url"),
        [
            # Auth stored without context path, URL includes context path
            ("https://host.example.com", "https://host.example.com/confluence"),
            ("https://host.example.com", "https://host.example.com/confluence/spaces/KEY"),
            ("https://host.example.com", "https://host.example.com/confluence/display/KEY/Title"),
            # Auth stored with context path, URL includes context path
            ("https://host.example.com/confluence", "https://host.example.com/confluence"),
            (
                "https://host.example.com/confluence",
                "https://host.example.com/confluence/spaces/KEY/pages/123",
            ),
            # Non-standard port
            ("https://host.example.com:8443", "https://host.example.com:8443/confluence"),
        ],
    )
    def test_get_instance_matches_context_path_url(
        self, stored_key: str, lookup_url: str
    ) -> None:
        config = self._make_config(stored_key)
        assert config.get_instance(lookup_url) is not None

    @pytest.mark.parametrize(
        ("stored_key", "lookup_url"),
        [
            # Different host — must not match
            ("https://other.example.com", "https://host.example.com/confluence"),
            # Different port — must not match
            ("https://host.example.com:8080", "https://host.example.com:9090/confluence"),
            (
                "https://host.example.com/confluence",
                "https://host.example.com/confluence-test/spaces/KEY",
            ),
            # Gateway URL — must not match by host fallback
            (
                "https://api.atlassian.com/ex/confluence/CLOUD1",
                "https://api.atlassian.com/ex/confluence/CLOUD2/wiki/spaces/KEY",
            ),
        ],
    )
    def test_get_instance_no_false_match(self, stored_key: str, lookup_url: str) -> None:
        config = self._make_config(stored_key)
        assert config.get_instance(lookup_url) is None
