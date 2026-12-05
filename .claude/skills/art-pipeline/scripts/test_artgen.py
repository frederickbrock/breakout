"""Tests for artgen.py. stdlib unittest + Pillow; no network, ComfyUI may be stopped.

Run from this directory:  uv run --with pillow python -m unittest -v
(or plain `python3 -m unittest` where Pillow is installed).
"""
from __future__ import annotations

import base64
import contextlib
import io
import json
import os
import re
import shutil
import tempfile
import threading
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from PIL import Image

import artgen

artgen.POLL_INTERVAL = 0.01


def png_bytes(color=(200, 50, 50), size=(8, 8)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, "PNG")
    return buf.getvalue()


def graph(*, negative=True, size=True, control=False, ref=False, seed_key="seed", titled_output=False, prompt=True,
          seed=True, denoise=False, sampler=False):
    """sampler: title the KSampler `artgen:seed,sampler`; with denoise, the split
    sampler's BasicScheduler (steps) and a CFGGuider (cfg) carry artgen:sampler instead."""
    seed_title = "artgen:seed" if seed else "sampler"
    if sampler and not denoise:
        seed_title = "artgen:seed,sampler" if seed else "artgen:sampler"
    g = {
        "1": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": "sdxl.safetensors"}},
        "4": {"class_type": "CLIPTextEncode", "inputs": {"text": "PLACEHOLDER", "clip": ["1", 1]},
              "_meta": {"title": "artgen:prompt" if prompt else "pos"}},
        "6": {"class_type": "CLIPTextEncode", "inputs": {"text": "neg", "clip": ["1", 1]},
              "_meta": {"title": "artgen:negative" if negative else "neg"}},
        "5": {"class_type": "EmptyLatentImage", "inputs": {"width": 512, "height": 512, "batch_size": 1},
              "_meta": {"title": "artgen:size" if size else "latent"}},
        "7": {"class_type": "KSampler", "inputs": {seed_key: 1, "steps": 30, "cfg": 6.5},
              "_meta": {"title": seed_title}},
        "9": {"class_type": "SaveImage", "inputs": {"filename_prefix": "x"},
              "_meta": {"title": "artgen:output" if titled_output else "Save Image"}},
    }
    if control:
        g["11"] = {"class_type": "LoadImage", "inputs": {"image": "none.png"}, "_meta": {"title": "artgen:control"}}
    if ref:
        g["12"] = {"class_type": "LoadImage", "inputs": {"image": "none.png"}, "_meta": {"title": "artgen:ref"}}
    if denoise:
        g["13"] = {"class_type": "BasicScheduler", "inputs": {"scheduler": "karras", "steps": 30, "denoise": 1.0},
                   "_meta": {"title": "artgen:denoise,sampler" if sampler else "artgen:denoise"}}
        if sampler:
            g["14"] = {"class_type": "CFGGuider", "inputs": {"cfg": 10.0, "model": ["1", 0]},
                       "_meta": {"title": "artgen:sampler"}}
    return g


def has_slot(node: dict, slot: str) -> bool:
    title = (node.get("_meta") or {}).get("title") or ""
    return title.startswith("artgen:") and slot in [n.strip() for n in title[7:].split(",")]


class FakeComfy:
    """A tiny ComfyUI: /system_stats, /prompt, /history/{id}, /view, /upload/image, /object_info/{cls}.

    mode: "ok" | "fail" (every run errors) | "fail_seed:<n>" (runs with that seed error) | "hang" (never finishes)
    pending_polls: how many /history polls return {} before the run is done.
    """

    def __init__(self, mode="ok", pending_polls=1, free_status=200, upload_status=200):
        self.mode, self.pending_polls, self.free_status = mode, pending_polls, free_status
        self.upload_status = upload_status
        self.frees: list[dict] = []
        self.prompts: dict[str, dict] = {}
        self.polls: dict[str, int] = {}
        self.uploads: list[tuple[str, bytes]] = []
        self.views: list[dict] = []
        fake = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _json(self, obj, code=200):
                body = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                u = urllib.parse.urlparse(self.path)
                if u.path == "/system_stats":
                    return self._json({"system": {}})
                if u.path.startswith("/object_info/"):
                    cls = u.path.rsplit("/", 1)[1]
                    field = {"CheckpointLoaderSimple": "ckpt_name", "LoraLoader": "lora_name",
                             "ControlNetLoader": "control_net_name"}[cls]
                    opts = {"ckpt_name": ["sd_xl_base_1.0.safetensors"],
                            "lora_name": ["sdxl-boldline.safetensors", "lineart-style-xl.safetensors"],
                            "control_net_name": ["union-promax.safetensors"]}[field]
                    spec = ["COMBO", {"options": opts}] if cls == "LoraLoader" else [opts]
                    return self._json({cls: {"input": {"required": {field: spec}}}})
                if u.path.startswith("/history/"):
                    pid = u.path.rsplit("/", 1)[1]
                    n = fake.polls[pid] = fake.polls.get(pid, 0) + 1
                    if fake.mode == "hang" or n <= fake.pending_polls:
                        return self._json({})
                    g = fake.prompts[pid]
                    seed = next(n["inputs"].get("seed", n["inputs"].get("noise_seed")) for n in g.values()
                                if has_slot(n, "seed"))
                    if fake.mode == "fail" or fake.mode == f"fail_seed:{seed}":
                        return self._json({pid: {"status": {"status_str": "error", "completed": False, "messages": [
                            ["execution_error", {"exception_message": "CUDA out of memory"}]]}, "outputs": {}}})
                    out = next(k for k, n in g.items() if n["class_type"] == "SaveImage")
                    return self._json({pid: {"status": {"status_str": "success", "completed": True},
                                             "outputs": {out: {"images": [{"filename": f"{pid}.png",
                                                                           "subfolder": "artgen", "type": "output"}]}}}})
                if u.path == "/view":
                    q = dict(urllib.parse.parse_qsl(u.query))
                    fake.views.append(q)
                    pid = q["filename"].removesuffix(".png")
                    seed = next(n["inputs"].get("seed", n["inputs"].get("noise_seed"))
                                for n in fake.prompts[pid].values()
                                if has_slot(n, "seed"))
                    body = png_bytes(((seed * 37) % 256, 10, 10))
                    self.send_response(200)
                    self.send_header("Content-Type", "image/png")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self._json({"error": "not found"}, 404)

            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                if self.path == "/prompt":
                    pid = f"p{len(fake.prompts) + 1}"
                    fake.prompts[pid] = json.loads(body)["prompt"]
                    return self._json({"prompt_id": pid, "number": len(fake.prompts), "node_errors": {}})
                if self.path == "/upload/image":
                    assert self.headers["Content-Type"].startswith("multipart/form-data")
                    fake.uploads.append((self.headers["Content-Type"], body))
                    if fake.upload_status != 200:
                        return self._json({"error": "upload refused"}, fake.upload_status)
                    name = re.search(rb'filename="([^"]+)"', body)[1].decode()
                    return self._json({"name": name, "subfolder": "", "type": "input"})
                if self.path == "/free":
                    fake.frees.append(json.loads(body))
                    self.send_response(fake.free_status)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self._json({"error": "not found"}, 404)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def run(argv) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    code = 0
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            artgen.main(argv)
        except SystemExit as e:
            code = e.code if isinstance(e.code, int) else 1
    return code, out.getvalue(), err.getvalue()


class TmpCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="artgen-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.concepts = self.tmp / "concepts"

    def write_graph(self, g, name="sprite.json") -> str:
        p = self.tmp / name
        p.write_text(json.dumps(g))
        return str(p)

    def meta(self, issue="t-1", rnd=1) -> dict:
        return json.loads((self.concepts / issue / f"round-{rnd}" / "meta.json").read_text())


class PureFunctions(unittest.TestCase):
    def test_fill_slots_sets_only_slots(self):
        g = graph(control=True)
        filled, out = artgen.fill_slots(g, {"prompt": "a paddle", "seed": 7, "negative": "text",
                                            "size": (1216, 832), "control": "c.png"})
        self.assertEqual(out, "9")
        self.assertEqual(filled["4"]["inputs"]["text"], "a paddle")
        self.assertEqual(filled["6"]["inputs"]["text"], "text")
        self.assertEqual(filled["7"]["inputs"]["seed"], 7)
        self.assertEqual((filled["5"]["inputs"]["width"], filled["5"]["inputs"]["height"]), (1216, 832))
        self.assertEqual(filled["11"]["inputs"]["image"], "c.png")
        # untouched: non-slot values and the original graph
        self.assertEqual(filled["7"]["inputs"]["steps"], 30)
        self.assertEqual(filled["1"], g["1"])
        self.assertEqual(g["4"]["inputs"]["text"], "PLACEHOLDER")

    def test_noise_seed_and_titled_output(self):
        filled, out = artgen.fill_slots(graph(seed_key="noise_seed", titled_output=True), {"prompt": "p", "seed": 3})
        self.assertEqual(filled["7"]["inputs"]["noise_seed"], 3)
        self.assertNotIn("seed", filled["7"]["inputs"])
        self.assertEqual(out, "9")

    def test_optional_slots_left_alone_when_not_supplied(self):
        filled, _ = artgen.fill_slots(graph(), {"prompt": "p", "seed": 1, "negative": None, "size": None})
        self.assertEqual(filled["6"]["inputs"]["text"], "neg")
        self.assertEqual(filled["5"]["inputs"]["width"], 512)

    def test_missing_required_slot_named(self):
        for kw, slot in (({"prompt": False}, "artgen:prompt"), ({"seed": False}, "artgen:seed")):
            with self.assertRaises(artgen.SlotError) as cm:
                artgen.fill_slots(graph(**kw), {"prompt": "p", "seed": 1})
            self.assertIn(slot, str(cm.exception))

    def test_value_for_absent_slot_named(self):
        with self.assertRaises(artgen.SlotError) as cm:
            artgen.fill_slots(graph(), {"prompt": "p", "seed": 1, "control": "c.png"})
        self.assertIn("artgen:control", str(cm.exception))
        with self.assertRaises(artgen.SlotError) as cm:
            artgen.fill_slots(graph(negative=False), {"prompt": "p", "seed": 1, "negative": "x"})
        self.assertIn("artgen:negative", str(cm.exception))

    def test_ambiguous_output(self):
        g = graph()
        g["10"] = {"class_type": "SaveImage", "inputs": {}}
        with self.assertRaises(artgen.SlotError) as cm:
            artgen.fill_slots(g, {"prompt": "p", "seed": 1})
        self.assertIn("artgen:output", str(cm.exception))

    def test_sdxl_bucket(self):
        self.assertEqual(artgen.sdxl_bucket(1, 1), (1024, 1024))
        self.assertEqual(artgen.sdxl_bucket(160, 60), (1536, 640))
        self.assertEqual(artgen.sdxl_bucket(60, 160), (640, 1536))
        self.assertEqual(artgen.sdxl_bucket(3, 2), (1216, 832))

    def test_silhouette(self):
        img = artgen.silhouette((1536, 640), (160, 60))
        self.assertEqual(img.size, (1536, 640))
        self.assertEqual(img.getpixel((0, 0)), (0, 0, 0))
        self.assertEqual(img.getpixel((768, 320)), (255, 255, 255))
        x0, y0, x1, y1 = img.convert("L").getbbox()
        self.assertAlmostEqual((x1 - x0) / (y1 - y0), 160 / 60, delta=0.05)
        self.assertEqual(img.getpixel((x0, y0)), (0, 0, 0))  # rounded corner


