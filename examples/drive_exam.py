#!/usr/bin/env python3
"""Demo: read a page and click inside the browser with sebapi.

Uses a self-contained data: URL so it needs no network. Run:

    python examples/drive_exam.py
"""

import sys
from pathlib import Path
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sebapi import SebClient  # noqa: E402

HTML = (
    "<html><head><title>Mock Exam</title></head><body>"
    "<h1>Mock Exam</h1>"
    "<p>Answer the question, then submit.</p>"
    "<a href='https://example.com/help'>Help</a>"
    "<input id='answer' placeholder='your answer'>"
    "<button id='submit' onclick=\"document.getElementById('result').textContent="
    "'Submitted: ' + document.getElementById('answer').value\">Submit answer</button>"
    "<div id='result'></div>"
    "</body></html>"
)


def main() -> int:
    with SebClient.launch(channel="chrome", headless=True) as seb:
        seb.goto("data:text/html," + quote(HTML))

        page = seb.read()
        print("title:", page["title"])
        print("links:", [link["href"] for link in page["links"]])
        print("fields:", [f["text"] or f["placeholder"] for f in page["fields"]])

        seb.type("#answer", "42")
        seb.click(text="Submit answer")
        print("result:", seb.eval("document.getElementById('result').textContent"))

        shot = seb.screenshot("/tmp/sebapi-example.png")
        print("screenshot:", shot)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
