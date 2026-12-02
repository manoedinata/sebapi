"""High-level facade: :class:`SebClient`.

Ties the browser session together with helpers for launching the SEB desktop
client itself and for talking to seb-server. Most callers only need this class.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from pathlib import Path
from urllib import error, request

from .browser import Browser
from .config import SebConfig
from .exceptions import BrowserError
from .server import SebServer

DEFAULT_CDP_PORT = 9222


class SebClient:
    """A browser session plus SEB-specific conveniences.

    >>> with SebClient.launch(channel="chrome", headless=True) as client:
    ...     client.goto("https://example.com")
    ...     print(client.text()[:200])
    ...     client.click(text="More information...")
    """

    def __init__(self, browser: Browser):
        self.browser = browser

    # -- constructors ------------------------------------------------------- #

    @classmethod
    def launch(cls, **kwargs) -> "SebClient":
        return cls(Browser.launch(**kwargs))

    @classmethod
    def attach(cls, endpoint: str = f"http://127.0.0.1:{DEFAULT_CDP_PORT}", **kwargs) -> "SebClient":
        return cls(Browser.attach(endpoint, **kwargs))

    @classmethod
    def launch_app(
        cls,
        root: str | Path | None = None,
        config: str | Path | None = None,
        *,
        mode: str = "dev",
        electron_bin: str | None = None,
        port: int = DEFAULT_CDP_PORT,
        extra_args: list[str] | None = None,
        env: dict | None = None,
        ready_timeout: float = 30.0,
    ) -> "SebClient":
        """Launch the SEB desktop client with remote debugging and attach.

        ``mode="dev"`` runs ``electron seb-linux/`` from a source checkout
        (requires ``make install`` in the SEB checkout). ``mode="app"`` runs a
        packaged binary given via ``electron_bin``.
        """
        cmd = _seb_command(mode=mode, root=root, electron_bin=electron_bin,
                           port=port, config=config, extra_args=extra_args)
        child_env = dict(os.environ)
        if env:
            child_env.update(env)
        try:
            subprocess.Popen(
                cmd,
                cwd=str(Path(root).expanduser()) if root else None,
                env=child_env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
            )
        except FileNotFoundError as exc:
            raise BrowserError(f"Could not launch SEB client: {exc} (command: {cmd})") from exc

        endpoint = f"http://127.0.0.1:{port}"
        _wait_for_cdp(endpoint, timeout=ready_timeout)
        return cls(Browser.attach(endpoint))

    # -- browser passthroughs ---------------------------------------------- #

    def goto(self, url: str, **kwargs) -> dict:
        return self.browser.goto(url, **kwargs)

    def read(self, **kwargs) -> dict:
        return self.browser.read(**kwargs)

    def text(self, **kwargs) -> str:
        return self.browser.text(**kwargs)

    def html(self, selector: str | None = None) -> str:
        return self.browser.html(selector)

    def links(self) -> list[dict]:
        return self.browser.links()

    def click(self, **kwargs) -> dict:
        return self.browser.click(**kwargs)

    def type(self, *args, **kwargs) -> dict:
        return self.browser.type(*args, **kwargs)

    def press(self, *args, **kwargs) -> dict:
        return self.browser.press(*args, **kwargs)

    def select_option(self, *args, **kwargs) -> dict:
        return self.browser.select_option(*args, **kwargs)

    def eval(self, *args, **kwargs):
        return self.browser.eval(*args, **kwargs)

    def wait_for(self, **kwargs) -> dict:
        return self.browser.wait_for(**kwargs)

    def screenshot(self, *args, **kwargs) -> dict:
        return self.browser.screenshot(*args, **kwargs)

    def tabs(self) -> list[dict]:
        return self.browser.tabs()

    def select_tab(self, index: int = 0) -> dict:
        return self.browser.select_tab(index)

    def open_tab(self, url: str = "about:blank") -> dict:
        return self.browser.open_tab(url)

    def close_tab(self, index: int | None = None) -> dict:
        return self.browser.close_tab(index)

    def info(self) -> dict:
        return self.browser.info()

    def url(self) -> str:
        return self.browser.url()

    def title(self) -> str:
        return self.browser.title()

    def console(self, **kwargs) -> list[dict]:
        return self.browser.console(**kwargs)

    # -- sibling services --------------------------------------------------- #

    @staticmethod
    def server(server_base_url: str = "http://127.0.0.1:18080", **credentials) -> SebServer:
        return SebServer(server_base_url, **credentials)

    @staticmethod
    def load_config(path: str | Path) -> SebConfig:
        return SebConfig.load(path)

    # -- lifecycle ---------------------------------------------------------- #

    def close(self) -> None:
        self.browser.close()

    def __enter__(self) -> "SebClient":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()


# --------------------------------------------------------------------------- #
# SEB client launch helpers
# --------------------------------------------------------------------------- #

def _seb_command(
    *,
    mode: str,
    root: str | Path | None,
    electron_bin: str | None,
    port: int,
    config: str | Path | None,
    extra_args: list[str] | None,
) -> list[str]:
    flags = [f"--remote-debugging-port={port}", "--remote-allow-origins=*"]
    if mode == "app":
        if not electron_bin:
            raise BrowserError("mode='app' requires electron_bin=<path to packaged SEB binary>")
        cmd = [str(electron_bin), *flags]
    elif mode == "dev":
        root = Path(root).expanduser() if root else _guess_root()
        seb_linux = root / "seb-linux"
        if not seb_linux.is_dir():
            raise BrowserError(f"seb-linux not found under {root}; pass root=<SEB checkout>")
        binary = electron_bin or _find_electron(root)
        cmd = [binary, str(seb_linux), *flags]
    else:
        raise BrowserError(f"Unknown mode {mode!r} (use 'dev' or 'app')")

    if config:
        cmd.append(str(config))
    if extra_args:
        cmd.extend(extra_args)
    return cmd


def _guess_root() -> Path:
    env = os.environ.get("SEB_ROOT")
    if env:
        return Path(env).expanduser()
    # Fall back to a conventional checkout location.
    return Path.home() / "seb"


def _find_electron(root: Path) -> str:
    local = root / "seb-linux" / "node_modules" / ".bin" / "electron"
    if local.exists():
        return str(local)
    system = shutil.which("electron")
    if system:
        return system
    raise BrowserError(
        "Electron not found. Run 'make install' in the SEB checkout, or pass electron_bin=<path>."
    )


def _wait_for_cdp(endpoint: str, timeout: float = 30.0, poll: float = 0.4) -> None:
    deadline = time.time() + timeout
    last: Exception | None = None
    version_url = endpoint.rstrip("/") + "/json/version"
    while time.time() < deadline:
        try:
            with request.urlopen(version_url, timeout=3) as resp:
                if resp.status == 200:
                    return
        except error.URLError as exc:
            last = exc
        except Exception as exc:  # noqa: BLE001
            last = exc
        time.sleep(poll)
    raise BrowserError(f"SEB client did not expose a CDP endpoint at {version_url} within {timeout}s: {last}")
