"""Exception hierarchy for sebapi.

Mirrors gns3api-py's single ``Gns3ApiError`` base, split into a few subclasses
so callers can catch a whole family or one domain.
"""


class SebApiError(RuntimeError):
    """Base class for every error raised by sebapi."""


class SebConfigError(SebApiError):
    """A .seb configuration could not be parsed or serialised."""


class SebServerError(SebApiError):
    """A SEB Server (admin/exam API) request failed."""


class BrowserError(SebApiError):
    """A browser / DevTools operation failed."""
