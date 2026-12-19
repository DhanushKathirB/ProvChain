"""Ordered, configurable entity abstraction rules per OS family (Section 8.1).

Maps raw node instances to stable behavioural labels so mined motifs generalise
across PIDs, ephemeral ports, and temporary filenames:
  - Process: ``proc:<normalized_basename>`` or ``proc:UNK``
  - File: ``file:<path_class>`` (temp/home collapse, first two directory components,
    extension class, UUID/hex/digits/PID-like tokens replaced with ``*``) or ``file:UNK``
  - Netflow: ``net:<port_bucket>:<address_class>`` (raw IPs never appear in labels)
"""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Callable
from dataclasses import dataclass

from provchain.data.schema import OSFamily

_NULL_TOKENS = frozenset({"", "none", "na", "null", "n/a", "<unknown>", "unknown"})

_UUID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)
_HEX_RE = re.compile(r"^(?:0x)?[0-9a-fA-F]{8,}$")
_DIGITS_RE = re.compile(r"^\d+$")
_PID_LIKE_RE = re.compile(r"^(?:pid|tid|fd|pts)[-_]?\d+$", re.IGNORECASE)
_EXT_RE = re.compile(r"\.([A-Za-z][A-Za-z0-9]{0,7})$")


@dataclass(frozen=True)
class AbstractionRule:
    """One named, ordered abstraction rule evaluated sequentially."""

    name: str
    description: str
    matcher: Callable[[str], str | None]


@dataclass(frozen=True)
class OSAbstractionProfile:
    """Per-OS-family prefixes and ordered rule configuration."""

    os_family: OSFamily
    temp_prefixes: tuple[str, ...]
    home_prefixes: tuple[str, ...]
    path_separator: str


OS_PROFILES: dict[OSFamily, OSAbstractionProfile] = {
    "freebsd": OSAbstractionProfile(
        os_family="freebsd",
        temp_prefixes=("/tmp", "/var/tmp", "/usr/tmp"),
        home_prefixes=("/home/", "/root", "/usr/home/"),
        path_separator="/",
    ),
    "linux": OSAbstractionProfile(
        os_family="linux",
        temp_prefixes=("/tmp", "/var/tmp", "/dev/shm"),
        home_prefixes=("/home/", "/root"),
        path_separator="/",
    ),
    "android": OSAbstractionProfile(
        os_family="android",
        temp_prefixes=("/data/local/tmp", "/cache", "/tmp"),
        home_prefixes=("/data/data/", "/data/user/", "/sdcard/", "/storage/emulated/"),
        path_separator="/",
    ),
    "windows": OSAbstractionProfile(
        os_family="windows",
        temp_prefixes=("/windows/temp", "/temp", "/appdata/local/temp"),
        home_prefixes=("/users/", "/documents and settings/"),
        path_separator="\\",
    ),
}


def _is_null_value(value: str | None) -> bool:
    if value is None:
        return True
    return value.strip().lower() in _NULL_TOKENS


def _normalize_slashes(path: str, os_family: OSFamily) -> str:
    text = path.strip()
    if os_family == "windows":
        text = text.replace("\\", "/")
        # Strip drive prefix such as C:/ -> / for uniform component splitting.
        if len(text) >= 2 and text[1] == ":" and text[0].isalpha():
            text = text[2:]
    text = re.sub(r"/+", "/", text)
    return text


def _normalize_segment(segment: str) -> str:
    """Replace UUIDs, long hex strings, pure digits, and PID-like tokens with ``*``."""
    stripped = segment.strip()
    if not stripped:
        return ""
    if _UUID_RE.match(stripped) or _DIGITS_RE.match(stripped) or _PID_LIKE_RE.match(stripped):
        return "*"
    # Long hex tokens: require >= 8 chars with at least one hex letter or >= 16 digits.
    if _HEX_RE.match(stripped) and (
        any(ch in "abcdefABCDEF" for ch in stripped) or len(stripped) >= 16
    ):
        return "*"
    return stripped.lower()


