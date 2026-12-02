"""sebapi — programmatic control of Safe Exam Browser (SEB).

Three independent surfaces, usable on their own or together:

* :class:`~sebapi.config.SebConfig` — read/write/derive .seb config files.
* :class:`~sebapi.server.SebServer` — drive a seb-server (provision + export).
* :class:`~sebapi.browser.Browser` / :class:`~sebapi.client.SebClient`
  — read the page and click inside a Chrome/Chromium/Electron browser,
  including the SEB client itself.

``sebapi-mcp`` exposes the same library as MCP tools over stdio.
"""

from .exceptions import BrowserError, SebApiError, SebConfigError, SebServerError
from .config import SebConfig, apply_updates, load_config, serialise, to_xml
from .server import SebServer
from .client import SebClient

__all__ = [
    "SebClient",
    "Browser",
    "SebConfig",
    "SebServer",
    "SebApiError",
    "SebConfigError",
    "SebServerError",
    "BrowserError",
    "load_config",
    "serialise",
    "to_xml",
    "apply_updates",
]

__version__ = "0.1.0"


def __getattr__(name):
    # Import Browser lazily so that importing sebapi never requires Playwright
    # to be installed when only config/server work is needed.
    if name == "Browser":
        from .browser import Browser

        return Browser
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