class ComfyGen(TmpCase):
    def setUp(self):
        super().setUp()
        self.fake = None

    def tearDown(self):
        if self.fake:
            self.fake.close()

    def gen(self, *extra, g=None, mode="ok", pending=1):
        self.fake = self.fake or FakeComfy(mode, pending)
        wf = self.write_graph(g or graph())
        return run(["--concepts-dir", str(self.concepts), "gen", "--backend", "comfy", "--workflow", wf,
                    "--issue", "t-1", "--prompt", "a steel paddle", "--comfy-url", self.fake.url, *extra])

    def test_round_written_with_distinct_seeds(self):
        code, out, err = self.gen("--n", "4", "--seed", "100", "--negative", "text, watermark")
        self.assertEqual(code, 0, err)
        rd = self.concepts / "t-1" / "round-1"
        self.assertEqual(sorted(p.name for p in rd.glob("v*.png")), ["v1.png", "v2.png", "v3.png", "v4.png"])
        m = self.meta()
        self.assertEqual(m["backend"], "comfy")
        self.assertEqual(m["seeds"], [100, 101, 102, 103])
        self.assertEqual(m["cost_usd"], 0)
        self.assertEqual(m["model"], "comfy:sprite")
        self.assertEqual(m["negative"], "text, watermark")
        self.assertTrue(m["workflow"].endswith("sprite.json"))
        self.assertEqual(m["graph"]["4"]["inputs"]["text"], "a steel paddle")
        self.assertEqual(m["graph"]["7"]["inputs"]["seed"], 100)
        sent = [g["7"]["inputs"]["seed"] for g in self.fake.prompts.values()]
        self.assertEqual(sent, [100, 101, 102, 103])
        self.assertTrue(all(v["subfolder"] == "artgen" for v in self.fake.views))
        self.assertEqual(len({(rd / f"v{i}.png").read_bytes() for i in range(1, 5)}), 4)
        sheet = (self.concepts / "t-1" / "index.html").read_text()
        self.assertIn("comfy:sprite", sheet)
        self.assertIn("round-1/v4.png", sheet)
        self.assertEqual(json.loads(out)["ok"], 4)

    def test_random_seed_default_and_model_label(self):
        code, _, err = self.gen("--n", "2", "--model", "sdxl-boldline")
        self.assertEqual(code, 0, err)
        m = self.meta()
        self.assertEqual(m["model"], "sdxl-boldline")
        self.assertEqual(m["seeds"][1], m["seeds"][0] + 1)

    def test_non_slot_edit_shows_in_graph(self):
        g = graph()
        self.assertEqual(self.gen("--n", "1", g=g)[0], 0)
        g["7"]["inputs"]["steps"] = 12
        self.assertEqual(self.gen("--n", "1", g=g)[0], 0)
        self.assertEqual(self.meta(rnd=1)["graph"]["7"]["inputs"]["steps"], 30)
        self.assertEqual(self.meta(rnd=2)["graph"]["7"]["inputs"]["steps"], 12)

    def test_partial_failure_recorded(self):
        code, out, err = self.gen("--n", "3", "--seed", "10", mode="fail_seed:11")
        self.assertEqual(code, 0, err)
        vs = self.meta()["variations"]
        self.assertIn("file", vs[0])
        self.assertEqual(vs[1]["v"], 2)
        self.assertIn("CUDA out of memory", vs[1]["error"])
        self.assertIn("file", vs[2])
        self.assertEqual(len(json.loads(out)["failed"]), 1)

    def test_total_failure_exits_2(self):
        code, out, _ = self.gen("--n", "2", mode="fail")
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(out)["ok"], 0)

    def test_poll_timeout(self):
        code, _, _ = self.gen("--n", "1", "--timeout", "0.2", mode="hang")
        self.assertEqual(code, 2)
        self.assertIn("timed out", self.meta()["variations"][0]["error"])

    def test_control_size_silhouette_uploaded(self):
        code, _, err = self.gen("--n", "1", "--control-size", "160x60", g=graph(control=True))
        self.assertEqual(code, 0, err)
        with Image.open(self.concepts / "t-1" / "round-1" / "control.png") as ctl:
            self.assertEqual(ctl.size, (1536, 640))
        m = self.meta()
        self.assertEqual(m["size"], [1536, 640])
        self.assertEqual(m["control"], "control.png")
        self.assertEqual(m["graph"]["11"]["inputs"]["image"], "t-1-r1-control.png")
        self.assertEqual(m["graph"]["5"]["inputs"]["width"], 1536)
        self.assertEqual(len(self.fake.uploads), 1)
        self.assertIn(b'name="image"', self.fake.uploads[0][1])

    def test_control_png_overrides(self):
        src = self.tmp / "mine.png"
        Image.new("RGB", (300, 200), (255, 255, 255)).save(src)
        code, _, err = self.gen("--n", "1", "--control", str(src), "--control-size", "160x60", g=graph(control=True))
        self.assertEqual(code, 0, err)
        with Image.open(self.concepts / "t-1" / "round-1" / "control.png") as ctl:
            self.assertEqual(ctl.size, (300, 200))

    def test_slot_errors_before_any_request(self):
        for g, extra, slot in ((graph(prompt=False), [], "artgen:prompt"),
                               (graph(seed=False), [], "artgen:seed"),
                               (graph(), ["--control-size", "160x60"], "artgen:control")):
            self.fake = None
            code, _, err = run(["--concepts-dir", str(self.concepts), "gen", "--backend", "comfy",
                                "--workflow", self.write_graph(g), "--issue", "t-1", "--prompt", "p",
                                "--comfy-url", "http://127.0.0.1:9", *extra])
            self.assertEqual(code, 1)
            self.assertIn(slot, err)
        self.assertFalse((self.concepts / "t-1").exists())

    def test_unreachable_hint(self):
        code, _, err = run(["--concepts-dir", str(self.concepts), "gen", "--backend", "comfy",
                            "--workflow", self.write_graph(graph()), "--issue", "t-1", "--prompt", "p",
                            "--comfy-url", "http://127.0.0.1:9"])
        self.assertEqual(code, 1)
        self.assertIn("systemctl --user status comfyui", err)

    def write_png(self, name="mine.png", size=(64, 48)):
        src = self.tmp / name
        Image.new("RGB", size, (10, 200, 30)).save(src)
        return str(src)

    def test_ref_uploaded_into_its_slot(self):
        code, _, err = self.gen("--n", "2", "--ref", self.write_png(), "--control-size", "160x60",
                                g=graph(ref=True, control=True))
        self.assertEqual(code, 0, err)
        rd = self.concepts / "t-1" / "round-1"
        with Image.open(rd / "ref.png") as im:
            self.assertEqual(im.size, (64, 48))
        m = self.meta()
        self.assertEqual(m["ref"], "ref.png")
        self.assertTrue(m["refs"][0].endswith("mine.png"))
        self.assertEqual(m["graph"]["12"]["inputs"]["image"], "t-1-r1-ref.png")
        self.assertEqual(m["graph"]["11"]["inputs"]["image"], "t-1-r1-control.png")
        sent = [g["12"]["inputs"]["image"] for g in self.fake.prompts.values()]
        self.assertEqual(sent, ["t-1-r1-ref.png", "t-1-r1-ref.png"])
        names = sorted(re.search(rb'filename="([^"]+)"', b)[1].decode() for _, b in self.fake.uploads)
        self.assertEqual(names, ["t-1-r1-control.png", "t-1-r1-ref.png"])

    def test_ref_note_recorded_in_meta(self):
        code, _, err = self.gen("--n", "1", "--ref", self.write_png(), "--ref-note", "family pick: tungsten_intact",
                                g=graph(ref=True))
        self.assertEqual(code, 0, err)
        self.assertEqual(self.meta()["ref_note"], "family pick: tungsten_intact")
        code, _, err = self.gen("--n", "1", g=graph())
        self.assertEqual(code, 0, err)
        self.assertNotIn("ref_note", json.loads((self.concepts / "t-1" / "round-2" / "meta.json").read_text()))

    def uploaded_names(self):
        return [re.search(rb'filename="([^"]+)"', b)[1].decode() for _, b in self.fake.uploads]

    def test_upload_names_are_per_issue_and_round(self):
        self.fake = FakeComfy()
        for issue in ("t-1", "t-2"):
            wf = self.write_graph(graph(control=True))
            code, _, err = run(["--concepts-dir", str(self.concepts), "gen", "--backend", "comfy",
                                "--workflow", wf, "--issue", issue, "--prompt", "p", "--n", "1",
                                "--control-size", "160x60", "--comfy-url", self.fake.url])
            self.assertEqual(code, 0, err)
        code, _, err = self.gen("--n", "1", "--control-size", "160x60", g=graph(control=True))
        self.assertEqual(code, 0, err)
        self.assertEqual(self.uploaded_names(), ["t-1-r1-control.png", "t-2-r1-control.png",
                                                 "t-1-r2-control.png"])
        self.assertEqual(self.meta(rnd=2)["graph"]["11"]["inputs"]["image"], "t-1-r2-control.png")

    def test_a_failed_upload_leaves_no_round_dir(self):
        self.fake = FakeComfy(upload_status=500)
        code, _, err = self.gen("--n", "1", "--control-size", "160x60", g=graph(control=True))
        self.assertEqual(code, 1)
        self.assertIn("control upload failed", err)
        self.assertFalse((self.concepts / "t-1" / "round-1").exists(), "no orphan round dir")
        self.assertEqual(len(self.fake.frees), 1, "models are still unloaded")
        # The next round is round 1 again, not round 2.
        self.fake.upload_status = 200
        code, out, err = self.gen("--n", "1", "--control-size", "160x60", g=graph(control=True))
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["round"], 1)

    def test_control_size_without_a_size_slot_warns_and_runs(self):
        code, out, err = self.gen("--n", "1", "--control-size", "160x60", g=graph(size=False, control=True))
        self.assertEqual(code, 0, err)
        self.assertIn("warning", err)
        self.assertIn("artgen:size", err)
        self.assertEqual(json.loads(out)["ok"], 1)
        with Image.open(self.concepts / "t-1" / "round-1" / "control.png") as ctl:
            self.assertEqual(ctl.size, (1536, 640))

    def test_ref_without_its_slot_is_named(self):
        code, _, err = self.gen("--ref", self.write_png())
        self.assertEqual(code, 1)
        self.assertIn("artgen:ref", err)
        self.assertEqual(self.fake.frees, [], "rejected before touching the server")

    def test_two_refs_rejected_for_comfy(self):
        code, _, err = self.gen("--ref", self.write_png("a.png"), "--ref", self.write_png("b.png"),
                                g=graph(ref=True))
        self.assertEqual(code, 1)
        self.assertIn("one --ref", err)

    def test_models_unloaded_once_after_a_round(self):
        code, _, err = self.gen("--n", "3")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.fake.frees, [{"unload_models": True, "free_memory": True}])

    def test_models_unloaded_after_a_failed_round_too(self):
        code, _, _ = self.gen("--n", "2", mode="fail")
        self.assertEqual(code, 2)
        self.assertEqual(len(self.fake.frees), 1)

    def test_keep_loaded_skips_the_unload(self):
        code, _, err = self.gen("--n", "1", "--keep-loaded")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.fake.frees, [])

    def test_a_failing_unload_only_warns(self):
        self.fake = FakeComfy(free_status=500)
        code, out, err = self.gen("--n", "1")
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["ok"], 1)
        self.assertIn("warning: couldn't unload", err)

    def test_ui_format_workflow_rejected(self):
        code, _, err = run(["gen", "--backend", "comfy", "--workflow", self.write_graph({"nodes": [], "links": []}),
                            "--issue", "t-1", "--prompt", "p"])
        self.assertEqual(code, 1)
        self.assertIn("Export (API)", err)

    def test_comfy_info(self):
        self.fake = FakeComfy()
        code, out, err = run(["comfy-info", "--comfy-url", self.fake.url,
                              "--workflow", self.write_graph(graph(control=True))])
        self.assertEqual(code, 0, err)
        info = json.loads(out)
        self.assertEqual(info["checkpoints"], ["sd_xl_base_1.0.safetensors"])
        self.assertIn("sdxl-boldline.safetensors", info["loras"])
        self.assertEqual(info["controlnets"], ["union-promax.safetensors"])
        self.assertEqual(sorted(info["slots"]), ["artgen:control", "artgen:negative", "artgen:output",
                                                  "artgen:prompt", "artgen:seed", "artgen:size"])
        self.assertEqual(info["missing_required"], [])


