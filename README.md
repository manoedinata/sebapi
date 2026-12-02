# sebapi

A Python library for **Safe Exam Browser (SEB)**. It lets you:

- **read the page and click inside a real browser** — drive system Chrome,
  Chromium, or a desktop SEB client: navigate, read the content as Markdown,
  click by text or selector, type, and screenshot;
- **read and write `.seb` configuration files** — parse XML, gzipped-XML and
  binary payloads, edit settings, and derive the Config Key and Browser Exam Key;
- **drive a SEB Server** — provision exams and export client configurations.

Everything is a plain library you `import`. An optional **MCP** server exposes
the same capabilities as tools for an AI agent — use one, or both.

## Install

```bash
pip install -e .            # from a checkout
pip install git+https://github.com/manoedinata/sebapi.git   # from git
```

Browser control uses **Playwright** and drives your system Google Chrome by
default (`channel="chrome"`), so no extra browser download is needed. To use a
Playwright-managed Chromium instead:

```bash
playwright install chromium
```

## Install via your AI agent

Copy the prompt below into your AI coding agent (Claude Code, OpenCode, Cursor,
Codex, …) and it will install the library and register the MCP server for you.
Replace the placeholder, then paste the whole block:

````text
Install the `sebapi` Python library and register its MCP server with this agent.

1. Install the package:
       pip install "git+https://github.com/manoedinata/sebapi.git"
   If you are working from a local checkout, run `pip install -e .` in the repo
   root instead. If pip fails with an "externally-managed-environment" error,
   retry with `--user --break-system-packages`, or install into a virtualenv.

2. Browser control drives the system Google Chrome through Playwright, which is
   pulled in as a dependency — no browser download is required. Only if Chrome
   is not installed, run `playwright install chromium`.

3. Register the MCP server with this agent. It is a stdio server named `sebapi`
   whose command is `sebapi-mcp` (equivalent to `python -m sebapi`).
   - OpenCode — add to `~/.config/opencode/opencode.jsonc`:
         {
           "mcp": {
             "sebapi": {
               "type": "local",
               "command": ["sebapi-mcp"],
               "enabled": true
             }
           }
         }
   - Claude Code — run: `claude mcp add sebapi -- sebapi-mcp`
   - Any other MCP client — use the same stdio command, `sebapi-mcp`.

4. Verify: call `seb_config_keys` on any `.seb` file, then `browser_launch`
   followed by `browser_navigate` and `browser_read`.

Report what you installed and any errors you hit.
````

## Features

- **Read the page** — `read()` returns the page (or a CSS-selector subtree) as
  Markdown, plain text or HTML, plus the links and form fields it found.
- **Click & type** — click by CSS selector, by visible text, or by absolute
  coordinates; fill fields, press keys, select options. Auto-waits and scrolls
  via Playwright.
- **Tabs, navigation, screenshots, console** — multi-tab sessions, back/forward/
  reload, full-page or element screenshots, and captured console/page errors.
- **Drive a desktop SEB client** — `launch_app()` starts an Electron-based client
  with `--remote-debugging-port` and attaches, or attach to one you started
  yourself.
- **`.seb` configs** — parse XML / gzipped-XML / binary `plnd` blocks, serialise
  back, derive the Config Key and Browser Exam Key *byte-identical to the client*,
  hash quit passwords, and compute the `X-SafeExamBrowser-*` headers.
- **SEB Server** — the full exam provisioning flow (client config → exam config →
  exam → mapping) and client-config export.
- **MCP server** — every one of the above exposed as an MCP tool over stdio.

## Usage

### Read and click in a browser

```python
from sebapi import SebClient

with SebClient.launch(channel="chrome", headless=True) as seb:
    seb.goto("https://example.com")
    page = seb.read()                     # markdown + links + fields
    print(page["title"], page["content"][:300])
    seb.click(text="More information...")
    seb.type("#search", "exam", submit=True)
    seb.screenshot("/tmp/example.png")
```

### Drive a desktop SEB client

```python
from sebapi import SebClient

# A packaged Electron-based client:
with SebClient.launch_app(mode="app",
                          electron_bin="/path/to/Safe Exam Browser",
                          config="exam.seb") as seb:
    print(seb.tabs())
    print(seb.read()["title"])
    seb.click(text="Start attempt")
```

For a source checkout, use `mode="dev"` and pass the checkout path with `root=`
(or set the `SEB_ROOT` environment variable).

Or attach to a client you already started:

```bash
Safe\ Exam\ Browser --remote-debugging-port=9222 exam.seb
```

```python
with SebClient.attach("http://127.0.0.1:9222") as seb:
    print(seb.read())
```

### `.seb` configuration

```python
from sebapi import SebConfig

cfg = SebConfig.load("config.seb")
print(cfg.start_url, cfg.config_key, cfg.browser_exam_key)

cfg.set("startURL", "https://lms.example/mod/quiz/view.php?id=42") \
   .set_quit_password("hunter2") \
   .save("exam.seb", format="xml")       # or format="binary"

print(cfg.keys())                          # {"config_key": ..., "browser_exam_key": ...}
```

The Config Key matches the reference client implementation exactly (verified in
`tests/`), and the Browser Exam Key is the HMAC over the same canonical XML the
client uses.

### SEB Server

```python
from sebapi import SebServer

srv = SebServer("http://127.0.0.1:18080")
print(srv.health())
meta = srv.provision(
    exam_base_url="http://127.0.0.1:18180",
    config_template="local-exam-template.seb",
)
data = srv.wait_for_client_config(meta["clientConfigId"], meta["examId"])
open("local-exam-client.seb", "wb").write(data)
```

## MCP server

`sebapi-mcp` (or `python -m sebapi`) speaks MCP over stdio and exposes 27 tools
across `browser_*`, `seb_config_*`, `seb_*` and `seb_server_*`.

Register it in `~/.config/opencode/opencode.jsonc`:

```jsonc
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "sebapi": {
      "type": "local",
      "command": ["sebapi-mcp"],
      "enabled": true
    }
  }
}
```

Then an agent can call `browser_launch` / `browser_read` / `browser_click`, or
launch a desktop client with `seb_launch_app`, without writing any Python.

## Coverage

`SebConfig` — load/from_bytes/save, dotted-path `set`/`update`, `start_url`,
`config_key`, `browser_exam_key`, `keys()`, `request_hash`, `config_key_hash`,
quit/settings-password hashing.

`Browser` / `SebClient` — `launch`, `attach`, `launch_app`; `goto`, `back`,
`forward`, `reload`, `info`, `url`, `title`; `read`, `text`, `html`, `links`;
`click`, `type`, `press`, `select_option`, `eval`; `wait_for`; `screenshot`;
`tabs`, `select_tab`, `open_tab`, `close_tab`; `console`; context-manager
lifecycle.

`SebServer` — `health`, `login`/`login_with_retry`, the full `provision` flow,
`download_client_config`/`wait_for_client_config`, and the individual steps
(`create_client_config`, `import_exam_config`, `publish_exam_config`,
`create_exam`, `attach_exam_config`).

## Tests

```bash
python -m unittest discover -s tests -v
```

Includes a parity test that runs the reference client's config parser and
asserts the Config Key matches.