def _extract_extension_class(filename: str) -> str:
    """Extract normalized extension class from a basename, ignoring numeric suffixes."""
    cleaned = filename.strip()
    if not cleaned:
        return ""
    # Strip trailing version digits on shared libraries such as libc.so.7 -> libc.so.
    so_match = re.search(r"(\.so)(?:\.\d+)+$", cleaned, flags=re.IGNORECASE)
    if so_match is not None:
        return ".so"
    ext_match = _EXT_RE.search(cleaned)
    if ext_match is None:
        return ""
    return f".{ext_match.group(1).lower()}"


def _matches_prefix(normalized_lower: str, prefix: str) -> bool:
    p = prefix.rstrip("/")
    return normalized_lower == p or normalized_lower.startswith(p + "/")


def build_file_rules(os_family: OSFamily) -> tuple[AbstractionRule, ...]:
    """Build the ordered rule list for file path abstraction on ``os_family``.

    Order matters: null check -> temp tree collapse -> home tree collapse ->
    general first-two-directory + extension rule.
    """
    profile = OS_PROFILES[os_family]

    def _null_rule(raw: str) -> str | None:
        return "file:UNK" if _is_null_value(raw) else None

    def _temp_rule(raw: str) -> str | None:
        norm = _normalize_slashes(raw, os_family)
        low = norm.lower()
        for prefix in profile.temp_prefixes:
            if _matches_prefix(low, prefix):
                ext = _extract_extension_class(norm.rsplit("/", 1)[-1])
                return f"file:TMP{ext}"
        # Handle Windows user temp trees like /users/alice/appdata/local/temp/...
        if os_family == "windows" and "/appdata/local/temp" in low:
            ext = _extract_extension_class(norm.rsplit("/", 1)[-1])
            return f"file:TMP{ext}"
        return None

    def _home_rule(raw: str) -> str | None:
        norm = _normalize_slashes(raw, os_family)
        low = norm.lower()
        for prefix in profile.home_prefixes:
            if _matches_prefix(low, prefix):
                ext = _extract_extension_class(norm.rsplit("/", 1)[-1])
                return f"file:HOME{ext}"
        return None

    def _path_class_rule(raw: str) -> str | None:
        norm = _normalize_slashes(raw, os_family)
        is_abs = norm.startswith("/")
        parts = [seg for seg in norm.split("/") if seg]
        if not parts:
            return "file:UNK"

        if len(parts) == 1:
            token = _normalize_segment(parts[0])
            ext = _extract_extension_class(parts[0])
            if token == "*":
                return f"file:/*{ext}" if is_abs else f"file:*{ext}"
            stem = f"/{token}" if is_abs else token
            return f"file:{stem}"

        dirs = parts[:-1]
        leaf = parts[-1]
        kept_dirs = [_normalize_segment(seg) for seg in dirs[:2]]
        ext = _extract_extension_class(leaf)
        prefix = "/" if is_abs else ""
        dir_str = "/".join(kept_dirs)
        return f"file:{prefix}{dir_str}/*{ext}"

    return (
        AbstractionRule(
            name="null_or_empty",
            description="Map missing or sentinel null file paths to file:UNK.",
            matcher=_null_rule,
        ),
        AbstractionRule(
            name="temp_tree",
            description=f"Collapse OS temporary directories ({profile.temp_prefixes}) to TMP.",
            matcher=_temp_rule,
        ),
        AbstractionRule(
            name="home_tree",
            description=f"Collapse OS home/user trees ({profile.home_prefixes}) to HOME.",
            matcher=_home_rule,
        ),
        AbstractionRule(
            name="dir2_plus_ext",
            description="Keep first two normalized directory components plus extension class.",
            matcher=_path_class_rule,
        ),
    )


_FILE_RULES_CACHE: dict[OSFamily, tuple[AbstractionRule, ...]] = {
    os_name: build_file_rules(os_name) for os_name in OS_PROFILES
}