SPRITE_PREAMBLE = (
    "stlbrk_graffiti, breakout arcade game brick, heavy dark-gold tungsten, thick bevel, rectangular, "
    "beveled edges, seam line, sci-fi space-age game art, bold clean contour outlines, dark keyline, "
    "offset inner line in off-white, flat colour blocking, strong value contrast, crisp hard white "
    "highlight strokes, edge shine, cel shading, flowing contour lines, strong silhouette, readable at "
    "small size, single isolated object, centered, whole object in frame, orthographic front view, "
    "plain flat light grey background"
)
BACKGROUND_PREAMBLE = """stlbrk_graffiti, sci-fi space-age game art,
bold clean contour outlines, dark keyline, offset inner line in off-white,
warm orange or muted teal, flat colour blocking, strong value contrast,
crisp hard white highlight strokes, edge shine, cel shading, stylised lighting,
smooth rounded steel forms, flowing contour lines,
cold blue-white key light from upper left,
warm amber bounce light from lower right, dark hangar palette, polished steel,
cyan glow only on energy fields, restrained glow, strong silhouette,
readable at small size"""
PROSE = ("A tall narrow wall panel in dark navy steel. Bold clean outlines around the panel shapes "
         "with no drips and no splatter, nearly plain dark navy (#0a0e15).")


class PromptLint(unittest.TestCase):
    def rules(self, text):
        return [f.split(":")[0] for f in artgen.lint_prompt(text)]

    def test_quiet_on_the_tag_preambles(self):
        self.assertEqual(artgen.lint_prompt(SPRITE_PREAMBLE), [])
        self.assertEqual(artgen.lint_prompt(BACKGROUND_PREAMBLE), [])

    def test_sentence(self):
        self.assertIn("sentence", self.rules("a steel paddle. It glows softly"))
        self.assertIn("sentence", self.rules(
            "a long rounded steel paddle with a glowing cyan field running along its whole top edge"))
        self.assertNotIn("sentence", self.rules("steel paddle, cyan field, rounded ends"))

    def test_negation(self):
        for word in ("no", "not", "without", "never"):
            self.assertIn("negation", self.rules(f"steel paddle, {word} glow"), word)
        self.assertNotIn("negation", self.rules("steel paddle, knotted cable, nothing else"))

    def test_hex(self):
        self.assertIn("hex", self.rules("steel paddle, #FF00FF background"))
        self.assertNotIn("hex", self.rules("steel paddle, magenta background"))

    def test_length_over_two_chunks(self):
        self.assertIn("length", self.rules(", ".join(["bold clean contour outlines"] * 40)))
        self.assertNotIn("length", self.rules(", ".join(["bold clean contour outlines"] * 6)))

    def test_prose_trips_every_rule(self):
        self.assertEqual(sorted(set(self.rules(" ".join([PROSE] * 6)))),
                         ["hex", "length", "negation", "sentence"])

    def test_feedback_caption(self):
        m = {"feedback": "thicker outlines, no orange", "feedback_map": {"positive": "thick outlines",
                                                                          "negative": "orange"}}
        self.assertEqual(artgen.feedback_caption(m),
                         'feedback: "thicker outlines, no orange" → +thick outlines / −orange')
        self.assertEqual(artgen.feedback_caption({"feedback": "more glow"}), "Feedback: more glow")


class ComfyLintGen(TmpCase):
    def setUp(self):
        super().setUp()
        self.fake = FakeComfy("ok", 1)
        self.addCleanup(self.fake.close)

    def gen(self, prompt, *extra):
        wf = self.write_graph(graph())
        return run(["--concepts-dir", str(self.concepts), "gen", "--backend", "comfy", "--workflow", wf,
                    "--issue", "t-1", "--prompt", prompt, "--comfy-url", self.fake.url, "--n", "1", *extra])

    def test_warns_and_still_generates(self):
        code, _, err = self.gen(PROSE)
        self.assertEqual(code, 0, err)
        self.assertIn("artgen: lint: sentence", err)
        self.assertIn("artgen: lint: negation", err)
        lint = self.meta()["lint"]
        self.assertEqual(sorted({f.split(":")[0] for f in lint}), ["hex", "negation", "sentence"])
        self.assertTrue((self.concepts / "t-1" / "round-1" / "v1.png").is_file())
        self.assertIn("lint: ", (self.concepts / "t-1" / "index.html").read_text())

    def test_clean_prompt_records_empty_lint(self):
        code, _, err = self.gen(SPRITE_PREAMBLE)
        self.assertEqual(code, 0, err)
        self.assertNotIn("lint", err)
        self.assertEqual(self.meta()["lint"], [])

    def test_strict_exits_before_generating(self):
        code, _, err = self.gen(PROSE, "--strict")
        self.assertEqual(code, 3)
        self.assertIn("--strict", err)
        self.assertEqual(self.fake.prompts, {})
        self.assertFalse((self.concepts / "t-1" / "round-1").exists())

    def test_strict_clean_prompt_generates(self):
        self.assertEqual(self.gen(SPRITE_PREAMBLE, "--strict")[0], 0)

    def test_feedback_map_on_meta_and_sheet(self):
        code, _, err = self.gen(SPRITE_PREAMBLE, "--feedback", "thicker outlines, no orange, less glow",
                                "--feedback-pos", "thick bold outlines", "--feedback-neg", "orange, glow")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.meta()["feedback_map"], {"positive": "thick bold outlines", "negative": "orange, glow"})
        sheet = (self.concepts / "t-1" / "index.html").read_text()
        self.assertIn("feedback: &quot;thicker outlines, no orange, less glow&quot; → +thick bold outlines / −orange, glow",
                      sheet)

    def test_ref_header_comment_never_reaches_clip(self):
        code, _, err = self.gen("# ref: /x/v2.png (same family)\n" + SPRITE_PREAMBLE)
        self.assertEqual(code, 0, err)
        sent = next(iter(self.fake.prompts.values()))["4"]["inputs"]["text"]
        self.assertEqual(sent, SPRITE_PREAMBLE)
        self.assertEqual(self.meta()["lint"], [])

    def test_strip_comment_lines_keeps_hex_lines(self):
        self.assertEqual(artgen.strip_comment_lines("# note\n#FF00FF ground\n  # x\npaddle"),
                         "#FF00FF ground\npaddle")

    def test_feedback_map_needs_feedback(self):
        self.assertEqual(self.gen(SPRITE_PREAMBLE, "--feedback-pos", "x")[0], 1)


