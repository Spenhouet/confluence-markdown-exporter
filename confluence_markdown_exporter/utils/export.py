import json
import logging
import re
from pathlib import Path

from confluence_markdown_exporter.utils.app_data_store import get_settings

logger = logging.getLogger(__name__)

settings = get_settings()
export_options = settings.export


def parse_encode_setting(encode_setting: str) -> dict[str, str]:
    """Parse encoding setting containing character mapping.

    Args:
        encode_setting: JSON object content without braces
            '"char1":"replacement1","char2":"replacement2"'

    Returns:
        Dictionary mapping characters to their replacements

    Examples:
        "" -> {}
        '" ":"%2D","-":"%2D"' -> {" ": "%2D", "-": "%2D"}
        '" ":"dash","-":"%2D"' -> {" ": "dash", "-": "%2D"}
        '"=":" equals "' -> {"=": " equals "}

    Note:
        Uses JSON format for mapping to handle all characters unambiguously.
        Curly braces are added automatically before parsing.
    """
    if not encode_setting:
        return {}

    # Add curly braces to make it valid JSON
    json_str = f"{{{encode_setting}}}"

    # Use JSON parsing for robust and unambiguous parsing
    try:
        mapping = json.loads(json_str)
        if isinstance(mapping, dict):
            return mapping
    except (json.JSONDecodeError, TypeError):
        # Fallback: if parsing fails, return empty mapping
        pass

    return {}


def save_file(file_path: Path, content: str | bytes) -> None:
    """Save content to a file, creating parent directories as needed."""
    file_path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
        with file_path.open("wb") as file:
            file.write(content)
    elif isinstance(content, str):
        with file_path.open("w", encoding="utf-8") as file:
            file.write(content)
    else:
        msg = "Content must be either a string or bytes."
        raise TypeError(msg)
    logger.debug("Saved file %s (%d bytes)", file_path, len(content))


def sanitize_filename(filename: str) -> str:
    """Sanitize a filename for cross-platform compatibility.

    Replaces characters based on encoding mapping,
    trims trailing spaces and dots, and prevents reserved names.

    Args:
        filename: The original filename.

    Returns:
        A sanitized filename string.
    """
    sanitized = filename

    # Strip control characters (ASCII 0x00-0x1F, 0x7F) invalid on Windows/Linux
    sanitized = re.sub(r"[\x00-\x1f\x7f]", "", sanitized)

    if export_options.filename_encoding:
        encode_map = parse_encode_setting(export_options.filename_encoding)

        # Create pattern from all characters that have mappings
        if encode_map:
            chars_to_encode = "".join(encode_map.keys())
            encode_re = escape_character_class(chars_to_encode)
            encode_pattern = re.compile(f"[{encode_re}]")

            def map_char(m: re.Match[str]) -> str:
                char = m.group(0)
                return encode_map[char]

            sanitized = re.sub(encode_pattern, map_char, sanitized)

    if export_options.filename_lowercase:
        sanitized = sanitized.lower()

    # Limit length to the specified number of characters before the
    # trailing-character and reserved-name checks below, so truncating a
    # long name cannot reintroduce a trailing space/dot or a reserved
    # Windows name (e.g. "CONSOLE" truncated to "CON").
    limit = export_options.filename_length
    sanitized = sanitized[:limit]

    # Trim spaces and dots from the end
    sanitized = sanitized.rstrip(" .")

    # Reserved Windows names (case-insensitive). Windows reserves the
    # segment before the first dot, with any extension, so the escape
    # underscore belongs right after that segment ("CON_.txt", not
    # "CON.txt_").
    reserved = {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }

    first, dot, rest = sanitized.partition(".")
    if first.upper() in reserved:
        if len(first) >= limit:
            # No room for the full name plus "_": shorten the name itself
            # rather than exceeding the limit or staying reserved.
            sanitized = f"{first[: limit - 1]}_" if limit > 1 else sanitized[:limit]
        else:
            sanitized = f"{first}_{dot}{rest}"[:limit].rstrip(" .")

    return sanitized


def encode_link_path(path: str) -> str:
    """Percent-encode the characters of a file path that break a Markdown link.

    A space ends the link destination, ``#`` and ``?`` start a fragment or query, and
    ``%`` starts an escape sequence, so a link to ``C# 100%.md`` would not find the file.
    Other characters, such as non-ASCII letters, are kept readable.
    """
    # "%" goes first, so that the escapes added after it are not escaped again.
    path = path.replace("%", "%25")
    return path.replace(" ", "%20").replace("#", "%23").replace("?", "%3F")


def sanitize_key(s: str, connector: str = "_") -> str:
    """Convert an input string to a valid Python/YAML-compatible key.

    - Lowercase the string.
    - Replace non-alphanumeric characters with underscores.
    - Collapse multiple underscores into one.
    - Trim leading/trailing underscores.
    - Prefix with 'key_' if the first character is not a letter or underscore.
    """
    s = s.lower()
    s = re.sub(f"[^a-z0-9{connector}]", connector, s)
    s = re.sub(f"{connector}+", connector, s)
    s = s.strip(connector)
    if not re.match(r"^[a-z]", s):
        s = f"key{connector}{s}"
    return s


def github_heading_slug(text: str) -> str:
    """Generate a GitHub-compatible heading anchor slug.

    Matches the github-slugger algorithm used by GitHub to render heading anchors,
    so that generated TOC links resolve correctly in GitHub-rendered Markdown.
    """
    text = text.lower().strip()
    text = re.sub(r"[^\w\s-]", "", text)  # drop punctuation; keep letters, digits, spaces, hyphens
    text = re.sub(r"[\s_]+", "-", text)   # whitespace/underscores → hyphens
    return re.sub(r"-{2,}", "-", text)    # collapse runs of hyphens (e.g. "- word" → "-word")


def escape_character_class(s: str) -> str:
    """Escape characters for use in a regex character class.

    Args:
        s: The string containing characters to escape.

    Returns:
        The input string with special regex character class characters escaped.
    """
    # Escape backslash first, then other special characters for character classes
    return s.replace("\\", r"\\").replace("-", r"\-").replace("]", r"\]").replace("^", r"\^")
