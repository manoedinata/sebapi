"""SEB configuration file handling: parsing, serialisation and key derivation.

This module is a faithful Python port of two files from the shipped Linux
client, so that values produced here match the running app byte-for-byte:

  * ``seb-linux/src/configParser.js``  — block layout / plist parsing
  * ``seb-linux/src/crypto.js``        — Config Key (CK) and Browser Exam Key (BEK)
  * ``seb-linux/src/session.js``       — canonical config XML + header hashes

Formats handled
---------------
``xml``     plain XML plist (e.g. the repo's ``config.seb`` / ``example.seb``).
``xml.gz``  a gzipped XML plist.
``binary``  SEB block format ``gzip( b"plnd" + gzip(xml) )``.

Encrypted blocks (``pswd`` / ``pwcc`` / ``pkhs`` / ``phsk``) are recognised and
rejected with a clear error, matching the Linux client's current support.
"""

from __future__ import annotations

import base64
import functools
import gzip
import hashlib
import hmac
import plistlib
import re
import zlib
from pathlib import Path

from .exceptions import SebConfigError

# Canonical 4-character SEB binary block prefixes. See configParser.js.
BLOCK_PREFIX = {
    "Password": "pswd",
    "PasswordConfigureClient": "pwcc",
    "PlainData": "plnd",
    "PublicKey": "pkhs",
    "PublicKeySymmetric": "phsk",
}
ALL_BLOCK_PREFIXES = frozenset(BLOCK_PREFIX.values())
ENCRYPTED_BLOCK_PREFIXES = frozenset({"pswd", "pwcc", "pkhs", "phsk"})

DOCTYPE = (
    '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
    '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">'
)


# --------------------------------------------------------------------------- #
# Parsing
# --------------------------------------------------------------------------- #

def _is_gzip(buf: bytes) -> bool:
    return len(buf) >= 2 and buf[0] == 0x1F and buf[1] == 0x8B


def _gunzip(buf: bytes) -> bytes:
    return zlib.decompress(buf, 16 + zlib.MAX_WBITS)


def _find_plist_start(buf: bytes) -> int:
    s = buf.decode("utf-8", "replace")
    idx = s.find("<plist")
    if idx != -1:
        return idx
    return s.find("<?xml")


def load_config(data: bytes) -> tuple[dict, str]:
    """Parse *data* and return ``(settings_dict, format)``.

    ``format`` is one of ``"xml"``, ``"xml.gz"`` or ``"binary"``.
    """
    if not data:
        raise SebConfigError("Empty configuration buffer")

    # Peek at the uncompressed head so a .seb that was saved as raw XML and then
    # gzipped on disk is still routed through the XML parser.
    gzipped = _is_gzip(data)
    if gzipped:
        try:
            head = _gunzip(data)[:16]
        except Exception as exc:  # noqa: BLE001 - surface a clean error
            raise SebConfigError(f"Invalid gzip stream: {exc}") from exc
    else:
        head = data[:16]
    stripped = head.decode("utf-8", "replace").lstrip()

    if stripped.startswith("<?xml") or stripped.startswith("<plist"):
        xml = _gunzip(data) if gzipped else data
        return _parse_xml(xml), ("xml.gz" if gzipped else "xml")

    working = _gunzip(data) if gzipped else data
    if len(working) < 4:
        raise SebConfigError("Buffer too short to be an SEB block")

    prefix = working[:4].decode("ascii", "replace")
    if prefix in ENCRYPTED_BLOCK_PREFIXES:
        raise SebConfigError(
            f"Configuration uses an encrypted block ('{prefix}'); the Linux client "
            "does not support password / public-key encrypted .seb payloads yet."
        )
    if prefix not in ALL_BLOCK_PREFIXES:
        # Unknown prefix after gunzip: treat the whole buffer as XML.
        return _parse_xml(working), "xml"

    inner = working[4:]
    if _is_gzip(inner):
        try:
            inner = _gunzip(inner)
        except Exception as exc:  # noqa: BLE001
            raise SebConfigError(f"Invalid inner gzip stream: {exc}") from exc

    start = _find_plist_start(inner)
    if start == -1:
        raise SebConfigError("SEB block payload does not contain a plist")
    return _parse_xml(inner[start:]), "binary"


