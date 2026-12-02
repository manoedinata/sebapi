"""Browser smoke tests. Skipped unless Playwright and Chrome are available."""

import sys
import unittest
from pathlib import Path
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

try:
    from sebapi import SebClient

    _HAVE_PW = True
except Exception:  # noqa: BLE001
    _HAVE_PW = False

_CHROME = next((p for p in ("/usr/bin/google-chrome", "/usr/bin/chromium") if Path(p).exists()), None)

PAGE = (
    "<html><head><title>Smoke</title></head><body><h1>Hello</h1>"
    "<button onclick=\"document.title='clicked'\">Go</button></body></html>"
)


@unittest.skipUnless(_HAVE_PW and _CHROME, "Playwright or Chrome not available")
class BrowserSmoke(unittest.TestCase):
    def test_read_and_click(self):
        with SebClient.launch(executable_path=_CHROME, headless=True) as seb:
            seb.goto("data:text/html," + quote(PAGE))
            page = seb.read()
            self.assertEqual(page["title"], "Smoke")
            self.assertIn("Hello", page["content"])
            seb.click(text="Go")
            self.assertEqual(seb.title(), "clicked")


if __name__ == "__main__":
    unittest.main()
