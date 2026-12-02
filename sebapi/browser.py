"""Browser control: read the page, click, type, screenshot.

Backed by Playwright (sync API). Works against:

* a system Google Chrome / Chromium (``Browser.launch(channel="chrome")``),
* any Chromium started with ``--remote-debugging-port``, including a desktop
  SEB client (``Browser.attach("http://127.0.0.1:9222")``).

Playwright is imported lazily, so ``import sebapi`` never requires it unless a
browser is actually used.
"""

from __future__ import annotations

import base64
import os
from pathlib import Path
from typing import Any

from .exceptions import BrowserError

# In-page extractor. Self-contained arrow function; Playwright evaluates it with
# the options object as its argument.
_EXTRACT_JS = r"""
(opts) => {
  opts = opts || {};
  const selector = opts.selector || null;
  const mode = opts.mode || 'markdown';
  const maxChars = opts.maxChars || 0;

  const norm = (s) => String(s == null ? '' : s).replace(/\s+/g, ' ').trim();
  const vis = (el) => {
    if (!el || !el.getBoundingClientRect) return false;
    const st = window.getComputedStyle(el);
    if (st.display === 'none' || st.visibility === 'hidden' || st.opacity === '0') return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  };

  const root = selector ? document.querySelector(selector) : document.body;
  if (!root) throw new Error('Selector not found: ' + selector);

  function tableToMd(table) {
    const rows = [...table.querySelectorAll('tr')];
    if (!rows.length) return '';
    const grid = rows.map((tr) => [...tr.children].map((c) => norm(c.innerText || c.textContent)));
    const width = Math.max(...grid.map((r) => r.length));
    const out = [];
    grid.forEach((row, i) => {
      const padded = row.concat(Array(width - row.length).fill(''));
      out.push('| ' + padded.join(' | ') + ' |');
      if (i === 0) out.push('| ' + padded.map(() => '---').join(' | ') + ' |');
    });
    return out.join('\n');
  }

  function render(node) {
    let out = '';
    for (const child of node.childNodes) {
      if (child.nodeType === 3) {
        const t = child.textContent.replace(/\s+/g, ' ');
        if (t.trim()) out += t;
        continue;
      }
      if (child.nodeType !== 1) continue;
      const tag = child.tagName.toLowerCase();
      if (['script','style','noscript','svg','template','head'].includes(tag)) continue;
      if (!vis(child)) continue;
      switch (tag) {
        case 'h1': case 'h2': case 'h3': case 'h4': case 'h5': case 'h6':
          out += '\n\n' + '#'.repeat(Number(tag[1])) + ' ' + norm(render(child)) + '\n\n'; break;
        case 'p': out += '\n\n' + render(child).trim() + '\n'; break;
        case 'br': out += '\n'; break;
        case 'hr': out += '\n\n---\n\n'; break;
        case 'strong': case 'b': out += '**' + render(child).trim() + '**'; break;
        case 'em': case 'i': out += '*' + render(child).trim() + '*'; break;
        case 'code': out += '`' + child.textContent + '`'; break;
        case 'pre': out += '\n\n```\n' + child.textContent.replace(/\n+$/, '') + '\n```\n\n'; break;
        case 'a': {
          const href = child.getAttribute('href') || '';
          const text = norm(render(child)) || href;
          out += href ? '[' + text + '](' + child.href + ')' : text;
          break;
        }
        case 'img': out += '![' + (child.getAttribute('alt') || '') + '](' + child.src + ')'; break;
        case 'ul': case 'ol': {
          out += '\n';
          const items = [...child.children].filter((c) => c.tagName.toLowerCase() === 'li');
          items.forEach((li, i) => {
            out += (tag === 'ol' ? (i + 1) + '. ' : '- ') + norm(render(li)).replace(/\n+/g, ' ') + '\n';
          });
          out += '\n'; break;
        }
        case 'li': out += render(child); break;
        case 'table': out += '\n\n' + tableToMd(child) + '\n\n'; break;
        case 'button': out += ' [button: ' + norm(render(child)) + '] '; break;
        case 'input': out += ' [input:' + (child.type || 'text') + (child.value ? '="' + child.value + '"' : '') + '] '; break;
        case 'textarea': out += ' [textarea' + (child.value ? ':"' + child.value + '"' : '') + '] '; break;
        case 'select': out += ' [select' + (child.value ? '="' + child.value + '"' : '') + '] '; break;
        case 'iframe': out += ' [iframe: ' + (child.src || '') + '] '; break;
        default: out += render(child);
      }
    }
    return out;
  }

  const markdown = render(root).replace(/\n{3,}/g, '\n\n').trim();
  const text = norm(root.innerText || root.textContent || '');
  const links = [...root.querySelectorAll('a[href]')].slice(0, 300)
    .map((a) => ({ text: norm(a.innerText || a.textContent).slice(0, 160), href: a.href }));
  const fields = [...root.querySelectorAll('input,textarea,select,button')].slice(0, 300)
    .map((el) => ({ tag: el.tagName.toLowerCase(), type: el.type || null, name: el.name || null,
                    id: el.id || null, placeholder: el.placeholder || null,
                    text: norm(el.innerText || el.textContent).slice(0, 120) }));

  let content = mode === 'html' ? root.innerHTML : mode === 'text' ? text : markdown;
  let truncated = false;
  if (maxChars && content.length > maxChars) { content = content.slice(0, maxChars); truncated = true; }
  return { url: location.href, title: document.title, mode, content,
           length: content.length, truncated, links, fields };
}
"""


