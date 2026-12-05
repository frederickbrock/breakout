"""Tests for asset_web.py (stdlib only). Run: python3 -m unittest test_asset_web"""
from __future__ import annotations

import http.client
import os
import shutil
import tempfile
import threading
import time
import unittest
from pathlib import Path

import asset_web


class AssetWeb(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="asset-web-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.visual = self.tmp / "art" / "concepts"
        self.audio = self.tmp / "audio" / "concepts"  # doesn't exist yet: the server makes it
        (self.visual / "sim-old").mkdir(parents=True)
        (self.visual / "sim-old" / "index.html").write_text("<h1>old sheet</h1>")
        time.sleep(0.02)
        (self.visual / "sim-new").mkdir()
        (self.visual / "sim-new" / "index.html").write_text("<h1>new sheet</h1>")
        os.utime(self.visual / "sim-old", (1_000_000_000, 1_000_000_000))
        (self.tmp / "secret.txt").write_text("outside")
        self.server = asset_web.make_server(
            {"visual": self.visual, "audio": self.audio}, legacy="visual", port=0
        )
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.port = self.server.server_address[1]

    def get(self, path: str):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request("GET", path)
        r = conn.getresponse()
        body = r.read()
        conn.close()
        return r.status, r.msg, body  # headers: case-insensitive

    def test_binds_localhost_only(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")

    def test_index_lists_both_sections_newest_first(self):
        status, headers, body = self.get("/")
        self.assertEqual(status, 200)
        text = body.decode()
        self.assertIn("/visual/", text)
        self.assertIn("/audio/", text)
        self.assertLess(text.index("sim-new"), text.index("sim-old"), "newest first")
        self.assertTrue(self.audio.is_dir(), "the audio folder is created")

    def test_section_listing_newest_first(self):
        status, _, body = self.get("/visual/")
        self.assertEqual(status, 200)
        text = body.decode()
        self.assertLess(text.index("sim-new"), text.index("sim-old"))
        status, _, body = self.get("/audio/")
        self.assertEqual(status, 200)
        self.assertIn("Nothing here yet", body.decode())

    def test_a_section_without_slash_redirects(self):
        status, headers, _ = self.get("/visual")
        self.assertEqual((status, headers.get("Location")), (302, "/visual/"))

    def test_contact_sheet_served_as_is(self):
        status, headers, body = self.get("/visual/sim-new/")
        self.assertEqual(status, 200)
        self.assertEqual(body, b"<h1>new sheet</h1>")
        self.assertTrue(headers["Content-Type"].startswith("text/html"))

    def test_old_links_redirect_into_visual(self):
        status, headers, _ = self.get("/sim-old/")
        self.assertEqual((status, headers.get("Location")), (302, "/visual/sim-old/"))
        status, headers, _ = self.get("/sim-old/round-1/v1.png?x=1")
        self.assertEqual(headers.get("Location"), "/visual/sim-old/round-1/v1.png?x=1")
        status, _, _ = self.get("/no-such-issue/")
        self.assertEqual(status, 404)

    def test_audio_files_get_audio_types(self):
        clip = self.audio / "sim-snd"
        clip.mkdir(parents=True)
        for name in ("hit.wav", "hit.ogg", "hit.mp3", "hit.flac"):
            (clip / name).write_bytes(b"RIFF....")
        for name, mime in (("hit.wav", "audio/wav"), ("hit.ogg", "audio/ogg"),
                           ("hit.mp3", "audio/mpeg"), ("hit.flac", "audio/flac")):
            status, headers, _ = self.get(f"/audio/sim-snd/{name}")
            self.assertEqual(status, 200, name)
            self.assertEqual(headers["Content-Type"], mime, name)

    def test_paths_cannot_escape_a_section(self):
        for path in ("/visual/../../secret.txt", "/visual/%2e%2e/%2e%2e/secret.txt",
                     "/visual/sim-new/../../../secret.txt", "/audio/..%2f..%2fsecret.txt"):
            status, _, body = self.get(path)
            self.assertNotEqual(body, b"outside", path)
            self.assertIn(status, (301, 302, 404), path)

    def test_symlinks_out_of_a_section_are_refused(self):
        (self.visual / "sim-link").symlink_to(self.tmp)
        status, _, body = self.get("/visual/sim-link/secret.txt")
        self.assertEqual(status, 404)
        self.assertNotEqual(body, b"outside")

    def test_bad_section_args_are_errors(self):
        with self.assertRaises(SystemExit):
            asset_web.parse_sections(["visual"])
        with self.assertRaises(SystemExit):
            asset_web.parse_sections([])
        with self.assertRaises(SystemExit):
            asset_web.make_server({"visual": self.visual}, legacy="audio", port=0)


if __name__ == "__main__":
    unittest.main()