def abstract_process(
    path_name: str | None,
    *,
    cmdline: str | None = None,
    os_family: OSFamily = "linux",
) -> str:
    """Abstract a process node to ``proc:<executable_basename>`` or ``proc:UNK``.

    Falls back to the first whitespace-delimited token of ``cmdline`` when ``path_name``
    is missing/null (required for datasets such as ``CADETS_E3`` where ``subject.path``
    is null for all rows while ``subject.cmd`` holds the executable name; see ADR-006).

    Args:
        path_name: Raw executable path or name from ``subject_node_table``.
        cmdline: Optional command-line string used only when ``path_name`` is missing.
        os_family: OS family governing path separator normalization.

    Returns:
        Stable process label string.

    Complexity:
        O(L) in the length L of ``path_name`` (or ``cmdline``).
    """
    source = path_name
    if source is None or _is_null_value(source):
        if cmdline is None or _is_null_value(cmdline):
            return "proc:UNK"
        stripped_cmd = cmdline.strip()
        # Extract argv[0] without executing shell parsing.
        if stripped_cmd.startswith(('"', "'")):
            quote = stripped_cmd[0]
            end = stripped_cmd.find(quote, 1)
            source = stripped_cmd[1:end] if end > 1 else stripped_cmd[1:]
        else:
            source = stripped_cmd.split(None, 1)[0]
    norm = _normalize_slashes(source, os_family).rstrip("/")
    if not norm:
        return "proc:UNK"
    basename = norm.rsplit("/", 1)[-1].strip().lower()
    if _is_null_value(basename):
        return "proc:UNK"
    return f"proc:{basename}"


def abstract_file(path_name: str | None, *, os_family: OSFamily = "linux") -> str:
    """Abstract a file path using the ordered rule list for ``os_family``.

    Args:
        path_name: Raw file path from ``file_node_table``.
        os_family: Target OS family rule profile.

    Returns:
        Stable file path class label (or ``file:UNK``).

    Complexity:
        O(L) in the length L of ``path_name``.
    """
    if path_name is None:
        return "file:UNK"
    for rule in _FILE_RULES_CACHE[os_family]:
        result = rule.matcher(path_name)
        if result is not None:
            return result
    return "file:UNK"


def classify_ip_address(raw_ip: str | None) -> str:
    """Classify an IP address into ``loopback``, ``private``, ``public``, or ``unknown``.

    Raw IP literals are never returned or included in labels.
    """
    if raw_ip is None or _is_null_value(raw_ip):
        return "unknown"
    text = raw_ip.strip()
    if text in {"0.0.0.0", "::", "*"}:
        return "unknown"
    # Strip IPv6 zone identifier if present.
    if "%" in text:
        text = text.split("%", 1)[0]
    try:
        addr = ipaddress.ip_address(text)
    except ValueError:
        return "unknown"
    if addr.is_unspecified:
        return "unknown"
    if addr.is_loopback:
        return "loopback"
    if addr.is_private or addr.is_link_local or addr.is_multicast:
        return "private"
    if addr.is_global:
        return "public"
    return "unknown"


def bucket_port(raw_port: str | int | None) -> str:
    """Keep IANA well-known ports (1-1023) verbatim and collapse others to ``EPH``."""
    if raw_port is None:
        return "EPH"
    if isinstance(raw_port, int):
        port_num = raw_port
    else:
        text = raw_port.strip()
        if _is_null_value(text):
            return "EPH"
        try:
            port_num = int(text)
        except ValueError:
            return "EPH"
    if 1 <= port_num <= 1023:
        return str(port_num)
    return "EPH"


def abstract_netflow(
    remote_ip: str | None,
    remote_port: str | int | None,
) -> str:
    """Abstract a netflow node to ``net:<port_bucket>:<address_class>`` or ``net:UNK``.

    Args:
        remote_ip: Remote IP address string (display only; never embedded in label).
        remote_port: Remote port integer or numeric string.

    Returns:
        Stable netflow behavioural label.

    Complexity:
        O(1) time and space.
    """
    port_missing = remote_port is None or (
        isinstance(remote_port, str) and _is_null_value(remote_port)
    )
    ip_missing = remote_ip is None or _is_null_value(remote_ip)
    if ip_missing and port_missing:
        return "net:UNK"

    addr_class = classify_ip_address(remote_ip)
    port_label = bucket_port(remote_port)
    if addr_class == "unknown" and port_label == "EPH" and (ip_missing or remote_ip == "0.0.0.0"):
        return "net:UNK"
    return f"net:{port_label}:{addr_class}"


def is_unk_label(label: str) -> bool:
    """Return True if an abstract label represents an unresolved/unknown entity."""
    return label.endswith(":UNK") or label.startswith("UNK:")