def _parse_xml(buf: bytes) -> dict:
    try:
        result = plistlib.loads(buf)
    except Exception as exc:  # noqa: BLE001
        raise SebConfigError(f"Failed to parse XML plist: {exc}") from exc
    if not isinstance(result, dict):
        raise SebConfigError("Configuration root is not a dictionary")
    return result


def load_config_file(path: str | Path) -> tuple[dict, str]:
    p = Path(path).expanduser()
    if not p.is_file():
        raise SebConfigError(f"Config file not found: {p}")
    return load_config(p.read_bytes())


# --------------------------------------------------------------------------- #
# Serialisation
# --------------------------------------------------------------------------- #

def _escape_xml(s: str) -> str:
    return (
        str(s)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("'", "&apos;")
    )


def _encode_value(value, lines: list[str], indent: int) -> None:
    prefix = "  " * indent
    if value is None:
        lines.append(prefix + "<string></string>")
    elif isinstance(value, bool):
        lines.append(prefix + ("<true/>" if value else "<false/>"))
    elif isinstance(value, int) or (isinstance(value, float) and float(value).is_integer()):
        lines.append(prefix + f"<integer>{int(value)}</integer>")
    elif isinstance(value, float):
        lines.append(prefix + f"<real>{value}</real>")
    elif isinstance(value, str):
        lines.append(prefix + "<string>" + _escape_xml(value) + "</string>")
    elif isinstance(value, (bytes, bytearray)):
        lines.append(prefix + "<data>" + base64.b64encode(bytes(value)).decode("ascii") + "</data>")
    elif isinstance(value, (list, tuple)):
        lines.append(prefix + "<array>")
        for item in value:
            _encode_value(item, lines, indent + 1)
        lines.append(prefix + "</array>")
    elif isinstance(value, dict):
        lines.append(prefix + "<dict>")
        _encode_dict(value, lines, indent + 1)
        lines.append(prefix + "</dict>")
    else:
        raise SebConfigError(f"Cannot serialise value of type {type(value).__name__}")


def _encode_dict(d: dict, lines: list[str], indent: int) -> None:
    prefix = "  " * indent
    for k, v in d.items():
        lines.append(prefix + "<key>" + _escape_xml(str(k)) + "</key>")
        _encode_value(v, lines, indent)


def to_xml(settings: dict) -> str:
    """Canonical plist XML, matching ``session.js:configToXmlString`` exactly.

    Dict insertion order is preserved; this string is what the Browser Exam Key
    is computed over, so it must not be reformatted.
    """
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        DOCTYPE,
        '<plist version="1.0">',
        "<dict>",
    ]
    _encode_dict(settings, lines, 1)
    lines.append("</dict>")
    lines.append("</plist>")
    return "\n".join(lines)


def to_xml_bytes(settings: dict) -> bytes:
    return to_xml(settings).encode("utf-8")


def to_binary(settings: dict) -> bytes:
    """Canonical binary ``plnd`` block: ``gzip( b"plnd" + gzip(xml) )``.

    gzip members are written with ``mtime=0`` so output is reproducible.
    """
    inner = gzip.compress(to_xml_bytes(settings), mtime=0)
    block = b"plnd" + inner
    return gzip.compress(block, mtime=0)


def serialise(settings: dict, fmt: str = "xml") -> bytes:
    if fmt in ("xml", "plist", "text"):
        return to_xml_bytes(settings)
    if fmt in ("binary", "bin", "plnd", "seb"):
        return to_binary(settings)
    raise SebConfigError(f"Unknown output format: {fmt!r} (use 'xml' or 'binary')")


# --------------------------------------------------------------------------- #
# Key derivation (crypto.js)
# --------------------------------------------------------------------------- #

def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def hmac_sha256_hex(key: bytes, data: bytes) -> str:
    return hmac.new(key, data, hashlib.sha256).hexdigest()


def random_salt_hex(nbytes: int = 32) -> str:
    import os

    return os.urandom(nbytes).hex()


def quit_password_hash(password: str) -> str:
    """SHA-256 hex used for ``hashedQuitPassword`` / ``hashedSettingsPassword``."""
    return sha256_hex(password.encode("utf-8"))


_EXP_RE = re.compile(r"e([+-])0*(\d)")