class Img2ImgGen(TmpCase):
    """img2img: artgen:denoise (--denoise), the ref as the latent at an SDXL bucket size."""

    def setUp(self):
        super().setUp()
        self.fake = FakeComfy("ok", 1)
        self.addCleanup(self.fake.close)
        self.ref = self.tmp / "pick.png"
        Image.new("RGB", (160, 60), (120, 90, 200)).save(self.ref)

    def gen(self, *extra, g=None, ref=True):
        wf = self.write_graph(g or graph(size=False, ref=True, denoise=True), "img2img.json")
        refs = ["--ref", str(self.ref)] if ref else []
        return run(["--concepts-dir", str(self.concepts), "gen", "--backend", "comfy", "--workflow", wf,
                    "--issue", "t-1", "--prompt", "violet titanium brick", "--comfy-url", self.fake.url,
                    "--n", "2", *refs, *extra])

    def sent_denoise(self) -> list[float]:
        return [g["13"]["inputs"]["denoise"] for g in self.fake.prompts.values()]

    def test_denoise_fills_the_slot_and_is_recorded(self):
        code, _, err = self.gen("--denoise", "0.3")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.sent_denoise(), [0.3, 0.3])
        self.assertEqual(self.meta()["denoise"], 0.3)
        self.assertEqual(self.meta()["graph"]["13"]["inputs"]["denoise"], 0.3)

    def test_default_denoise_for_an_img2img_graph(self):
        self.assertEqual(self.gen()[0], 0)
        self.assertEqual(self.sent_denoise(), [artgen.DENOISE_DEFAULT] * 2)
        self.assertEqual(self.meta()["denoise"], 0.45)

    def test_out_of_range_denoise_is_refused_before_anything_runs(self):
        for bad in ("1.5", "-0.1"):
            code, _, err = self.gen("--denoise", bad)
            self.assertEqual(code, 1, bad)
            self.assertIn("--denoise must be between 0 and 1", err)
        self.assertEqual(self.fake.prompts, {})
        self.assertEqual(self.fake.uploads, [])

    def test_denoise_without_the_slot_names_it(self):
        code, _, err = self.gen("--denoise", "0.4", g=graph(ref=True))
        self.assertEqual(code, 1)
        self.assertIn("artgen:denoise", err)
        self.assertEqual(self.fake.prompts, {})

    def test_img2img_needs_a_ref(self):
        code, _, err = self.gen(ref=False)
        self.assertEqual(code, 1)
        self.assertIn("give --ref", err)

    def test_the_ref_is_snapped_to_the_sdxl_bucket_for_its_aspect(self):
        self.assertEqual(self.gen("--denoise", "0.5")[0], 0)
        rd = self.concepts / "t-1" / "round-1"
        with Image.open(rd / "ref.png") as im:
            self.assertEqual(im.size, (1536, 640))
        m = self.meta()
        self.assertEqual(m["size"], [1536, 640])
        self.assertEqual(m["ref_prep"]["resized"], [[160, 60], [1536, 640]])

    def test_ref_prep_grey_is_downgraded_to_auto_so_the_colour_is_kept(self):
        code, _, err = self.gen("--denoise", "0.3", "--ref-prep", "grey")
        self.assertEqual(code, 0, err)
        self.assertIn("--ref-prep grey is for ref-style rounds", err)
        with Image.open(self.concepts / "t-1" / "round-1" / "ref.png") as im:
            r, g, b = im.convert("RGB").getpixel((768, 320))
        self.assertGreater(b - g, 60, (r, g, b))  # still violet, not grey
        prep = self.meta()["ref_prep"]
        self.assertEqual((prep["mode"], prep["greyscale"], prep["requested"]), ("auto", False, "grey"))

    def test_ref_prep_none_is_kept_for_img2img(self):
        code, _, err = self.gen("--ref-prep", "none")
        self.assertEqual(code, 0, err)
        self.assertNotIn("warning: --ref-prep", err)
        self.assertEqual(self.meta()["ref_prep"]["mode"], "none")
        self.assertNotIn("requested", self.meta()["ref_prep"])

    def test_a_txt2img_graph_has_no_denoise_in_meta(self):
        code, _, err = run(["--concepts-dir", str(self.concepts), "gen", "--backend", "comfy",
                            "--workflow", self.write_graph(graph()), "--issue", "t-1", "--prompt", "p",
                            "--comfy-url", self.fake.url, "--n", "1"])
        self.assertEqual(code, 0, err)
        self.assertNotIn("denoise", self.meta())

    def test_comfy_info_lists_the_denoise_slot(self):
        wf = self.write_graph(graph(size=False, ref=True, denoise=True), "img2img.json")
        code, out, err = run(["comfy-info", "--workflow", wf, "--comfy-url", self.fake.url])
        self.assertEqual(code, 0, err)
        slots = json.loads(out)["slots"]
        self.assertEqual(slots["artgen:denoise"]["class_type"], "BasicScheduler")
        self.assertIn("artgen:ref", slots)