def _require_playwright():
    try:
        from playwright.sync_api import sync_playwright  # noqa: F401
    except ImportError as exc:  # pragma: no cover
        raise BrowserError(
            "Playwright is required for browser control. Install it with:\n"
            "    pip install playwright\n"
            "and either use system Chrome (default) or run 'playwright install chromium'."
        ) from exc
    return sync_playwright


class Browser:
    """A live browser session: one Playwright driver, one context, one active page."""

    def __init__(self, playwright, browser, context, page, *, owned: bool = True, endpoint: str | None = None):
        self._pw = playwright
        self._browser = browser
        self._context = context
        self._page = page
        self._owned = owned
        self.endpoint = endpoint
        self._console: list[dict] = []
        self._wire(self._page)

    # -- construction ------------------------------------------------------- #

    @classmethod
    def launch(
        cls,
        channel: str | None = "chrome",
        headless: bool = True,
        executable_path: str | None = None,
        url: str | None = None,
        viewport: dict | None = None,
        args: list[str] | None = None,
        slow_mo: int = 0,
    ) -> "Browser":
        sync_playwright = _require_playwright()
        pw = sync_playwright().start()
        launch_kwargs: dict[str, Any] = {"headless": headless}
        if executable_path:
            launch_kwargs["executable_path"] = executable_path
        elif channel:
            launch_kwargs["channel"] = channel
        if args:
            launch_kwargs["args"] = args
        if slow_mo:
            launch_kwargs["slow_mo"] = slow_mo
        try:
            browser = pw.chromium.launch(**launch_kwargs)
        except Exception as exc:
            pw.stop()
            raise BrowserError(
                f"Failed to launch browser (channel={channel!r}, executable_path={executable_path!r}): {exc}"
            ) from exc
        context = browser.new_context(viewport=viewport) if viewport else browser.new_context()
        page = context.new_page()
        session = cls(pw, browser, context, page, owned=True)
        if url:
            session.goto(url)
        return session

    @classmethod
    def attach(cls, endpoint: str, *, page_index: int = 0) -> "Browser":
        """Attach to a Chromium/Electron already exposing a CDP endpoint.

        ``endpoint`` is a CDP URL, e.g. ``http://127.0.0.1:9222`` (the value the
        SEB client prints when started with ``--remote-debugging-port``).
        """
        sync_playwright = _require_playwright()
        pw = sync_playwright().start()
        if endpoint.startswith("ws://") or endpoint.startswith("wss://"):
            cdp_url = endpoint
        else:
            cdp_url = endpoint.rstrip("/") + "/"
        try:
            browser = pw.chromium.connect_over_cdp(cdp_url)
        except Exception as exc:
            pw.stop()
            raise BrowserError(f"Failed to attach to {endpoint!r}: {exc}") from exc
        context = browser.contexts[0] if browser.contexts else browser.new_context()
        pages = context.pages
        if not pages:
            page = context.new_page()
        else:
            page = pages[min(page_index, len(pages) - 1)]
        return cls(pw, browser, context, page, owned=False, endpoint=endpoint)

    # -- internals ---------------------------------------------------------- #

    def _wire(self, page) -> None:
        try:
            page.on("console", lambda msg: self._console.append(_console_entry(msg)))
            page.on("pageerror", lambda err: self._console.append({"type": "pageerror", "text": str(err)}))
        except Exception:
            pass  # pages obtained over CDP may reject listener attachment

    @property
    def page(self):
        return self._page

    def _active(self):
        page = self._page
        try:
            if page.is_closed():
                pages = [p for p in self._context.pages if not p.is_closed()]
                if not pages:
                    raise BrowserError("No open pages")
                self._page = page = pages[-1]
        except BrowserError:
            raise
        except Exception:
            pass
        return page

    # -- navigation --------------------------------------------------------- #

    def goto(self, url: str, *, wait_until: str = "load", timeout: int = 30000) -> dict:
        page = self._active()
        try:
            resp = page.goto(url, wait_until=wait_until, timeout=timeout)
        except Exception as exc:
            raise BrowserError(f"goto({url!r}) failed: {exc}") from exc
        return {"url": page.url, "title": page.title(), "status": resp.status if resp else None}

    def back(self) -> dict:
        self._active().go_back()
        return self.info()

    def forward(self) -> dict:
        self._active().go_forward()
        return self.info()

    def reload(self) -> dict:
        self._active().reload()
        return self.info()

    def info(self) -> dict:
        page = self._active()
        return {"url": page.url, "title": page.title()}

    def url(self) -> str:
        return self._active().url

    def title(self) -> str:
        return self._active().title()

    # -- reading ------------------------------------------------------------ #

    def read(self, *, selector: str | None = None, mode: str = "markdown", max_chars: int | None = None) -> dict:
        """Return the page (or ``selector`` subtree) as markdown/text/html.

        The result is ``{"url", "title", "mode", "content", "truncated",
        "links", "fields"}``.
        """
        opts = {"selector": selector, "mode": mode, "maxChars": max_chars or 0}
        try:
            return self._active().evaluate(_EXTRACT_JS, opts)
        except Exception as exc:
            raise BrowserError(f"read() failed: {exc}") from exc

    def text(self, **kwargs) -> str:
        kwargs.setdefault("mode", "text")
        return self.read(**kwargs)["content"]

    def html(self, selector: str | None = None) -> str:
        return self.read(selector=selector, mode="html")["content"]

    def links(self) -> list[dict]:
        return self.read(mode="text")["links"]

    # -- interaction -------------------------------------------------------- #

    def click(
        self,
        selector: str | None = None,
        text: str | None = None,
        x: int | None = None,
        y: int | None = None,
        *,
        index: int = 0,
        exact: bool = False,
        button: str = "left",
        timeout: int = 30000,
        force: bool = False,
    ) -> dict:
        """Click a CSS ``selector``, visible ``text``, or absolute ``x``/``y``."""
        page = self._active()
        try:
            if x is not None and y is not None:
                page.mouse.click(x, y, button=button)
                page.wait_for_timeout(60)
                return {"clicked": "#coordinates", "x": x, "y": y, "url": page.url}
            if selector:
                loc = page.locator(selector).nth(index)
                if loc.count() == 0:
                    raise BrowserError(f"Selector not found: {selector}")
                loc.click(button=button, timeout=timeout, force=force)
                page.wait_for_timeout(60)
                return {"clicked": selector, "url": page.url, "title": page.title()}
            if text:
                loc = self._find_by_text(text, exact=exact)
                if loc is None:
                    raise BrowserError(f"No visible element matched text: {text!r}")
                loc.nth(index).click(button=button, timeout=timeout, force=force)
                page.wait_for_timeout(60)
                return {"clicked": text, "url": page.url, "title": page.title()}
            raise BrowserError("click requires one of: selector, text, or x and y")
        except BrowserError:
            raise
        except Exception as exc:
            raise BrowserError(f"click() failed: {exc}") from exc

    def _find_by_text(self, text: str, *, exact: bool = False):
        page = self._active()
        for loc in (
            page.get_by_text(text, exact=exact),
            page.get_by_role("button", name=text, exact=exact),
            page.get_by_role("link", name=text, exact=exact),
        ):
            try:
                if loc.count() > 0:
                    return loc
            except Exception:
                continue
        return None

    def type(
        self,
        selector: str,
        text: str,
        *,
        clear: bool = True,
        submit: bool = False,
        slowly: bool = False,
        timeout: int = 30000,
    ) -> dict:
        """Type ``text`` into an input/textarea and optionally submit with Enter."""
        page = self._active()
        try:
            loc = page.locator(selector).first
            loc.wait_for(state="visible", timeout=timeout)
            loc.click(timeout=timeout)
            if clear:
                loc.fill("")
            if slowly:
                try:
                    loc.press_sequentially(text, timeout=timeout)
                except AttributeError:
                    loc.type(text, timeout=timeout)
            else:
                loc.fill(text)
            if submit:
                loc.press("Enter")
                page.wait_for_timeout(120)
            return {"filled": selector, "value": _safe_value(loc), "url": page.url}
        except BrowserError:
            raise
        except Exception as exc:
            raise BrowserError(f"type() failed: {exc}") from exc

    def press(self, selector: str, key: str, *, timeout: int = 30000) -> dict:
        page = self._active()
        try:
            page.locator(selector).first.press(key, timeout=timeout)
        except Exception as exc:
            raise BrowserError(f"press() failed: {exc}") from exc
        return {"pressed": key, "url": page.url}

    def select_option(self, selector: str, value: str) -> dict:
        try:
            self._active().locator(selector).first.select_option(value)
        except Exception as exc:
            raise BrowserError(f"select_option() failed: {exc}") from exc
        return {"selected": value}

    def eval(self, expression: str, arg=None):
        """Run arbitrary JS in the page and return its JSON-serialisable value."""
        try:
            return self._active().evaluate(expression, arg)
        except Exception as exc:
            raise BrowserError(f"eval() failed: {exc}") from exc

    # -- waiting ------------------------------------------------------------ #

    def wait_for(
        self,
        *,
        selector: str | None = None,
        text: str | None = None,
        url: str | None = None,
        timeout: int = 30000,
    ) -> dict:
        page = self._active()
        try:
            if selector:
                page.wait_for_selector(selector, timeout=timeout)
                return {"matched": "selector", "selector": selector}
            if url:
                page.wait_for_url(url, timeout=timeout)
                return {"matched": "url", "url": page.url}
            if text:
                page.get_by_text(text).first.wait_for(state="visible", timeout=timeout)
                return {"matched": "text", "text": text}
            raise BrowserError("wait_for requires one of: selector, text, url")
        except BrowserError:
            raise
        except Exception as exc:
            raise BrowserError(f"wait_for() timed out/failed: {exc}") from exc

    # -- screenshots -------------------------------------------------------- #

    def screenshot(
        self,
        path: str | None = None,
        *,
        full_page: bool = False,
        selector: str | None = None,
        as_base64: bool = False,
    ) -> dict:
        page = self._active()
        try:
            target = page.locator(selector).first if selector else page
            if path:
                p = Path(path).expanduser()
                p.parent.mkdir(parents=True, exist_ok=True)
                target.screenshot(path=str(p), full_page=full_page)
                return {"path": str(p), "bytes": os.path.getsize(p)}
            data = target.screenshot(full_page=full_page)
            out = {"bytes": len(data)}
            if as_base64:
                out["base64"] = base64.b64encode(data).decode("ascii")
            return out
        except Exception as exc:
            raise BrowserError(f"screenshot() failed: {exc}") from exc

    # -- tabs --------------------------------------------------------------- #

    def tabs(self) -> list[dict]:
        return [
            {"index": i, "url": p.url, "title": _safe_title(p), "active": p is self._page}
            for i, p in enumerate(self._context.pages)
        ]

    def select_tab(self, index: int = 0) -> dict:
        pages = self._context.pages
        if index < 0 or index >= len(pages):
            raise BrowserError(f"Tab index {index} out of range (0..{len(pages) - 1})")
        self._page = pages[index]
        try:
            self._page.bring_to_front()
        except Exception:
            pass
        return self.info()

    def open_tab(self, url: str = "about:blank") -> dict:
        page = self._context.new_page()
        self._wire(page)
        self._page = page
        if url and url != "about:blank":
            self.goto(url)
        return self.info()

    def close_tab(self, index: int | None = None) -> dict:
        pages = self._context.pages
        if index is None:
            target = self._page
        else:
            if index < 0 or index >= len(pages):
                raise BrowserError(f"Tab index {index} out of range")
            target = pages[index]
        target.close()
        remaining = [p for p in self._context.pages if not p.is_closed()]
        if remaining:
            self._page = remaining[-1]
        return {"tabs": self.tabs()}

    # -- console ------------------------------------------------------------ #

    def console(self, *, clear: bool = True) -> list[dict]:
        entries = list(self._console)
        if clear:
            self._console.clear()
        return entries

    # -- lifecycle ---------------------------------------------------------- #

    def close(self) -> None:
        try:
            if self._browser:
                self._browser.close()
        except Exception:
            pass
        try:
            if self._pw:
                self._pw.stop()
        except Exception:
            pass
        self._browser = None
        self._pw = None

    def __enter__(self) -> "Browser":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #

def _console_entry(msg) -> dict:
    parts = []
    for arg in getattr(msg, "args", []) or []:
        try:
            parts.append(arg.json_value())
        except Exception:
            parts.append(str(arg))
    return {"type": msg.type, "text": " ".join(str(p) for p in parts)}


def _safe_value(loc) -> str | None:
    try:
        return loc.input_value()
    except Exception:
        return None


def _safe_title(page) -> str:
    try:
        return page.title()
    except Exception:
        return ""