def _js_number_str(value) -> str:
    """Approximate JavaScript ``String(number)`` for canonical JSON hashing."""
    if isinstance(value, bool):  # guarded by callers, but be safe
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    f = float(value)
    if f != f:
        return "NaN"
    if f == float("inf"):
        return "Infinity"
    if f == float("-inf"):
        return "-Infinity"
    if f.is_integer() and abs(f) < 1e21:
        return str(int(f))
    return _EXP_RE.sub(r"e\1\2", repr(f))


def _locale_cmp(a: str, b: str) -> int:
    """Case-insensitive-first comparison approximating JS ``localeCompare``."""
    al, bl = a.casefold(), b.casefold()
    if al != bl:
        return -1 if al < bl else 1
    if a == b:
        return 0
    return -1 if a < b else 1


_KEY = functools.cmp_to_key(_locale_cmp)


def _to_json_value(v) -> str:
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return _js_number_str(v)
    if isinstance(v, (bytes, bytearray)):
        return '"' + base64.b64encode(bytes(v)).decode("ascii") + '"'
    if isinstance(v, (list, tuple)):
        return "[" + ",".join(_to_json_value(x) for x in v) + "]"
    if isinstance(v, dict):
        return _json_dict(v)
    # Strings are wrapped verbatim, matching crypto.js (no escaping there).
    return '"' + str(v) + '"'


def _json_dict(obj: dict) -> str:
    parts = []
    for k in sorted(obj.keys(), key=_KEY):
        if k == "originatorVersion":
            continue
        v = obj[k]
        if v is None:
            continue
        parts.append('"' + str(k) + '":' + _to_json_value(v))
    return "{" + ",".join(parts) + "}"


def canonical_json(settings: dict) -> str:
    """The canonical JSON string whose SHA-256 is the Config Key."""
    return _json_dict(settings)


def compute_config_key(settings: dict) -> str:
    """Config Key: SHA-256 hex of the canonical settings JSON."""
    return sha256_hex(canonical_json(settings).encode("utf-8"))


def compute_browser_exam_key(settings: dict, salt_hex: str) -> str:
    """Browser Exam Key: HMAC-SHA256(salt, canonical config XML)."""
    xml = to_xml(settings).encode("utf-8")
    return hmac_sha256_hex(bytes.fromhex(salt_hex), xml)


def _strip_fragment(url: str) -> str:
    return re.sub(r"#.*$", "", url)


def compute_request_hash(browser_exam_key_hex: str, url: str) -> str:
    """``X-SafeExamBrowser-RequestHash`` = SHA-256(url_without_fragment + bek)."""
    return sha256_hex((_strip_fragment(url) + browser_exam_key_hex).encode("utf-8"))


def compute_config_key_hash(config_key_hex: str, url: str) -> str:
    """``X-SafeExamBrowser-ConfigKeyHash`` = SHA-256(url_without_fragment + ck)."""
    return sha256_hex((_strip_fragment(url) + config_key_hex).encode("utf-8"))


def get_salt(settings: dict) -> str | None:
    """Return the config's ``examKeySalt`` as hex, if present."""
    salt = settings.get("examKeySalt")
    if salt is None:
        return None
    if isinstance(salt, (bytes, bytearray)):
        return bytes(salt).hex()
    if isinstance(salt, str):
        return salt
    return None


def key_report(settings: dict) -> dict:
    """Compute CK and (when a salt is pinned) BEK for a settings dict."""
    salt = get_salt(settings)
    report = {
        "config_key": compute_config_key(settings),
        "browser_exam_key": compute_browser_exam_key(settings, salt) if salt else None,
        "exam_key_salt": salt,
        "browser_exam_key_note": None
        if salt
        else "No examKeySalt in config; the client generates a random salt at "
        "runtime, so the Browser Exam Key is not stable across launches.",
    }
    return report


# --------------------------------------------------------------------------- #
# Dotted-path edits
# --------------------------------------------------------------------------- #