class OpenRouterRegression(TmpCase):
    """--backend omitted behaves exactly as before: same files, same meta keys, costs summed."""

    def setUp(self):
        super().setUp()
        png = base64.b64encode(png_bytes()).decode()

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length", 0)))
                body = json.dumps({"choices": [{"message": {"content": "here", "images": [
                    {"image_url": {"url": f"data:image/png;base64,{png}"}}]}}],
                    "usage": {"cost": 0.04}}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self._api, self._key = artgen.API, os.environ.get("OPENROUTER_API_KEY")
        artgen.API = f"http://127.0.0.1:{self.server.server_address[1]}"
        os.environ["OPENROUTER_API_KEY"] = "test"

    def tearDown(self):
        artgen.API = self._api
        if self._key is None:
            os.environ.pop("OPENROUTER_API_KEY", None)
        else:
            os.environ["OPENROUTER_API_KEY"] = self._key
        self.server.shutdown()
        self.server.server_close()

    def test_openrouter_refuses_denoise(self):
        code, _, err = run(["--concepts-dir", str(self.concepts), "gen", "--issue", "t-1",
                            "--model", "m", "--prompt", "p", "--denoise", "0.4"])
        self.assertEqual(code, 1)
        self.assertIn("--denoise only applies to --backend comfy", err)

    def test_openrouter_refuses_steps_cfg_and_refine(self):
        for extra, msg in ((["--steps", "40"], "--steps only applies to --backend comfy"),
                           (["--cfg", "7"], "--cfg only applies to --backend comfy"),
                           (["--refine", "variants"], "--refine rounds run on --backend comfy")):
            code, _, err = run(["--concepts-dir", str(self.concepts), "gen", "--issue", "t-1",
                                "--model", "m", "--prompt", "p", *extra])
            self.assertEqual(code, 1, extra)
            self.assertIn(msg, err)
        self.assertFalse((self.concepts / "t-1").exists())

    def test_openrouter_prompt_not_linted(self):
        code, _, err = run(["--concepts-dir", str(self.concepts), "gen", "--issue", "t-1",
                            "--model", "m", "--prompt", PROSE, "--n", "1"])
        self.assertEqual(code, 0, err)
        self.assertNotIn("lint", err)
        self.assertNotIn("lint", self.meta())

    def test_openrouter_round_unchanged(self):
        code, out, err = run(["--concepts-dir", str(self.concepts), "gen", "--issue", "t-1",
                              "--model", "google/gemini-2.5-flash-image", "--prompt", "p", "--n", "2"])
        self.assertEqual(code, 0, err)
        rd = self.concepts / "t-1" / "round-1"
        self.assertEqual(sorted(p.name for p in rd.iterdir()), ["meta.json", "v1.png", "v2.png"])
        m = self.meta()
        self.assertEqual(list(m), ["issue", "round", "model", "prompt", "feedback", "refs", "created",
                                   "cost_usd", "variations"])
        self.assertEqual(m["model"], "google/gemini-2.5-flash-image")
        self.assertEqual(m["cost_usd"], 0.08)
        self.assertEqual(sorted(m["variations"][0]), ["file", "size", "text", "usage", "v"])
        self.assertEqual(json.loads(out)["total_cost_usd"], 0.08)

    def test_model_still_required(self):
        code, _, err = run(["--concepts-dir", str(self.concepts), "gen", "--issue", "t-1", "--prompt", "p"])
        self.assertEqual(code, 1)
        self.assertIn("--model", err)

    def test_cost_mixes_backends(self):
        self.assertEqual(run(["--concepts-dir", str(self.concepts), "gen", "--issue", "t-1",
                              "--model", "m", "--prompt", "p", "--n", "1"])[0], 0)
        fake = FakeComfy()
        try:
            wf = self.tmp / "g.json"
            wf.write_text(json.dumps(graph()))
            self.assertEqual(run(["--concepts-dir", str(self.concepts), "gen", "--backend", "comfy",
                                  "--workflow", str(wf), "--issue", "t-1", "--prompt", "p", "--n", "1",
                                  "--comfy-url", fake.url])[0], 0)
        finally:
            fake.close()
        # an older meta.json without cost_usd at all
        old = self.concepts / "t-1" / "round-3"
        old.mkdir()
        (old / "meta.json").write_text(json.dumps({"issue": "t-1", "round": 3, "model": "x", "prompt": "p",
                                                   "created": "2026-01-01", "variations": []}))
        code, out, _ = run(["--concepts-dir", str(self.concepts), "cost", "--issue", "t-1"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out), {"issue": "t-1", "rounds": 3, "refine_rounds": 0,
                                           "total_cost_usd": 0.04})
        self.assertEqual(run(["--concepts-dir", str(self.concepts), "sheet", "--issue", "t-1"])[0], 0)


if __name__ == "__main__":
    unittest.main()


class RefPickTests(unittest.TestCase):
    """sim-7bu.2: reference choice for ref-style sprite rounds (brief ref -> family pick -> shipped PNG)."""

    MANIFEST = {"asset": [
        {"id": "old_bricks", "issue": "old-1", "source": "r1/v1",
         "files": ["assets/sprites/bricks/{ceramic,tungsten}_intact.png"]},
        {"id": "bricks", "issue": "brk-2",
         "source": "intact: ceramic=r2/v4 cells, tungsten=r4/v1; cracked: r4/v3",
         "files": ["assets/sprites/bricks/{ceramic,tungsten}_intact.png", "assets/sprites/bricks/tungsten_cracked.png"]},
        {"id": "paddle", "issue": "pad-3", "source": "prong=r2/v1 (right = mirror), field=r2/v4",
         "files": ["assets/sprites/paddle_prong_left.png", "assets/sprites/paddle_prong_right.png",
                   "assets/sprites/paddle_field.png"]},
        {"id": "ball", "issue": "ball-4", "source": "r2/v2", "files": ["assets/sprites/ball.png"]},
        {"id": "missing", "issue": "gone-5", "source": "r1/v1", "files": ["assets/sprites/bricks/not_on_disk.png"]},
    ]}

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.repo, self.concepts = self.tmp / "repo", self.tmp / "concepts"
        for f in ["bricks/ceramic_intact.png", "bricks/tungsten_intact.png", "bricks/tungsten_cracked.png",
                  "paddle_prong_left.png", "paddle_prong_right.png", "paddle_field.png", "ball.png"]:
            p = self.repo / "assets/sprites" / f
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(png_bytes())
        for issue, rnd, v in [("brk-2", 4, 1), ("brk-2", 2, 4), ("pad-3", 2, 1), ("ball-4", 2, 2)]:
            p = self.concepts / issue / f"round-{rnd}" / f"v{v}.png"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(png_bytes())

    def pick(self, asset, brief_ref=None):
        return artgen.pick_ref(asset, self.MANIFEST, self.repo, self.concepts, brief_ref)

    def test_brick_uses_the_family_full_size_pick(self):
        r = self.pick("assets/sprites/bricks/mystic_intact.png")
        # tungsten_intact has a full-size pick (r4/v1); ceramic's is a sheet crop ("cells") so it ranks lower
        self.assertEqual(r["ref"], str(self.concepts / "brk-2/round-4/v1.png"))
        self.assertEqual(r["shipped"], "assets/sprites/bricks/tungsten_intact.png")
        self.assertIn("full-size concept pick", r["reason"])

    def test_later_manifest_entry_wins(self):
        self.assertEqual(artgen.shipped_assets(self.MANIFEST, self.repo)["assets/sprites/bricks/tungsten_intact.png"]["issue"],
                         "brk-2")

    def test_cells_pick_falls_back_to_shipped_png(self):
        r = self.pick("assets/sprites/bricks/ceramic_intact.png")  # redo: itself excluded -> tungsten_intact
        self.assertEqual(r["shipped"], "assets/sprites/bricks/tungsten_intact.png")
        only_ceramic = {"asset": [self.MANIFEST["asset"][1] | {"files": ["assets/sprites/bricks/ceramic_intact.png"]}]}
        r = artgen.pick_ref("assets/sprites/bricks/x_intact.png", only_ceramic, self.repo, self.concepts)
        self.assertEqual(r["ref"], str(self.repo / "assets/sprites/bricks/ceramic_intact.png"))
        self.assertIn("shipped PNG", r["reason"])

    def test_pick_file_missing_on_disk_falls_back_to_shipped_png(self):
        (self.concepts / "pad-3/round-2/v1.png").unlink()
        r = self.pick("assets/sprites/paddle_prong_tip.png")
        self.assertEqual(r["ref"], str(self.repo / "assets/sprites/paddle_prong_right.png"))

    def test_flat_folder_needs_a_shared_name_token(self):
        r = self.pick("assets/sprites/paddle_cap.png")
        self.assertEqual(r["ref"], str(self.concepts / "pad-3/round-2/v1.png"))  # prong pick (prong= / bare match)
        self.assertIsNone(self.pick("assets/sprites/laser.png")["ref"])  # nothing named alike in sprites/

    def test_family_subfolder_counts_without_shared_tokens(self):
        self.assertIsNotNone(self.pick("assets/sprites/bricks/mystic.png")["ref"])

    def test_brief_ref_wins_and_none_opts_out(self):
        r = self.pick("assets/sprites/bricks/mystic_intact.png", brief_ref="assets/sprites/ball.png")
        self.assertEqual(r["ref"], str(self.repo / "assets/sprites/ball.png"))
        self.assertEqual(self.pick("assets/sprites/bricks/mystic_intact.png", brief_ref="none")["ref"], None)
        with self.assertRaises(SystemExit):
            self.pick("assets/sprites/bricks/x.png", brief_ref="nope.png")

    def test_concept_pick_parsing(self):
        e = {"source": "charge=r3/v2, reactor=r3/v5 cells, a/b/c=r1/v9"}
        self.assertEqual(artgen.concept_pick(e, "outline_charge.png"), (3, 2))
        self.assertIsNone(artgen.concept_pick(e, "outline_reactor.png"))
        self.assertEqual(artgen.concept_pick(e, "b_intact.png"), (1, 9))
        self.assertEqual(artgen.concept_pick({"source": "r4/v1"}, "frame_left.png"), (4, 1))
        self.assertIsNone(artgen.concept_pick({"source": "r1/v1 (a), r3/v2 (b)"}, "x.png"))

    def test_expand_braces(self):
        self.assertEqual(artgen.expand_braces("{a,b}_{x,y}.png"), ["a_x.png", "a_y.png", "b_x.png", "b_y.png"])

    def test_cli_prints_json(self):
        (self.repo / "art").mkdir()
        (self.repo / "art/manifest.toml").write_text(
            '[[asset]]\nid = "ball"\nissue = "ball-4"\nsource = "r2/v2"\nfiles = ["assets/sprites/ball.png"]\n')
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            artgen.main(["--concepts-dir", str(self.concepts), "ref-pick", "--asset", "assets/sprites/ball_glow.png",
                         "--repo", str(self.repo)])
        self.assertEqual(json.loads(buf.getvalue())["ref"], str(self.concepts / "ball-4/round-2/v2.png"))


class PinnedRefTests(RefPickTests):
    """sim-7bu.4: art.comfy.ref_image pins the reference ahead of the family pick; a brief ref: still wins."""

    def test_pinned_default_beats_family_but_not_brief(self):
        pin = "assets/sprites/ball.png"
        r = artgen.pick_ref("assets/sprites/bricks/mystic_intact.png", self.MANIFEST, self.repo, self.concepts,
                            default_ref=pin)
        self.assertEqual(r["ref"], str(self.repo / pin))
        self.assertIn("pinned", r["reason"])
        r = artgen.pick_ref("assets/sprites/bricks/mystic_intact.png", self.MANIFEST, self.repo, self.concepts,
                            brief_ref="none", default_ref=pin)
        self.assertIsNone(r["ref"])
        with self.assertRaises(SystemExit):
            artgen.pick_ref("assets/sprites/bricks/x.png", self.MANIFEST, self.repo, self.concepts,
                            default_ref="missing.png")


class AssetSourceTests(unittest.TestCase):
    """sim-7bu.7: the source image for "refine shipped art" is the asset's OWN pick, else its shipped PNG."""

    MANIFEST = {"asset": [
        {"id": "plates", "issue": "pl-1", "source": "r1/v1 (intact), r3/v2 (cracked)",
         "files": ["assets/b/{steel,clay}_intact.png", "assets/b/steel_cracked.png", "assets/b/glass_intact.png"],
         "processing": ["process round-1/v1.png -> steel_intact.png --bg flood --size 160x60",
                        "process round-3/v2.png -> steel_cracked.png --bg flood --size 160x60",
                        "recolor steel_intact.png -> clay_intact.png --color #ffac90 --strength 0.8",
                        "recolor clay_intact.png -> glass_intact.png --color #88ccff"]},
        {"id": "frame", "issue": "fr-2", "source": "r4/v1", "files": ["assets/frame.png"]},
        {"id": "old_ball", "issue": "ob-3", "source": "r1/v1", "files": ["assets/ball.png"]},
        {"id": "ball", "issue": "ba-4", "source": "ball=r2/v3 cells", "files": ["assets/ball.png"]},
        {"id": "solo", "issue": "so-5", "source": "see the beads comments", "files": ["assets/solo.png"]},
        {"id": "sibling", "issue": "sib-6", "source": "r1/v1", "files": ["assets/b/zinc_intact.png"]},
    ]}

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.repo, self.concepts = self.tmp / "repo", self.tmp / "concepts"
        for f in ["b/steel_intact.png", "b/clay_intact.png", "b/steel_cracked.png", "b/glass_intact.png",
                  "frame.png", "ball.png", "solo.png", "b/zinc_intact.png"]:
            p = self.repo / "assets" / f
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(png_bytes())
        for issue, rnd, v in [("pl-1", 1, 1), ("pl-1", 3, 2), ("fr-2", 4, 1), ("ob-3", 1, 1), ("so-5", 2, 2),
                              ("sib-6", 1, 1)]:
            p = self.concepts / issue / f"round-{rnd}" / f"v{v}.png"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(png_bytes())

    def src(self, asset):
        return artgen.asset_source(asset, self.MANIFEST, self.repo, self.concepts)

    def test_recipe_line_gives_its_own_pick_not_a_siblings(self):
        r = self.src("assets/b/steel_cracked.png")
        self.assertEqual((r["kind"], r["pick"]), ("pick", "r3/v2"))
        self.assertEqual(r["source"], str(self.concepts / "pl-1/round-3/v2.png"))
        self.assertIn("recipe", r["reason"])
        # ref-pick would have answered with a same-family OTHER asset; source never does
        self.assertEqual(self.src("assets/b/zinc_intact.png")["source"], str(self.concepts / "sib-6/round-1/v1.png"))

    def test_recolour_derived_follows_to_the_base_pick_with_the_steps(self):
        r = self.src("assets/b/glass_intact.png")
        self.assertEqual(r["source"], str(self.concepts / "pl-1/round-1/v1.png"))
        self.assertEqual(r["base"], "assets/b/steel_intact.png")
        self.assertEqual([(s["from"], s["to"], s["color"], s["strength"]) for s in r["recolor"]], [
            ("assets/b/steel_intact.png", "assets/b/clay_intact.png", "#ffac90", 0.8),
            ("assets/b/clay_intact.png", "assets/b/glass_intact.png", "#88ccff", 1.0)])
        self.assertIn("recolour of assets/b/steel_intact.png", r["reason"])

    def test_source_field_pick(self):
        r = self.src("assets/frame.png")
        self.assertEqual((r["kind"], r["source"]), ("pick", str(self.concepts / "fr-2/round-4/v1.png")))

    def test_latest_entry_wins_and_a_cells_crop_falls_back_to_shipped_png(self):
        r = self.src("assets/ball.png")  # ob-3's full-size r1/v1 is the OLD look; ba-4 reskinned it
        self.assertEqual((r["kind"], r["issue"]), ("shipped", "ba-4"))
        self.assertEqual(r["source"], str(self.repo / "assets/ball.png"))
        self.assertEqual(r["superseded"], ["ob-3"])

    def test_pick_json_for_a_single_file_entry(self):
        r = self.src("assets/solo.png")
        self.assertEqual(r["kind"], "shipped")  # no pick.json yet
        (self.concepts / "so-5" / "pick.json").write_text(json.dumps({"ref": "r2/v2", "file": "/elsewhere/v2.png"}))
        r = self.src("assets/solo.png")
        self.assertEqual((r["kind"], r["source"]), ("pick", str(self.concepts / "so-5/round-2/v2.png")))
        self.assertIn("pick.json", r["reason"])

    def test_pick_missing_on_disk_falls_back_and_drops_recolour(self):
        (self.concepts / "pl-1/round-1/v1.png").unlink()
        r = self.src("assets/b/clay_intact.png")
        self.assertEqual((r["kind"], r["source"], r["recolor"]), ("shipped", str(self.repo / "assets/b/clay_intact.png"), []))
        self.assertIn("not on disk", r["reason"])
        self.assertNotIn("base", r)

    def test_unknown_asset_is_an_error(self):
        with self.assertRaises(SystemExit):
            self.src("assets/nope.png")

    def test_cli_prints_json(self):
        (self.repo / "art").mkdir()
        (self.repo / "art/manifest.toml").write_text(
            '[[asset]]\nid = "frame"\nissue = "fr-2"\nsource = "r4/v1"\nfiles = ["assets/frame.png"]\n')
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            artgen.main(["--concepts-dir", str(self.concepts), "source", "--asset", "assets/frame.png",
                         "--repo", str(self.repo)])
        self.assertEqual(json.loads(buf.getvalue())["source"], str(self.concepts / "fr-2/round-4/v1.png"))


def keyed(border=(0, 255, 0), obj=(200, 40, 40), size=(80, 40), inner=None) -> Image.Image:
    """A `border`-coloured background with an `obj` rectangle inset by 10px (and an optional
    `inner` square in the middle of the object)."""
    im = Image.new("RGB", size, border)
    im.paste(obj, (10, 10, size[0] - 10, size[1] - 10))
    if inner:
        im.paste(inner, (size[0] // 2 - 4, size[1] // 2 - 4, size[0] // 2 + 4, size[1] // 2 + 4))
    return im


GREY = artgen.parse_hex(artgen.REF_BG_DEFAULT)


class RefPrepFunctions(unittest.TestCase):
    def test_green_key_border_flooded_to_light_grey(self):
        out, info = artgen.prep_ref(keyed((0, 255, 0)), "auto")
        self.assertEqual(out.getpixel((0, 0)), GREY)
        self.assertEqual(out.getpixel((79, 39)), GREY)
        self.assertEqual(out.getpixel((40, 20)), (200, 40, 40))
        self.assertEqual(info, {"mode": "auto", "key": "#00ff00", "greyscale": False, "bg": artgen.REF_BG_DEFAULT})

    def test_magenta_key_border_flooded(self):
        out, info = artgen.prep_ref(keyed((255, 0, 255)), "auto")
        self.assertEqual(out.getpixel((2, 2)), GREY)
        self.assertEqual(info["key"], "#ff00ff")

    def test_muted_generated_green_counts_as_key(self):
        # what the sim-usq.1 r4/v2 family reference's #00FF00 key actually came back as
        out, info = artgen.prep_ref(keyed((109, 159, 101)), "auto")
        self.assertEqual(info["key"], "#00ff00")
        self.assertEqual(out.getpixel((0, 0)), GREY)

    def test_non_key_borders_untouched(self):
        for border in [(254, 254, 254), (30, 40, 80), (0, 128, 128), (128, 128, 0), (120, 120, 120)]:
            src = keyed(border)
            out, info = artgen.prep_ref(src, "auto")
            self.assertIsNone(info["key"], border)
            self.assertEqual(out.tobytes(), src.tobytes(), border)

    def test_key_colour_inside_the_object_stays(self):
        out, _ = artgen.prep_ref(keyed((0, 255, 0), inner=(0, 255, 0)), "auto")
        self.assertEqual(out.getpixel((40, 20)), (0, 255, 0))
        self.assertEqual(out.getpixel((0, 0)), GREY)

    def test_object_touching_part_of_the_border_still_detected(self):
        im = keyed((0, 255, 0))
        im.paste((200, 40, 40), (0, 10, 30, 30))  # the object runs off the left edge
        out, info = artgen.prep_ref(im, "auto")
        self.assertEqual(info["key"], "#00ff00")
        self.assertEqual(out.getpixel((0, 20)), (200, 40, 40))
        self.assertEqual(out.getpixel((0, 0)), GREY)

    def test_wide_plate_with_key_only_in_the_corners_detected(self):
        # like the sim-usq.1 r4/v2 family ref: the plate runs off three edges, key at the corners
        im = Image.new("RGB", (100, 40), (109, 159, 101))
        im.paste((200, 40, 40), (4, 0, 96, 40))
        im.paste((200, 40, 40), (0, 4, 100, 36))
        out, info = artgen.prep_ref(im, "auto")
        self.assertEqual(info["key"], "#00ff00")
        self.assertEqual(out.getpixel((0, 0)), GREY)
        self.assertEqual(out.getpixel((99, 39)), GREY)
        self.assertEqual(out.getpixel((50, 0)), (200, 40, 40))

    def test_one_keyed_corner_is_not_enough(self):
        im = Image.new("RGB", (100, 40), (200, 40, 40))
        im.paste((0, 255, 0), (0, 0, 6, 6))
        self.assertIsNone(artgen.prep_ref(im, "auto")[1]["key"])

    def test_grey_mode_floods_then_greyscales(self):
        out, info = artgen.prep_ref(keyed((0, 255, 0)), "grey")
        self.assertEqual(info["greyscale"], True)
        self.assertEqual(info["key"], "#00ff00")
        self.assertEqual(out.getpixel((0, 0)), GREY)  # a grey stays the same grey
        r, g, b = out.getpixel((40, 20))
        self.assertTrue(r == g == b)

    def test_grey_mode_without_key_only_greyscales(self):
        out, info = artgen.prep_ref(keyed((254, 254, 254)), "grey")
        self.assertIsNone(info["key"])
        self.assertEqual(out.getpixel((0, 0)), (254, 254, 254))
        r, g, b = out.getpixel((40, 20))
        self.assertTrue(r == g == b)

    def test_none_mode_is_as_is(self):
        src = keyed((0, 255, 0))
        out, info = artgen.prep_ref(src, "none")
        self.assertIs(out, src)
        self.assertEqual(info, {"mode": "none", "key": None, "greyscale": False})

    def test_custom_keys_and_bg(self):
        src = keyed((0, 0, 255))
        self.assertIsNone(artgen.prep_ref(src, "auto")[1]["key"])  # blue isn't a default key
        out, info = artgen.prep_ref(src, "auto", keys=[(0, 0, 255)], bg=(40, 40, 40))
        self.assertEqual(info["key"], "#0000ff")
        self.assertEqual(out.getpixel((0, 0)), (40, 40, 40))

    def test_transparent_border_is_not_a_key(self):
        im = keyed((0, 255, 0)).convert("RGBA")
        im.putalpha(Image.new("L", im.size, 0))
        self.assertIsNone(artgen.prep_ref(im, "auto")[1]["key"])

    def test_rgba_key_border_flooded_opaque(self):
        out, _ = artgen.prep_ref(keyed((0, 255, 0)).convert("RGBA"), "grey")
        self.assertEqual(out.mode, "RGBA")
        self.assertEqual(out.getpixel((0, 0)), GREY + (255,))


class RefPrepGen(TmpCase):
    def setUp(self):
        super().setUp()
        self.fake = None

    def tearDown(self):
        if self.fake:
            self.fake.close()

    gen = ComfyGen.gen

    def write_keyed(self, border=(0, 255, 0)):
        src = self.tmp / "keyed.png"
        keyed(border).save(src)
        return str(src)

    def uploaded_ref(self) -> Image.Image:
        body = next(b for _, b in self.fake.uploads if b'-ref.png"' in b)
        start = body.index(b"\x89PNG")
        return Image.open(io.BytesIO(body[start:]))

    def test_default_is_auto_and_recorded(self):
        code, _, err = self.gen("--n", "1", "--ref", self.write_keyed(), g=graph(ref=True))
        self.assertEqual(code, 0, err)
        prep = self.meta()["ref_prep"]
        self.assertEqual((prep["mode"], prep["key"], prep["greyscale"]), ("auto", "#00ff00", False))
        self.assertEqual(self.uploaded_ref().convert("RGB").getpixel((0, 0)), GREY)
        with Image.open(self.concepts / "t-1" / "round-1" / "ref.png") as im:
            self.assertEqual(im.convert("RGB").getpixel((0, 0)), GREY)  # the sheet shows what was sent

    def test_each_mode_on_the_wire(self):
        for rnd, mode in enumerate(("auto", "grey", "none"), start=1):
            code, _, err = self.gen("--n", "1", "--ref", self.write_keyed(), "--ref-prep", mode, g=graph(ref=True))
            self.assertEqual(code, 0, err)
            self.assertEqual(self.meta(rnd=rnd)["ref_prep"]["mode"], mode)
        sent = [Image.open(io.BytesIO(b[b.index(b"\x89PNG"):])).convert("RGB")
                for _, b in self.fake.uploads if b'-ref.png"' in b]
        self.assertEqual([im.getpixel((0, 0)) for im in sent], [GREY, GREY, (0, 255, 0)])
        self.assertEqual(sent[0].getpixel((40, 20)), (200, 40, 40))
        r, g, b = sent[1].getpixel((40, 20))
        self.assertTrue(r == g == b)

    def test_ref_key_and_bg_flags(self):
        code, _, err = self.gen("--n", "1", "--ref", self.write_keyed((0, 0, 255)), "--ref-key", "#0000ff",
                                "--ref-bg", "#202020", g=graph(ref=True))
        self.assertEqual(code, 0, err)
        self.assertEqual(self.meta()["ref_prep"]["key"], "#0000ff")
        self.assertEqual(self.uploaded_ref().convert("RGB").getpixel((0, 0)), (32, 32, 32))

    def test_no_ref_no_ref_prep_in_meta(self):
        code, _, err = self.gen("--n", "1", g=graph())
        self.assertEqual(code, 0, err)
        self.assertNotIn("ref_prep", self.meta())

    def test_ref_prep_rejected_for_openrouter(self):
        code, _, err = run(["--concepts-dir", str(self.concepts), "gen", "--model", "m", "--issue", "t-1",
                            "--prompt", "p", "--ref-prep", "grey"])
        self.assertEqual(code, 1)
        self.assertIn("--ref-prep only applies to --backend comfy", err)


class SamplerSlot(unittest.TestCase):
    """artgen:sampler (--steps/--cfg): multi-slot titles, split samplers, clear errors."""

    def test_one_ksampler_carries_seed_and_sampler(self):
        filled, _ = artgen.fill_slots(graph(sampler=True), {"prompt": "p", "seed": 5, "steps": 42, "cfg": 7.5})
        ins = filled["7"]["inputs"]
        self.assertEqual((ins["seed"], ins["steps"], ins["cfg"]), (5, 42, 7.5))
        self.assertIsInstance(ins["steps"], int)
        self.assertEqual(artgen.find_slots(graph(sampler=True))["sampler"], "7")

    def test_split_sampler_steps_and_cfg_go_to_their_own_nodes(self):
        g = graph(size=False, ref=True, denoise=True, sampler=True)
        filled, _ = artgen.fill_slots(g, {"prompt": "p", "seed": 1, "ref": "r.png", "denoise": 0.3,
                                          "steps": 60, "cfg": 8.0})
        self.assertEqual(filled["13"]["inputs"], {"scheduler": "karras", "steps": 60, "denoise": 0.3})
        self.assertEqual(filled["14"]["inputs"]["cfg"], 8.0)
        self.assertEqual(filled["7"]["inputs"]["steps"], 30)  # not a sampler slot here
        self.assertEqual(artgen.slot_nodes(g)["sampler"], ["13", "14"])
        self.assertEqual(artgen.sampler_settings(g), {"steps": 30, "cfg": 10.0})

    def test_steps_without_a_sampler_slot_is_named(self):
        for key in ("steps", "cfg"):
            with self.assertRaises(artgen.SlotError) as cm:
                artgen.fill_slots(graph(), {"prompt": "p", "seed": 1, key: 30})
            self.assertIn("artgen:sampler", str(cm.exception))
            self.assertIn(f"--{key}", str(cm.exception))

    def test_sampler_node_without_the_input_is_named(self):
        g = graph(sampler=True)
        del g["7"]["inputs"]["cfg"]
        with self.assertRaises(artgen.SlotError) as cm:
            artgen.fill_slots(g, {"prompt": "p", "seed": 1, "cfg": 7.0})
        self.assertIn("'cfg' input", str(cm.exception))

    def test_unknown_slot_in_a_title_list_is_named(self):
        g = graph()
        g["7"]["_meta"]["title"] = "artgen:seed,smapler"
        with self.assertRaises(artgen.SlotError) as cm:
            artgen.find_slots(g)
        self.assertIn("artgen:smapler", str(cm.exception))

    def test_single_slots_still_may_not_repeat(self):
        g = graph(sampler=True)
        g["4"]["_meta"]["title"] = "artgen:prompt,seed"
        with self.assertRaises(artgen.SlotError) as cm:
            artgen.find_slots(g)
        self.assertIn("artgen:seed appears on more than one node", str(cm.exception))


class SamplerGen(TmpCase):
    def setUp(self):
        super().setUp()
        self.fake = FakeComfy("ok", 1)
        self.addCleanup(self.fake.close)

    def gen(self, *extra, g=None, url=None):
        wf = self.write_graph(g or graph(sampler=True))
        return run(["--concepts-dir", str(self.concepts), "gen", "--backend", "comfy", "--workflow", wf,
                    "--issue", "t-1", "--prompt", "a steel paddle", "--comfy-url", url or self.fake.url,
                    "--n", "2", *extra])

    def test_steps_and_cfg_on_the_wire_and_in_meta(self):
        code, _, err = self.gen("--steps", "64", "--cfg", "7.5")
        self.assertEqual(code, 0, err)
        sent = [(g["7"]["inputs"]["steps"], g["7"]["inputs"]["cfg"]) for g in self.fake.prompts.values()]
        self.assertEqual(sent, [(64, 7.5), (64, 7.5)])
        meta = self.meta()
        self.assertEqual((meta["steps"], meta["cfg"]), (64, 7.5))
        self.assertEqual(meta["graph"]["7"]["inputs"]["steps"], 64)
        self.assertIn("steps: 64 · cfg: 7.5", (self.concepts / "t-1" / "index.html").read_text())

    def test_meta_records_the_graphs_own_settings_without_flags(self):
        self.assertEqual(self.gen()[0], 0)
        self.assertEqual((self.meta()["steps"], self.meta()["cfg"]), (30, 6.5))

    def test_out_of_range_values_are_refused_before_anything_runs(self):
        for extra, msg in ((["--steps", "0"], "--steps must be between 1 and 200"),
                           (["--steps", "201"], "--steps must be between 1 and 200"),
                           (["--cfg", "0"], "--cfg must be above 0 and at most 30"),
                           (["--cfg", "30.5"], "--cfg must be above 0 and at most 30")):
            code, _, err = self.gen(*extra, url="http://127.0.0.1:9")
            self.assertEqual(code, 1, extra)
            self.assertIn(msg, err)
        self.assertEqual(self.fake.prompts, {})
        self.assertFalse((self.concepts / "t-1").exists())

    def test_a_graph_without_the_slot_is_refused_before_anything_runs(self):
        code, _, err = self.gen("--steps", "40", g=graph(), url="http://127.0.0.1:9")
        self.assertEqual(code, 1)
        self.assertIn("artgen:sampler", err)
        self.assertNotIn("unreachable", err.lower())
        self.assertFalse((self.concepts / "t-1").exists())

    def test_comfy_info_lists_every_sampler_node(self):
        wf = self.write_graph(graph(size=False, ref=True, denoise=True, sampler=True))
        code, out, err = run(["comfy-info", "--comfy-url", self.fake.url, "--workflow", wf])
        self.assertEqual(code, 0, err)
        info = json.loads(out)
        nodes = info["slots"]["artgen:sampler"]["nodes"]
        self.assertEqual([n["class_type"] for n in nodes], ["BasicScheduler", "CFGGuider"])
        self.assertEqual(info["slots"]["artgen:denoise"]["node"], "13")
        self.assertEqual(info["sampler"], {"steps": 30, "cfg": 10.0})


class RefineGen(TmpCase):
    """--refine refine|variants: img2img rounds of an existing image, marked in meta and on the sheet."""

    def setUp(self):
        super().setUp()
        self.fake = FakeComfy("ok", 1)
        self.addCleanup(self.fake.close)
        self.ref = self.tmp / "v2.png"
        Image.new("RGB", (160, 60), (120, 90, 200)).save(self.ref)

    def gen(self, *extra, g=None):
        wf = self.write_graph(g or graph(size=False, ref=True, denoise=True, sampler=True), "img2img.json")
        return run(["--concepts-dir", str(self.concepts), "gen", "--backend", "comfy", "--workflow", wf,
                    "--issue", "t-1", "--prompt", "violet titanium brick", "--comfy-url", self.fake.url,
                    "--n", "2", "--ref", str(self.ref), *extra])

    def test_variants_round_recorded_and_source_on_the_sheet(self):
        code, _, err = self.gen("--refine", "variants", "--refine-from", "r3/v2",
                                "--denoise", "0.3", "--steps", "60", "--cfg", "9")
        self.assertEqual(code, 0, err)
        meta = self.meta()
        self.assertEqual(meta["refine"], {"mode": "variants", "from": "r3/v2"})
        self.assertEqual((meta["denoise"], meta["steps"], meta["cfg"]), (0.3, 60, 9.0))
        sent = list(self.fake.prompts.values())
        self.assertEqual([g["13"]["inputs"]["steps"] for g in sent], [60, 60])
        self.assertEqual([g["14"]["inputs"]["cfg"] for g in sent], [9.0, 9.0])
        sheet = (self.concepts / "t-1" / "index.html").read_text()
        self.assertIn("variants of r3/v2 · denoise 0.3, steps 60, cfg 9.0", sheet)
        self.assertIn("<figure class=src><a class=img href='round-1/ref.png'>", sheet)
        self.assertLess(sheet.index("figure class=src"), sheet.index("alt='r1/v1'"))

    def test_refine_from_defaults_to_the_ref_path(self):
        self.assertEqual(self.gen("--refine", "refine")[0], 0)
        self.assertEqual(self.meta()["refine"], {"mode": "refine", "from": str(self.ref)})

    def test_a_plain_round_has_no_refine_and_no_source_figure(self):
        self.assertEqual(self.gen()[0], 0)
        self.assertNotIn("refine", self.meta())
        self.assertNotIn("figure class=src", (self.concepts / "t-1" / "index.html").read_text())

    def test_refine_needs_an_img2img_graph(self):
        code, _, err = self.gen("--refine", "refine", g=graph(ref=True, sampler=True))
        self.assertEqual(code, 1)
        self.assertIn("need an img2img workflow", err)
        self.assertEqual(self.fake.prompts, {})

    def test_cost_counts_refine_rounds_apart_from_max_rounds(self):
        self.assertEqual(self.gen()[0], 0)
        self.assertEqual(self.gen("--refine", "variants", "--refine-from", "r1/v1")[0], 0)
        self.assertEqual(self.gen("--refine", "refine", "--refine-from", "r2/v2")[0], 0)
        code, out, _ = run(["--concepts-dir", str(self.concepts), "cost", "--issue", "t-1"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out), {"issue": "t-1", "rounds": 1, "refine_rounds": 2, "total_cost_usd": 0.0})

    def test_refine_from_needs_refine(self):
        code, _, err = self.gen("--refine-from", "r3/v2")
        self.assertEqual(code, 1)
        self.assertIn("give --refine refine|variants too", err)



# ---------------------------------------------------------------- 9-slice

def slice_frame(w=64, h=64, inset=16, line=6):
    """A 9-slice frame: a light line along every edge, a rivet inside each
    corner, a flat dark centre."""
    from PIL import ImageDraw
    img = Image.new("RGBA", (w, h), (40, 48, 60, 255))
    d = ImageDraw.Draw(img)
    for i in range(line):
        d.rectangle((i, i, w - 1 - i, h - 1 - i), outline=(200, 208, 218, 255))
    o = line + 2
    for x, y in ((o, o), (w - o - 4, o), (o, h - o - 4), (w - o - 4, h - o - 4)):
        d.rectangle((x, y, x + 3, y + 3), fill=(127, 147, 168, 255))
    assert o + 4 <= inset
    return img


INSETS = (16, 16, 16, 16)


class SliceChecks(unittest.TestCase):
    def names(self, img, ins=INSETS, **kw):
        return [p.split(":")[0] for p in artgen.slice_problems(img, ins, **kw)]

    def test_a_good_frame_passes(self):
        self.assertEqual(artgen.slice_problems(slice_frame(), INSETS), [])

    def test_a_transparent_centre_counts_as_flat(self):
        img = slice_frame()
        # Transparent pixels with different RGB underneath.
        for x in range(16, 48):
            for y in range(16, 48):
                img.putpixel((x, y), (x * 5 % 256, y * 3 % 256, 7, 0))
        self.assertEqual(artgen.slice_problems(img, INSETS), [])

    def test_a_gradient_centre_fails_the_centre_check(self):
        img = slice_frame()
        for x in range(16, 48):
            for y in range(16, 48):
                img.putpixel((x, y), (40 + (x - 16) * 5,) * 3 + (255,))
        self.assertEqual(self.names(img), ["centre"])

    def test_insets_that_do_not_fit_fail_alone(self):
        problems = artgen.slice_problems(slice_frame(24, 24, inset=8, line=2), INSETS)
        self.assertEqual(len(problems), 1)
        self.assertIn("don't fit a 24x24 image", problems[0])
        # Equal to l+r is not larger than it.
        self.assertEqual(self.names(slice_frame(32, 64, inset=8, line=2)), ["insets"])

    def test_an_empty_corner_fails_the_corner_check_naming_it(self):
        img = slice_frame()
        for x in range(16):
            for y in range(16):
                img.putpixel((x, y), (0, 0, 0, 0))
        problems = artgen.slice_problems(img, INSETS)
        self.assertIn("corners: top-left corner has no opaque line pixels", problems)
        self.assertEqual(len([p for p in problems if p.startswith("corners")]), 1)

    def test_a_side_that_changes_along_its_axis_fails_unless_tiled(self):
        img = slice_frame()
        for x in range(16, 48, 4):  # rivets along the top side
            img.putpixel((x, 10), (255, 0, 0, 255))
        self.assertEqual(self.names(img), ["sides"])
        self.assertIn("top side", artgen.slice_problems(img, INSETS)[0])
        self.assertEqual(artgen.slice_problems(img, INSETS, tile_sides=True), [])

    def test_odd_sizes_and_insets_fail_the_even_check(self):
        self.assertEqual(self.names(slice_frame(65, 64)), ["even"])
        self.assertEqual(self.names(slice_frame(), (15, 16, 16, 16)), ["even"])


class SliceCli(TmpCase):
    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        code = 0
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                artgen.main(list(argv))
            except SystemExit as e:
                code = e.code or 0
        return code, out.getvalue(), err.getvalue()

    def save(self, img, name):
        p = self.tmp / name
        img.save(p)
        return str(p)

    def test_verify_slice_exit_codes(self):
        code, out, _ = self.run_cli("verify", self.save(slice_frame(), "good.png"), "--slice", "16,16,16,16")
        self.assertEqual(code, 0, out)
        self.assertEqual(json.loads(out)["problems"], [])
        bad = slice_frame()
        bad.paste((90, 90, 90, 255), (16, 16, 32, 48))
        code, out, _ = self.run_cli("verify", self.save(bad, "bad.png"), "--slice", "16,16,16,16")
        self.assertEqual(code, 1)
        self.assertTrue(json.loads(out)["problems"][0].startswith("centre:"))

    def test_bad_slice_argument(self):
        code, _, err = self.run_cli("verify", self.save(slice_frame(), "g.png"), "--slice", "16,16")
        self.assertEqual(code, 1)
        self.assertIn("l,t,r,b", err)

    def test_process_slice_pads_odd_sizes_in_the_centre_and_keeps_the_edges(self):
        src = slice_frame(65, 63)
        code, out, _ = self.run_cli("process", self.save(src, "odd.png"), str(self.tmp / "even.png"),
                                    "--bg", "none", "--slice", "16,16,16,16")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["size"], [66, 64])
        with Image.open(self.tmp / "even.png") as f:
            even = f.convert("RGBA")
        self.assertEqual(artgen.slice_problems(even, INSETS), [])
        # The corners are exactly the source's.
        for box_src, box_out in (((0, 0, 16, 16), (0, 0, 16, 16)), ((49, 47, 65, 63), (50, 48, 66, 64))):
            self.assertEqual(src.crop(box_src).tobytes(), even.crop(box_out).tobytes())

    def test_process_slice_rejects_trim_and_insets_that_do_not_fit(self):
        p = self.save(slice_frame(), "g.png")
        code, _, err = self.run_cli("process", p, str(self.tmp / "o.png"), "--bg", "none", "--trim", "--slice", "16,16,16,16")
        self.assertEqual(code, 1)
        self.assertIn("--trim", err)
        code, _, err = self.run_cli("process", p, str(self.tmp / "o.png"), "--bg", "none", "--slice", "40,16,40,16")
        self.assertEqual(code, 1)
        self.assertIn("don't fit", err)

    def test_slice_preview_writes_one_sheet_of_three_sizes_by_three_scales(self):
        p = self.save(slice_frame(), "good.png")
        code, out, _ = self.run_cli("--concepts-dir", str(self.concepts), "slice-preview", p, "--slice", "16,16,16,16")
        self.assertEqual(code, 0)
        info = json.loads(out)
        self.assertEqual(Path(info["output"]), self.concepts / "_slice" / "good.png")
        self.assertEqual(info["sizes"], [[240, 56], [300, 500], [600, 120]])
        self.assertEqual(info["ui_scales"], [1.0, 1.25, 1.5])
        with Image.open(info["output"]) as sheet:
            # Wide enough for the 600-px card at 1.5 plus the other two columns.
            self.assertGreater(sheet.width, 600 * 1.5 + 600 * 1.25 + 600)

    def test_rendered_corners_are_the_same_size_at_a_scale(self):
        img = slice_frame()
        for scale in (1.0, 1.25, 1.5):
            sizes = set()
            for _, node in artgen.SLICE_PREVIEW_SIZES:
                cell = artgen.render_slice(img, INSETS, node, scale)
                self.assertEqual(cell.size, (round(node[0] * scale), round(node[1] * scale)))
                # The line is 6 px at 2x: 3 logical px, times the UiScale.
                alpha = cell.getchannel("A")
                row = [cell.getpixel((x, cell.height // 2))[0] for x in range(12)]
                sizes.add(sum(1 for v in row if v > 120))
                self.assertEqual(alpha.getextrema(), (255, 255))
            self.assertEqual(len(sizes), 1, f"line width varies at UiScale {scale}: {sizes}")
