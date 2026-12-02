"""Tests for sebapi.config — parsing, serialisation and key derivation.

Known vectors come from seb-linux/test/test.js; the round-trip and CK/BEK
checks are cross-validated against the Node client in test_node_parity.py.
"""

import gzip
import hashlib
import json
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sebapi import SebConfig  # noqa: E402
from sebapi.config import (  # noqa: E402
    SebConfigError,
    compute_config_key,
    load_config,
    to_binary,
    to_xml,
    quit_password_hash,
    compute_request_hash,
)

CHECKOUT = Path(os.environ.get("SEB_CHECKOUT", Path.home() / "NSEB"))
EXAMPLE = CHECKOUT / "seb-linux" / "test" / "example.seb"
SAMPLE = CHECKOUT / "config.seb"


SIMPLE_XML = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<plist version="1.0"><dict>'
    '<key>startURL</key><string>https://example.com/exam</string>'
    '<key>allowQuit</key><false/>'
    '<key>URLFilterRules</key><array/>'
    '</dict></plist>'
)


class Crypto(unittest.TestCase):
    def test_sha256_vector(self):
        self.assertEqual(
            hashlib.sha256(b"hello").hexdigest(),
            "2cf24dba5fb0a30e26e83b2ac5b9e29e1b161e5c1fa7425e73043362938b9824",
        )

    def test_quit_password_hash(self):
        self.assertEqual(quit_password_hash("admin"),
                         hashlib.sha256(b"admin").hexdigest())

    def test_request_hash_strips_fragment(self):
        bek = "a" * 64
        self.assertEqual(compute_request_hash(bek, "https://ex.com/p"),
                         compute_request_hash(bek, "https://ex.com/p#frag"))


class Parsing(unittest.TestCase):
    def test_parse_plain_xml(self):
        settings, fmt = load_config(SIMPLE_XML.encode())
        self.assertEqual(fmt, "xml")
        self.assertEqual(settings["startURL"], "https://example.com/exam")
        self.assertIs(settings["allowQuit"], False)
        self.assertEqual(settings["URLFilterRules"], [])

    def test_parse_gzipped_xml(self):
        settings, fmt = load_config(gzip.compress(SIMPLE_XML.encode(), mtime=0))
        self.assertEqual(fmt, "xml.gz")
        self.assertEqual(settings["startURL"], "https://example.com/exam")

    def test_parse_binary_plnd(self):
        inner = gzip.compress(SIMPLE_XML.encode(), mtime=0)
        block = b"plnd" + inner
        data = gzip.compress(block, mtime=0)
        settings, fmt = load_config(data)
        self.assertEqual(fmt, "binary")
        self.assertEqual(settings["startURL"], "https://example.com/exam")

    def test_encrypted_block_rejected(self):
        data = gzip.compress(b"pswd" + b"\x00" * 32, mtime=0)
        with self.assertRaises(SebConfigError):
            load_config(data)

    def test_binary_roundtrip(self):
        settings = {"startURL": "https://example.com/binary", "allowQuit": True, "n": 3}
        reparsed, fmt = load_config(to_binary(settings))
        self.assertEqual(fmt, "binary")
        self.assertEqual(reparsed, settings)


class Serialisation(unittest.TestCase):
    def test_xml_encode_types(self):
        xml = to_xml({"a": True, "b": 2, "c": 1.5, "d": "x", "e": [], "f": {}})
        self.assertIn("<key>a</key>\n  <true/>", xml)
        self.assertIn("<integer>2</integer>", xml)
        self.assertIn("<real>1.5</real>", xml)
        self.assertIn("<string>x</string>", xml)

    def test_key_order_preserved(self):
        xml = to_xml({"z": 1, "a": 2})
        self.assertLess(xml.index("<key>z</key>"), xml.index("<key>a</key>"))

    def test_xml_escaping(self):
        xml = to_xml({"q": 'a<b>&"c"'})
        self.assertIn("a&lt;b&gt;&amp;&quot;c&quot;", xml)


class Facade(unittest.TestCase):
    def test_set_and_keys(self):
        cfg = SebConfig.from_settings({"startURL": "https://x", "examKeySalt": "00" * 32})
        cfg.set("allowQuit", True).set_quit_password("hunter2")
        self.assertEqual(cfg.start_url, "https://x")
        self.assertEqual(cfg.browser_exam_key, cfg.keys()["browser_exam_key"])
        self.assertEqual(len(cfg.config_key), 64)
        self.assertEqual(cfg.settings["hashedQuitPassword"], quit_password_hash("hunter2"))

    def test_bek_absent_without_salt(self):
        cfg = SebConfig.from_settings({"startURL": "https://x"})
        self.assertIsNone(cfg.browser_exam_key)

    def test_config_key_is_deterministic(self):
        s = {"b": 2, "a": 1, "originatorVersion": "ignored"}
        s2 = {"a": 1, "b": 2}
        self.assertEqual(compute_config_key(s), compute_config_key(s2))


@unittest.skipUnless(EXAMPLE.is_file(), "example.seb not present")
class RealConfig(unittest.TestCase):
    def test_load_example(self):
        cfg = SebConfig.load(EXAMPLE)
        self.assertEqual(cfg.start_url, "https://example.com/exam")
        self.assertTrue(cfg.requires_server())
        self.assertEqual(cfg.settings["sebServerConfiguration"]["pingInterval"], 2500)

    def test_node_parity(self):
        """Config Key and Browser Exam Key must match the Node client exactly."""
        if not shutil.which("node"):
            self.skipTest("node not available")
        script = (
            "const {SebSession}=require(process.argv[1]);"
            "const s=new SebSession();s.loadFromFile(process.argv[2]);"
            "console.log(JSON.stringify({ck:s.configKey,bek:s.browserExamKey}));"
        )
        session_js = str(CHECKOUT / "seb-linux" / "src" / "session.js")
        out = subprocess.run(
            ["node", "-e", script, session_js, str(EXAMPLE)],
            capture_output=True, text=True, check=True,
        )
        node = json.loads(out.stdout.strip())
        cfg = SebConfig.load(EXAMPLE)
        if cfg.exam_key_salt:
            self.assertEqual(cfg.browser_exam_key, node["bek"])
        self.assertEqual(cfg.config_key, node["ck"])


if __name__ == "__main__":
    unittest.main()