def apply_updates(settings: dict, updates: dict) -> dict:
    """Apply ``{"a.b": value}`` updates, creating intermediate dicts.

    A key segment may be suffixed with ``[]`` to append to an array.
    """
    for dotted, value in updates.items():
        parts = dotted.split(".")
        target = settings
        for seg in parts[:-1]:
            if seg.endswith("[]"):
                name = seg[:-2]
                target = target.setdefault(name, [])
                if not isinstance(target, list):
                    raise SebConfigError(f"{name} is not an array")
                target.append({})
                target = target[-1]
            else:
                nxt = target.get(seg)
                if not isinstance(nxt, dict):
                    nxt = {}
                    target[seg] = nxt
                target = nxt
        last = parts[-1]
        if last.endswith("[]"):
            arr = target.setdefault(last[:-2], [])
            if not isinstance(arr, list):
                raise SebConfigError(f"{last[:-2]} is not an array")
            arr.append(value)
        else:
            target[last] = value
    return settings


# --------------------------------------------------------------------------- #
# Object facade
# --------------------------------------------------------------------------- #

class SebConfig:
    """Object-oriented view over an SEB settings dictionary.

    >>> cfg = SebConfig.load("config.seb")
    >>> cfg.start_url
    'http://lms.example/mod/quiz/view.php?id=1'
    >>> cfg.set("startURL", "https://example.com/exam").set_quit_password("hunter2")
    >>> cfg.save("out.seb")
    """

    def __init__(self, settings: dict | None = None, *, format: str = "xml") -> None:
        self.settings: dict = dict(settings or {})
        self.format = format

    # constructors
    @classmethod
    def load(cls, path: str | Path) -> "SebConfig":
        settings, fmt = load_config_file(path)
        return cls(settings, format=fmt)

    @classmethod
    def from_bytes(cls, data: bytes) -> "SebConfig":
        settings, fmt = load_config(data)
        return cls(settings, format=fmt)

    @classmethod
    def from_settings(cls, settings: dict, *, format: str = "xml") -> "SebConfig":
        return cls(settings, format=format)

    # dict-like access
    def get(self, key: str, default=None):
        return self.settings.get(key, default)

    def set(self, dotted: str, value) -> "SebConfig":
        apply_updates(self.settings, {dotted: value})
        return self

    def update(self, mapping: dict) -> "SebConfig":
        apply_updates(self.settings, mapping)
        return self

    def set_quit_password(self, password: str) -> "SebConfig":
        self.settings["hashedQuitPassword"] = quit_password_hash(password)
        return self

    def set_settings_password(self, password: str) -> "SebConfig":
        self.settings["hashedSettingsPassword"] = quit_password_hash(password)
        return self

    # serialisation
    def to_xml(self) -> str:
        return to_xml(self.settings)

    def to_bytes(self, format: str | None = None) -> bytes:
        return serialise(self.settings, format or self.format)

    def save(self, path: str | Path, format: str | None = None) -> Path:
        p = Path(path).expanduser()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(self.to_bytes(format))
        return p

    # derived values
    @property
    def start_url(self) -> str | None:
        url = self.settings.get("startURL")
        if url:
            return url
        urls = self.settings.get("startURLs")
        if isinstance(urls, list) and urls:
            first = urls[0]
            if isinstance(first, str):
                return first
            if isinstance(first, dict):
                return first.get("url") or first.get("startURL")
        return None

    @property
    def quit_password(self) -> str | None:
        return self.settings.get("hashedQuitPassword") or self.settings.get("quitPassword")

    @property
    def server_url(self) -> str | None:
        return self.settings.get("sebServerURL")

    @property
    def exam_key_salt(self) -> str | None:
        return get_salt(self.settings)

    @property
    def config_key(self) -> str:
        return compute_config_key(self.settings)

    @property
    def browser_exam_key(self) -> str | None:
        salt = get_salt(self.settings)
        return compute_browser_exam_key(self.settings, salt) if salt else None

    def keys(self) -> dict:
        return key_report(self.settings)

    def requires_server(self) -> bool:
        cfg = self.settings.get("sebServerConfiguration")
        return bool(self.server_url and isinstance(cfg, dict) and cfg.get("institution"))

    def request_hash(self, url: str) -> str | None:
        bek = self.browser_exam_key
        return compute_request_hash(bek, url) if bek else None

    def config_key_hash(self, url: str) -> str:
        return compute_config_key_hash(self.config_key, url)

    def __repr__(self) -> str:
        return f"SebConfig(startURL={self.start_url!r}, format={self.format!r})"
