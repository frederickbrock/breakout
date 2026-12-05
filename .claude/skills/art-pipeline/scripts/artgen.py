#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = ["pillow>=10"]
# ///
"""artgen — concept generation and asset processing for the art-pipeline team.

Only needs Python 3.10+ and Pillow (stdlib urllib for HTTP). Run with
`python3 artgen.py ...` or `uv run artgen.py ...`.

  models                     list OpenRouter models that can output images
  gen    --issue ID ...      generate one concept round (N variations) + rebuild sheet
                             (--backend openrouter [default] or --backend comfy --workflow F)
  comfy-info [--workflow F]  models the local ComfyUI reports; artgen:* slots in a workflow
  ref-pick --asset PATH      choose the --ref for a ref-style sprite round (from art/manifest.toml)
  source --asset PATH        the image a refine of a shipped asset starts from (its own pick, else the PNG)
  sheet  --issue ID          rebuild <concepts>/<ID>/index.html
  pick   --issue ID r2/v3    record the chosen concept (shown on the sheet)
  cost   --issue ID          total OpenRouter spend for an issue
  process IN OUT --size WxH  background removal, trim, fit to exact size
  recolor IN OUT --color HEX tint a (greyscale-ish) sprite into a colour variant
  pack   OUT FRAME...        grid sprite sheet + OUT.json layout (TextureAtlasLayout::from_grid)
  verify FILE --size WxH     check dimensions / alpha / file size; exit 1 on failure
                             (--slice l,t,r,b: also the 9-slice checks)
  slice-preview IMG --slice l,t,r,b
                             render a 9-slice frame at the look-check sizes × UiScales
                             into one contact-sheet PNG

Concepts dir: --concepts-dir, else $ART_CONCEPTS_DIR, else ./art/concepts.
API key: $OPENROUTER_API_KEY (OpenRouter only).
ComfyUI: --comfy-url, else $COMFYUI_URL, else http://127.0.0.1:8188.
"""
from __future__ import annotations

import argparse
import base64
import html
import io
import json
import mimetypes
import os
import random
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageOps, ImageStat

API = "https://openrouter.ai/api/v1"
COMFY_DEFAULT_URL = "http://127.0.0.1:8188"
POLL_INTERVAL = 1.0  # seconds between /history polls (tests shrink it)


def die(msg: str, code: int = 1):
    print(f"artgen: {msg}", file=sys.stderr)
    sys.exit(code)


def concepts_dir(args) -> Path:
    d = getattr(args, "concepts_dir", None) or os.environ.get("ART_CONCEPTS_DIR") or "art/concepts"
    return Path(d).expanduser().resolve()


def parse_size(s: str) -> tuple[int, int]:
    m = re.fullmatch(r"(\d+)[xX](\d+)", s)
    if not m:
        die(f"bad size {s!r}, expected WxH")
    return int(m[1]), int(m[2])


def parse_hex(s: str) -> tuple[int, int, int]:
    s = s.lstrip("#")
    if len(s) != 6:
        die(f"bad colour {s!r}, expected #rrggbb")
    return tuple(int(s[i : i + 2], 16) for i in (0, 2, 4))  # type: ignore[return-value]


# ---------------------------------------------------------------- OpenRouter

def _request(method: str, path: str, body: dict | None = None, timeout: int = 180) -> dict:
    key = os.environ.get("OPENROUTER_API_KEY")
    if not key and path != "/models":
        die("OPENROUTER_API_KEY is not set")
    req = urllib.request.Request(
        API + path,
        method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={
            "Content-Type": "application/json",
            "X-Title": "artgen",
            **({"Authorization": f"Bearer {key}"} if key else {}),
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"HTTP {e.code}: {e.read().decode(errors='replace')[:500]}") from None


def cmd_models(args):
    data = _request("GET", "/models")["data"]
    rows = []
    for m in data:
        out = (m.get("architecture") or {}).get("output_modalities") or []
        if "image" in out:
            p = m.get("pricing") or {}
            rows.append((m["id"], p.get("image", "?"), p.get("prompt", "?"), m.get("name", "")))
    for r in sorted(rows):
        print(f"{r[0]:50}  image={r[1]:<12} prompt/tok={r[2]:<12} {r[3]}")


def _data_url(path: Path) -> str:
    mime = mimetypes.guess_type(path.name)[0] or "image/png"
    return f"data:{mime};base64,{base64.b64encode(path.read_bytes()).decode()}"


def _generate_one(model: str, prompt: str, refs: list[Path], retries: int = 2) -> tuple[bytes, dict]:
    content: list[dict] = [{"type": "text", "text": prompt}]
    content += [{"type": "image_url", "image_url": {"url": _data_url(p)}} for p in refs]
    body = {
        "model": model,
        "messages": [{"role": "user", "content": content}],
        "modalities": ["image", "text"],
        "usage": {"include": True},
    }
    last = ""
    for attempt in range(retries + 1):
        try:
            resp = _request("POST", "/chat/completions", body)
            msg = resp["choices"][0]["message"]
            images = msg.get("images") or []
            if images:
                url = images[0]["image_url"]["url"]
                b64 = url.split(",", 1)[1] if url.startswith("data:") else None
                raw = base64.b64decode(b64) if b64 else urllib.request.urlopen(url, timeout=60).read()
                return raw, {"usage": resp.get("usage") or {}, "text": msg.get("content") or ""}
            last = f"no image in response; text={str(msg.get('content'))[:200]!r}"
        except (RuntimeError, KeyError, IndexError, urllib.error.URLError) as e:
            last = str(e)
        time.sleep(2 * (attempt + 1))
    raise RuntimeError(last)


# ---------------------------------------------------------------- ComfyUI

SLOTS = ("prompt", "negative", "seed", "size", "control", "ref", "denoise", "sampler", "output")
# Slots that may sit on several nodes: a split sampler keeps steps (BasicScheduler)
# and cfg (CFGGuider) on different nodes. Every other slot is one node.
MULTI_SLOTS = ("sampler",)
# img2img: how far from the ref image to move (0 keeps it, 1 ignores it).
DENOISE_DEFAULT = 0.45
# --steps / --cfg bounds: wide enough for any SDXL use, narrow enough to catch a typo.
STEPS_RANGE = (1, 200)
CFG_RANGE = (0.0, 30.0)
REQUIRED_SLOTS = ("prompt", "seed")
# SDXL's ~1 MP training buckets (W, H).
SDXL_BUCKETS = [
    (1024, 1024), (1152, 896), (896, 1152), (1216, 832), (832, 1216),
    (1344, 768), (768, 1344), (1536, 640), (640, 1536),
]


class SlotError(ValueError):
    """The workflow graph and the supplied values don't fit the artgen:* slot convention."""


class ComfyUnreachable(RuntimeError):
    pass


def comfy_url(args) -> str:
    return (getattr(args, "comfy_url", None) or os.environ.get("COMFYUI_URL") or COMFY_DEFAULT_URL).rstrip("/")


def load_workflow(path: str | Path) -> dict:
    p = Path(path).expanduser()
    if not p.is_file():
        die(f"workflow not found: {p}")
    try:
        g = json.loads(p.read_text())
    except json.JSONDecodeError as e:
        die(f"workflow {p} is not valid JSON: {e}")
    if not isinstance(g, dict) or "nodes" in g or not all(isinstance(n, dict) and "class_type" in n for n in g.values()):
        die(f"{p} is not an API-format workflow; in ComfyUI use Workflow → Export (API)")
    return g


def slot_nodes(graph: dict) -> dict[str, list[str]]:
    """Map slot name → node ids for every node titled `artgen:<slot>[,<slot>...]`
    (plus a lone untitled SaveImage as output). A node can hold several slots
    (`artgen:seed,sampler` on a KSampler); only MULTI_SLOTS may span several nodes."""
    slots: dict[str, list[str]] = {}
    for nid, node in graph.items():
        title = ((node.get("_meta") or {}).get("title") or "").strip()
        if not title.startswith("artgen:"):
            continue
        for name in (n.strip() for n in title[len("artgen:"):].split(",")):
            if name not in SLOTS:
                raise SlotError(f"unknown slot 'artgen:{name}' in title {title!r} on node {nid} "
                                f"(known: {', '.join('artgen:' + s for s in SLOTS)})")
            if name in slots and name not in MULTI_SLOTS:
                raise SlotError(f"slot artgen:{name} appears on more than one node ({slots[name][0]}, {nid})")
            slots.setdefault(name, []).append(nid)
    if "output" not in slots:
        saves = [nid for nid, n in graph.items() if n.get("class_type") == "SaveImage"]
        if len(saves) == 1:
            slots["output"] = saves
    return slots


def find_slots(graph: dict) -> dict[str, str]:
    """Map slot name → node id (the first one for a multi-node slot like artgen:sampler)."""
    return {name: nids[0] for name, nids in slot_nodes(graph).items()}


def sampler_settings(graph: dict) -> dict:
    """The steps and cfg the artgen:sampler node(s) of a graph will run with ({} for what's absent)."""
    out: dict = {}
    try:
        nids = slot_nodes(graph).get("sampler", [])
    except SlotError:
        return out
    for nid in nids:
        ins = graph[nid].get("inputs") or {}
        for key in ("steps", "cfg"):
            if key in ins and key not in out and not isinstance(ins[key], list):
                out[key] = ins[key]
    return out


def fill_slots(graph: dict, values: dict) -> tuple[dict, str]:
    """Return (a filled-in copy of graph, output node id).

    values: prompt (str, required), seed (int, required), and optionally negative (str),
    size ((w, h)), control and ref (uploaded image names), denoise (float), and steps
    (int) / cfg (float) for the artgen:sampler node(s). A None value means "not supplied".
    Only `inputs` fields of slot nodes are changed.
    """
    g = json.loads(json.dumps(graph))
    multi = slot_nodes(g)
    slots = {name: nids[0] for name, nids in multi.items()}
    for name in REQUIRED_SLOTS:
        if name not in slots:
            raise SlotError(f"workflow has no artgen:{name} node (title a node 'artgen:{name}' in ComfyUI)")
    for name, val in values.items():
        slot = "sampler" if name in ("steps", "cfg") else name
        if val is not None and slot not in slots:
            flag = f" (--{name})" if slot == "sampler" else ""
            raise SlotError(f"a value was given for artgen:{slot}{flag} but the workflow has no node titled "
                            f"'artgen:{slot}' (a KSampler can carry two slots: 'artgen:seed,sampler')")
    if "output" not in slots:
        raise SlotError("workflow has no artgen:output node and not exactly one SaveImage")

    def inputs(name: str) -> dict:
        return g[slots[name]].setdefault("inputs", {})

    if values.get("prompt") is None:
        raise SlotError("no value for required slot artgen:prompt")
    if values.get("seed") is None:
        raise SlotError("no value for required slot artgen:seed")
    inputs("prompt")["text"] = values["prompt"]
    if values.get("negative") is not None:
        inputs("negative")["text"] = values["negative"]
    si = inputs("seed")
    keys = [k for k in ("seed", "noise_seed") if k in si]
    if not keys:
        raise SlotError(f"artgen:seed node {slots['seed']} has no 'seed' or 'noise_seed' input")
    for k in keys:
        si[k] = int(values["seed"])
    if values.get("size") is not None:
        w, h = values["size"]
        zi = inputs("size")
        if "width" not in zi or "height" not in zi:
            raise SlotError(f"artgen:size node {slots['size']} has no width/height inputs")
        zi["width"], zi["height"] = int(w), int(h)
    if values.get("control") is not None:
        inputs("control")["image"] = values["control"]
    if values.get("ref") is not None:
        inputs("ref")["image"] = values["ref"]
    if values.get("denoise") is not None:
        di = inputs("denoise")
        if "denoise" not in di:
            raise SlotError(f"artgen:denoise node {slots['denoise']} has no 'denoise' input")
        di["denoise"] = float(values["denoise"])
    for key, cast in (("steps", int), ("cfg", float)):
        if values.get(key) is None:
            continue
        hit = [nid for nid in multi["sampler"] if key in (g[nid].get("inputs") or {})]
        if not hit:
            raise SlotError(f"no artgen:sampler node ({', '.join(multi['sampler'])}) has a '{key}' input "
                            f"for --{key}")
        for nid in hit:
            g[nid]["inputs"][key] = cast(values[key])
    return g, slots["output"]


def sdxl_bucket(w: float, h: float) -> tuple[int, int]:
    """The SDXL ~1 MP bucket whose aspect ratio is closest to w:h."""
    import math

    target = math.log(w / h)
    return min(SDXL_BUCKETS, key=lambda b: abs(math.log(b[0] / b[1]) - target))


def silhouette(size: tuple[int, int], aspect: tuple[float, float], margin: float = 0.08) -> Image.Image:
    """White filled rounded rect with the asset's aspect ratio, centred on black, at `size`."""
    W, H = size
    aw, ah = aspect
    bw, bh = W * (1 - 2 * margin), H * (1 - 2 * margin)
    scale = min(bw / aw, bh / ah)
    rw, rh = max(1, round(aw * scale)), max(1, round(ah * scale))
    x0, y0 = (W - rw) // 2, (H - rh) // 2
    img = Image.new("RGB", (W, H), (0, 0, 0))
    ImageDraw.Draw(img).rounded_rectangle(
        (x0, y0, x0 + rw - 1, y0 + rh - 1), radius=max(1, round(min(rw, rh) * 0.2)), fill=(255, 255, 255)
    )
    return img


# ---------------------------------------------------------------- reference prep (--ref-prep)

REF_PREP_MODES = ("auto", "grey", "none")
REF_KEYS_DEFAULT = ("#00ff00", "#ff00ff")
REF_BG_DEFAULT = "#d0d0d0"  # the plain flat light grey the sprite isolation tags ask for
REF_KEY_HUE_TOL = 30.0      # degrees either side of the key's hue
REF_KEY_MIN_SAT = 0.2       # 0..1; below this a pixel is grey, whatever its hue
REF_KEY_MIN_VAL = 0.25      # 0..1; below this a pixel is near-black, whatever its hue
REF_KEY_BORDER_SHARE = 0.5  # share of the border ring that must match a key


def _key_mask(img: Image.Image, key: tuple[int, int, int], hue_tol: float = REF_KEY_HUE_TOL) -> Image.Image:
    """L mask, 255 where a pixel is in the key's colour family: hue within `hue_tol` degrees,
    and saturated and bright enough. Matched on hue rather than RGB distance because generated
    key backgrounds come back muted (a #00FF00 key arrived as about (109,159,101)), and an RGB
    tolerance that wide would also catch teal or olive borders. Transparent pixels never match."""
    kh = Image.new("RGB", (1, 1), key).convert("HSV").getpixel((0, 0))[0]
    tol = hue_tol * 256 / 360
    h, s, v = img.convert("RGB").convert("HSV").split()
    hm = h.point(lambda x: 255 if min(abs(x - kh), 256 - abs(x - kh)) <= tol else 0)
    sm = s.point(lambda x: 255 if x >= REF_KEY_MIN_SAT * 255 else 0)
    vm = v.point(lambda x: 255 if x >= REF_KEY_MIN_VAL * 255 else 0)
    m = ImageChops.multiply(ImageChops.multiply(hm, sm), vm)
    if img.mode == "RGBA":
        m = ImageChops.multiply(m, img.getchannel("A").point(lambda a: 255 if a >= 128 else 0))
    return m


def _border(size: tuple[int, int], width: int) -> list[tuple[int, int]]:
    """Pixel coordinates of the outer ring `width` pixels deep."""
    W, H = size
    width = max(1, min(width, W // 2, H // 2))
    return [(x, y) for y in range(H) for x in (range(W) if y < width or y >= H - width
                                                else [*range(width), *range(W - width, W)])]


def detect_key_border(img: Image.Image, keys: list[tuple[int, int, int]],
                      hue_tol: float = REF_KEY_HUE_TOL) -> tuple[int, int, int] | None:
    """The first key colour that is the image's background: its family covers at least half
    of the border ring, or at least 3 of the 4 corner patches (a wide plate can fill most of
    the edges and leave the key only around its corners). Else None."""
    W, H = img.size
    ring = _border(img.size, max(1, min(W, H) // 100))
    c = max(2, min(W, H) // 50)
    corners = [(x0, y0) for x0 in (0, W - c) for y0 in (0, H - c)]
    for key in keys:
        m = _key_mask(img, key, hue_tol)
        px = m.load()
        if sum(1 for xy in ring if px[xy]) >= REF_KEY_BORDER_SHARE * len(ring):
            return key
        keyed = sum(1 for x0, y0 in corners  # the mask is 0/255, so histogram()[255] counts key pixels
                    if m.crop((x0, y0, x0 + c, y0 + c)).histogram()[255] >= c * c / 2)
        if keyed >= 3:
            return key
    return None


def flood_key(img: Image.Image, key: tuple[int, int, int], bg: tuple[int, int, int],
              hue_tol: float = REF_KEY_HUE_TOL) -> Image.Image:
    """Fills the key-coloured region connected to the border with opaque `bg` (img is RGB or
    RGBA). Key-coloured pixels inside the object, not reachable from the border, stay."""
    mask = _key_mask(img, key, hue_tol)
    px = mask.load()
    for xy in _border(img.size, 1):
        if px[xy] == 255:
            ImageDraw.floodfill(mask, xy, 128, thresh=0)
    region = mask.point(lambda x: 255 if x == 128 else 0)
    out = img.copy()
    out.paste(bg + (255,) if out.mode == "RGBA" else bg, mask=region)
    return out


def prep_ref(img: Image.Image, mode: str, keys: list[tuple[int, int, int]] | None = None,
             bg: tuple[int, int, int] | None = None, hue_tol: float = REF_KEY_HUE_TOL) -> tuple[Image.Image, dict]:
    """Prepares a reference image before upload. `auto`: a border in one of the `keys` colours
    is flooded to `bg`, any other image is untouched. `grey`: that, then greyscale.
    `none`: as-is. Returns (image, info for meta.json's ref_prep)."""
    if mode not in REF_PREP_MODES:
        die(f"unknown --ref-prep {mode!r} (expected {'|'.join(REF_PREP_MODES)})")
    info: dict = {"mode": mode, "key": None, "greyscale": False}
    if mode == "none":
        return img, info
    keys = keys if keys is not None else [parse_hex(k) for k in REF_KEYS_DEFAULT]
    bg = bg or parse_hex(REF_BG_DEFAULT)
    if img.mode not in ("RGB", "RGBA"):
        img = img.convert("RGBA" if img.mode in ("LA", "PA") or "transparency" in img.info else "RGB")
    key = detect_key_border(img, keys, hue_tol)
    if key is not None:
        img = flood_key(img, key, bg, hue_tol)
        info["key"] = "#{:02x}{:02x}{:02x}".format(*key)
        info["bg"] = "#{:02x}{:02x}{:02x}".format(*bg)
    if mode == "grey":
        grey = ImageOps.grayscale(img).convert("RGB")
        if img.mode == "RGBA":
            grey.putalpha(img.getchannel("A"))
        img = grey
        info["greyscale"] = True
    return img, info


def _comfy(base: str, path: str, body: dict | None = None, data: bytes | None = None,
           headers: dict | None = None, timeout: float = 60, raw: bool = False):
    if body is not None:
        data = json.dumps(body).encode()
        headers = {"Content-Type": "application/json", **(headers or {})}
    req = urllib.request.Request(base + path, data=data, headers=headers or {}, method="POST" if data is not None else "GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read() if raw else json.load(r)
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"ComfyUI {path} HTTP {e.code}: {e.read().decode(errors='replace')[:500]}") from None
    except (urllib.error.URLError, ConnectionError) as e:
        raise ComfyUnreachable(
            f"ComfyUI is not reachable at {base} ({getattr(e, 'reason', e)}); is the service running? "
            "Check with `systemctl --user status comfyui`."
        ) from None


def comfy_ping(base: str):
    try:
        _comfy(base, "/system_stats", timeout=10)
    except ComfyUnreachable as e:
        die(str(e))


def comfy_upload(base: str, path: Path, name: str | None = None) -> str:
    """POST /upload/image as `name` (default the file's own name); returns the name
    to put in a LoadImage's `image` input."""
    name = name or path.name
    boundary = f"----artgen{random.randrange(1 << 60):x}"
    parts = [
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"overwrite\"\r\n\r\ntrue\r\n".encode(),
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"image\"; filename=\"{name}\"\r\n"
        f"Content-Type: image/png\r\n\r\n".encode() + path.read_bytes() + b"\r\n",
        f"--{boundary}--\r\n".encode(),
    ]
    r = _comfy(base, "/upload/image", data=b"".join(parts),
               headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    return f"{r['subfolder']}/{r['name']}" if r.get("subfolder") else r["name"]


def comfy_submit(base: str, graph: dict) -> str:
    r = _comfy(base, "/prompt", body={"prompt": graph, "client_id": "artgen"})
    if r.get("node_errors"):
        raise RuntimeError(f"ComfyUI rejected the graph: {json.dumps(r['node_errors'])[:500]}")
    return r["prompt_id"]


def comfy_free(base: str):
    """Asks ComfyUI to unload its models and free memory (POST /free); a failure only warns."""
    try:
        _comfy(base, "/free", body={"unload_models": True, "free_memory": True}, timeout=30, raw=True)
    except (RuntimeError, ComfyUnreachable) as e:
        print(f"artgen: warning: couldn't unload ComfyUI models: {e}", file=sys.stderr)


def comfy_wait(base: str, prompt_id: str, output_node: str, timeout: float) -> bytes:
    """Poll /history until the prompt finishes; return the first image of output_node."""
    deadline = time.monotonic() + timeout
    while True:
        h = _comfy(base, f"/history/{prompt_id}")
        if prompt_id in h:
            entry = h[prompt_id]
            st = entry.get("status") or {}
            if st.get("status_str") == "error":
                msgs = [m for m in st.get("messages", []) if m and m[0] == "execution_error"]
                detail = msgs[0][1].get("exception_message", "") if msgs else st.get("status_str")
                raise RuntimeError(f"ComfyUI run {prompt_id} failed: {str(detail).strip()[:300]}")
            imgs = (entry.get("outputs", {}).get(output_node) or {}).get("images") or []
            if not imgs:
                raise RuntimeError(f"ComfyUI run {prompt_id} produced no image on output node {output_node}")
            im = imgs[0]
            q = urllib.parse.urlencode({"filename": im["filename"], "subfolder": im.get("subfolder", ""),
                                        "type": im.get("type", "output")})
            return _comfy(base, f"/view?{q}", raw=True)
        if time.monotonic() >= deadline:
            raise RuntimeError(f"timed out after {timeout:g}s waiting for ComfyUI run {prompt_id}")
        time.sleep(POLL_INTERVAL)


def _combo(info: dict, cls: str, field: str) -> list[str]:
    spec = ((info.get(cls) or {}).get("input") or {}).get("required", {}).get(field)
    if not spec:
        return []
    if isinstance(spec[0], list):
        return list(spec[0])
    if len(spec) > 1 and isinstance(spec[1], dict):  # newer ["COMBO", {"options": [...]}]
        return list(spec[1].get("options") or [])
    return []


def cmd_comfy_info(args):
    base = comfy_url(args)
    comfy_ping(base)
    out: dict = {"url": base}
    for key, cls, field in (("checkpoints", "CheckpointLoaderSimple", "ckpt_name"),
                            ("loras", "LoraLoader", "lora_name"),
                            ("controlnets", "ControlNetLoader", "control_net_name")):
        try:
            out[key] = _combo(_comfy(base, f"/object_info/{cls}"), cls, field)
        except RuntimeError as e:
            out[key] = f"unavailable: {e}"
    if args.workflow:
        g = load_workflow(args.workflow)
        try:
            multi = slot_nodes(g)
        except SlotError as e:
            die(str(e))
        slots = {k: v[0] for k, v in multi.items()}
        out["workflow"] = str(Path(args.workflow).expanduser())
        out["slots"] = {f"artgen:{k}": {"node": v, "class_type": g[v]["class_type"]} for k, v in sorted(slots.items())}
        for k, nids in multi.items():
            if len(nids) > 1:
                out["slots"][f"artgen:{k}"]["nodes"] = [{"node": n, "class_type": g[n]["class_type"]} for n in nids]
        if "sampler" in multi:
            out["sampler"] = sampler_settings(g)
        out["missing_required"] = [f"artgen:{s}" for s in REQUIRED_SLOTS if s not in slots]
    print(json.dumps(out, indent=2))


# --- SDXL prompt lint (comfy backend) --------------------------------------
# CLIP reads comma tags: prose is wasted tokens, "no X" pulls X in, hex codes
# mean nothing, and text past 2 chunks of 75 tokens is weighted weakly.
LINT_MAX_TOKENS = 150
LINT_CLAUSE_WORDS = 12
_NEGATION_RE = re.compile(r"\b(no|not|without|never)\b", re.IGNORECASE)
_HEX_RE = re.compile(r"#[0-9a-fA-F]{6}\b")
_SENTENCE_RE = re.compile(r"[A-Za-z0-9)][.!?]\s+[A-Za-z(]")
_TOKEN_RE = re.compile(r"[A-Za-z0-9]+|[^\sA-Za-z0-9]")


def estimate_clip_tokens(text: str) -> int:
    """Rough CLIP BPE count: a word is 1 token plus 1 per 6 letters past the
    first 6, and every punctuation mark is 1. Close enough to warn on."""
    n = 0
    for tok in _TOKEN_RE.findall(text):
        n += 1 + max(0, (len(tok) - 1) // 6) if tok[0].isalnum() else 1
    return n


def lint_prompt(text: str) -> list[str]:
    """Findings for an SDXL positive prompt, as `<rule>: <detail>` strings
    (empty = clean). Rules: sentence, negation, hex, length."""
    findings: list[str] = []
    for m in _SENTENCE_RE.finditer(text):
        findings.append(f"sentence: {text[max(0, m.start() - 20):m.end() + 20].strip()!r}")
        break
    for clause in re.split(r"[,;\n]", text):
        words = clause.split()
        if len(words) > LINT_CLAUSE_WORDS:
            findings.append(f"sentence: clause of {len(words)} words with no comma: {' '.join(words[:8])!r}...")
            break
    negs = sorted({m.group(1).lower() for m in _NEGATION_RE.finditer(text)})
    if negs:
        findings.append(f"negation: {', '.join(negs)} (CLIP reads 'no X' as X; put X in the negative)")
    hexes = sorted(set(_HEX_RE.findall(text)))
    if hexes:
        findings.append(f"hex: {', '.join(hexes)} (CLIP ignores hex codes; name the colour)")
    est = estimate_clip_tokens(text)
    if est > LINT_MAX_TOKENS:
        findings.append(f"length: ~{est} tokens, over {LINT_MAX_TOKENS} (2 CLIP chunks)")
    return findings


def strip_comment_lines(text: str) -> str:
    """Drops whole-line `# ...` comments (e.g. a round's `# ref: <path>` header)
    so they never reach CLIP. A line starting with a hex code (`#FF00FF`) stays."""
    return "\n".join(ln for ln in text.splitlines() if not re.match(r"\s*#(\s|$)", ln)).strip()


def feedback_caption(meta: dict) -> str:
    """`feedback: "<words>" → +<tags> / −<negative tags>` when the round
    recorded a translation, else `Feedback: <words>`."""
    fb = meta.get("feedback") or ""
    fm = meta.get("feedback_map") or {}
    if fm:
        return f'feedback: "{fb}" → +{fm.get("positive") or "∅"} / −{fm.get("negative") or "∅"}'
    return f"Feedback: {fb}"


def _next_round(issue_dir: Path) -> int:
    nums = [int(m[1]) for p in issue_dir.glob("round-*") if (m := re.fullmatch(r"round-(\d+)", p.name))]
    return max(nums, default=0) + 1


def cmd_gen(args):
    prompt = Path(args.prompt_file).read_text() if args.prompt_file else args.prompt
    if not prompt:
        die("give --prompt or --prompt-file")
    comfy = args.backend == "comfy"
    if comfy:
        if args.ref and len(args.ref) > 1:
            die("--backend comfy takes one --ref (the artgen:ref slot is one LoadImage)")
        if not args.workflow:
            die("--backend comfy needs --workflow <api-format.json>")
    else:
        if not args.model:
            die("--model is required for --backend openrouter")
        extra = [f for f in ("workflow", "negative", "negative_file", "seed", "size", "control", "control_size",
                             "ref_prep", "ref_key", "ref_bg", "denoise", "steps", "cfg") if getattr(args, f) is not None]
        if extra:
            die(f"--{extra[0].replace('_', '-')} only applies to --backend comfy")
    issue_dir = concepts_dir(args) / args.issue
    rnd = args.round or _next_round(issue_dir)
    out = issue_dir / f"round-{rnd}"
    if out.exists() and any(out.glob("v*.png")):
        die(f"{out} already has images; omit --round to create the next one")
    refs = [Path(r).expanduser() for r in args.ref or []]
    for r in refs:
        if not r.is_file():
            die(f"reference image not found: {r}")

    if args.refine_from and not args.refine:
        die("--refine-from names the image a refine round starts from; give --refine refine|variants too")
    if args.refine and not comfy:
        die("--refine rounds run on --backend comfy (img2img)")
    if (args.feedback_pos or args.feedback_neg) and not args.feedback:
        die("--feedback-pos/--feedback-neg record a translation of --feedback; give --feedback too")
    lint: list[str] = []
    if comfy:
        prompt = strip_comment_lines(prompt)
        if not prompt:
            die("the prompt is only # comment lines")
        lint = lint_prompt(prompt)
        for f in lint:
            print(f"artgen: lint: {f}", file=sys.stderr)
        if lint and args.strict:
            die(f"--strict: {len(lint)} lint finding(s) in the prompt; fix it before generating", 3)
    elif args.strict:
        die("--strict only applies to --backend comfy (openrouter prompts aren't linted)")

    extra_meta: dict = {}
    if comfy:
        base = comfy_url(args)
        graph = load_workflow(args.workflow)
        negative = Path(args.negative_file).read_text() if args.negative_file else args.negative
        seed0 = args.seed if args.seed is not None else random.randrange(1 << 31)
        seeds = [seed0 + i for i in range(args.n)]
        size = parse_size(args.size) if args.size else None
        control_src = None
        if args.control and args.control_size:
            args.control_size = None  # an explicit control image overrides the drawn silhouette
        if args.control:
            control_src = Path(args.control).expanduser()
            if not control_src.is_file():
                die(f"control image not found: {control_src}")
        gen_size = size
        if args.control_size and gen_size is None:
            gen_size = sdxl_bucket(*parse_size(args.control_size))
        if args.denoise is not None and not 0.0 <= args.denoise <= 1.0:
            die(f"--denoise must be between 0 and 1 (got {args.denoise})")
        if args.steps is not None and not STEPS_RANGE[0] <= args.steps <= STEPS_RANGE[1]:
            die(f"--steps must be between {STEPS_RANGE[0]} and {STEPS_RANGE[1]} (got {args.steps})")
        if args.cfg is not None and not CFG_RANGE[0] < args.cfg <= CFG_RANGE[1]:
            die(f"--cfg must be above {CFG_RANGE[0]:g} and at most {CFG_RANGE[1]:g} (got {args.cfg})")
        try:
            img2img = "denoise" in find_slots(graph)
        except SlotError as e:
            die(str(e))
        if args.refine and not img2img:
            die("--refine rounds need an img2img workflow (one with an artgen:denoise node)")
        if img2img and args.denoise is None:
            args.denoise = DENOISE_DEFAULT
        if img2img and not refs:
            die("this workflow is img2img (it has an artgen:denoise node): give --ref <image> to start from")
        args.ref_prep_requested = None
        if img2img and args.ref_prep == "grey":
            # The img2img ref is the start latent, not a style hint: greyscaling it
            # would throw away the colour the round is meant to keep.
            print("artgen: warning: --ref-prep grey is for ref-style rounds; an img2img ref is the "
                  "start image, so it is prepared with auto (colour kept)", file=sys.stderr)
            args.ref_prep_requested, args.ref_prep = "grey", "auto"
        # Validate the graph against the slots before touching the server or the disk.
        probe = {"prompt": prompt, "seed": seeds[0], "negative": negative, "size": size,
                 "control": "x" if (control_src or args.control_size) else None,
                 "ref": "x" if refs else None, "denoise": args.denoise,
                 "steps": args.steps, "cfg": args.cfg}
        try:
            fill_slots(graph, probe)
        except SlotError as e:
            die(str(e))
        if args.control_size and size is None:
            if "size" in find_slots(graph):
                size = gen_size  # the bucket also sets the latent size when the graph exposes it
            else:
                print(f"artgen: warning: the workflow has no artgen:size node, so the control image is "
                      f"drawn at {gen_size[0]}x{gen_size[1]} but the latent keeps the graph's own size; "
                      f"their aspect ratios may differ", file=sys.stderr)
        comfy_ping(base)
        try:
            results, extra_meta, model_label = _comfy_round(
                args, base, graph, out, prompt, negative, seeds, size, gen_size, control_src, refs)
        finally:
            if not args.keep_loaded:
                comfy_free(base)
        extra_meta = {**extra_meta, "lint": lint}
    else:
        model_label = args.model
        out.mkdir(parents=True, exist_ok=True)

        def job(i: int):
            try:
                raw, info = _generate_one(args.model, prompt, refs)
                img = Image.open(io.BytesIO(raw))
                img.save(out / f"v{i}.png")
                return {"v": i, "file": f"v{i}.png", "size": list(img.size), **info}
            except Exception as e:  # noqa: BLE001 — report per-variation failures, keep the rest
                return {"v": i, "error": str(e)}

        with ThreadPoolExecutor(max_workers=min(args.n, 4)) as ex:
            results = list(ex.map(job, range(1, args.n + 1)))
    return _finish_round(args, issue_dir, out, rnd, model_label, prompt, refs, extra_meta, results)


def _comfy_round(args, base, graph, out, prompt, negative, seeds, size, gen_size, control_src, refs):
    """Uploads the control and ref images, queues every variation and collects them.
    Returns (results, extra meta, model label).

    The images are prepared and uploaded from a temp dir before the round dir
    exists, so a failed upload leaves no half-made round behind. They're
    uploaded under per-round names (`<issue>-r<N>-control.png`), so rounds of
    different issues queued at once can't overwrite each other's image."""
    import tempfile

    prefix = f"{args.issue}-{out.name.replace('round-', 'r')}"
    staged: dict[str, Path] = {}
    with tempfile.TemporaryDirectory(prefix="artgen-") as tmp:
        if args.control_size:
            staged["control"] = Path(tmp) / "control.png"
            silhouette(gen_size, parse_size(args.control_size)).save(staged["control"])
        elif control_src:
            staged["control"] = Path(tmp) / "control.png"
            with Image.open(control_src) as im:
                im.save(staged["control"])
        ref_info = None
        if refs:
            staged["ref"] = Path(tmp) / "ref.png"
            keys = [parse_hex(k) for k in args.ref_key] if args.ref_key else None
            with Image.open(refs[0]) as im:
                im.load()
                prepped, ref_info = prep_ref(im, args.ref_prep or "auto", keys,
                                             parse_hex(args.ref_bg) if args.ref_bg else None)
                if getattr(args, "ref_prep_requested", None):
                    ref_info["requested"] = args.ref_prep_requested
                if args.denoise is not None:
                    # img2img: the latent is the encoded ref, so its size is the
                    # generation size; snap it to the SDXL bucket for its aspect.
                    bucket = sdxl_bucket(*prepped.size)
                    if prepped.size != bucket:
                        ref_info["resized"] = [list(prepped.size), list(bucket)]
                        prepped = prepped.convert("RGB").resize(bucket, Image.LANCZOS)
                    size = bucket
                prepped.save(staged["ref"])
        uploaded: dict[str, str] = {}
        for slot, path in staged.items():
            try:
                uploaded[slot] = comfy_upload(base, path, f"{prefix}-{slot}.png")
            except RuntimeError as e:
                die(f"{slot} upload failed: {e}")
        out.mkdir(parents=True, exist_ok=True)
        for slot, path in staged.items():
            (out / f"{slot}.png").write_bytes(path.read_bytes())
    control_name, ref_name = uploaded.get("control"), uploaded.get("ref")
    graphs = [fill_slots(graph, {"prompt": prompt, "seed": sd, "negative": negative,
                                 "size": size if args.denoise is None else None,
                                 "control": control_name, "ref": ref_name, "denoise": args.denoise,
                                 "steps": args.steps, "cfg": args.cfg})
              for sd in seeds]
    extra_meta = {
        "backend": "comfy",
        "workflow": str(Path(args.workflow).expanduser().resolve()),
        "graph": graphs[0][0],
        "negative": negative or "",
        "seeds": seeds,
        "size": list(size) if size else None,
        "control": "control.png" if control_name else None,
        "ref": "ref.png" if ref_name else None,
    }
    if args.denoise is not None:
        extra_meta["denoise"] = args.denoise
    # What the sampler actually ran with: the --steps/--cfg override, else the graph's own value.
    extra_meta.update(sampler_settings(graphs[0][0]))
    if args.refine:
        extra_meta["refine"] = {"mode": args.refine, "from": args.refine_from or str(refs[0])}
    if ref_info is not None:
        extra_meta["ref_prep"] = ref_info
    if args.control_size:
        extra_meta["control_size"] = args.control_size
    model_label = args.model or f"comfy:{Path(args.workflow).stem}"

    # Submit every variation first (ComfyUI queues them), then collect in order.
    pending: list = []
    for i, (g, out_node) in enumerate(graphs, start=1):
        try:
            pending.append((i, comfy_submit(base, g), out_node))
        except RuntimeError as e:
            pending.append((i, e, out_node))
    results = []
    for i, pid, out_node in pending:
        if isinstance(pid, Exception):
            results.append({"v": i, "seed": seeds[i - 1], "error": str(pid)})
            continue
        try:
            img = Image.open(io.BytesIO(comfy_wait(base, pid, out_node, args.timeout)))
            img.save(out / f"v{i}.png")
            results.append({"v": i, "file": f"v{i}.png", "size": list(img.size), "seed": seeds[i - 1],
                            "prompt_id": pid, "usage": {"cost": 0}, "text": ""})
        except Exception as e:  # noqa: BLE001 — record per-variation failures, keep the rest
            results.append({"v": i, "seed": seeds[i - 1], "error": str(e)})
    return results, extra_meta, model_label


def _finish_round(args, issue_dir, out, rnd, model_label, prompt, refs, extra_meta, results):
    """Writes meta.json, rebuilds the sheet and prints the summary (exit 2 if nothing came out)."""
    cost = sum(float((r.get("usage") or {}).get("cost") or 0) for r in results)
    meta = {
        "issue": args.issue,
        "round": rnd,
        "model": model_label,
        "prompt": prompt,
        "feedback": args.feedback or "",
        **({"feedback_map": {"positive": args.feedback_pos or "", "negative": args.feedback_neg or ""}}
           if getattr(args, "feedback_pos", None) or getattr(args, "feedback_neg", None) else {}),
        "refs": [str(r) for r in refs],
        **({"ref_note": args.ref_note} if getattr(args, "ref_note", None) else {}),
        "created": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "cost_usd": round(cost, 6),
        **extra_meta,
        "variations": results,
    }
    (out / "meta.json").write_text(json.dumps(meta, indent=2))
    build_sheet(issue_dir)
    ok = [r for r in results if "file" in r]
    summary = {
        "round": rnd,
        "dir": str(out),
        "ok": len(ok),
        "failed": [r for r in results if "error" in r],
        "cost_usd": meta["cost_usd"],
        "total_cost_usd": issue_cost(issue_dir),
        "sheet": str(issue_dir / "index.html"),
    }
    print(json.dumps(summary, indent=2))
    if not ok:
        sys.exit(2)


def issue_cost(issue_dir: Path) -> float:
    total = 0.0
    for m in issue_dir.glob("round-*/meta.json"):
        total += float(json.loads(m.read_text()).get("cost_usd") or 0)
    return round(total, 6)


def cmd_cost(args):
    """rounds = the rounds that count toward art.max_rounds; refine/variants rounds
    (meta.refine) are counted apart, for art.max_refine_rounds."""
    d = concepts_dir(args) / args.issue
    refine = 0
    metas = list(d.glob("round-*/meta.json"))
    for m in metas:
        try:
            refine += bool(json.loads(m.read_text()).get("refine"))
        except json.JSONDecodeError:
            pass
    print(json.dumps({"issue": args.issue, "rounds": len(metas) - refine, "refine_rounds": refine,
                      "total_cost_usd": issue_cost(d)}))


def cmd_pick(args):
    m = re.fullmatch(r"r(\d+)/v(\d+)", args.ref)
    if not m:
        die("pick must look like r2/v3")
    issue_dir = concepts_dir(args) / args.issue
    f = issue_dir / f"round-{m[1]}" / f"v{m[2]}.png"
    if not f.is_file():
        die(f"no such concept: {f}")
    (issue_dir / "pick.json").write_text(
        json.dumps({"ref": args.ref, "file": str(f), "note": args.note or ""}, indent=2)
    )
    build_sheet(issue_dir)
    print(f)


# ---------------------------------------------------------------- contact sheet

SHEET_CSS = """
:root{--bg:#f6f6f4;--fg:#1b1b1b;--muted:#666;--card:#fff;--line:#ddd;--accent:#d9480f;--c1:#e8e8e8;--c2:#fff}
@media (prefers-color-scheme:dark){:root{--bg:#161616;--fg:#eee;--muted:#999;--card:#222;--line:#333;--accent:#ff8a4c;--c1:#2a2a2a;--c2:#333}}
body{margin:0;padding:16px;background:var(--bg);color:var(--fg);font:14px/1.45 system-ui,sans-serif}
h1{font-size:20px;margin:0 0 4px}.sub{color:var(--muted);margin:0 0 20px}
section{border-top:1px solid var(--line);padding:16px 0}
h2{font-size:16px;margin:0 0 6px}
details{color:var(--muted);margin:4px 0 10px}pre{white-space:pre-wrap;margin:6px 0;font-size:12px}
.fb{border-left:3px solid var(--accent);padding:2px 8px;margin:6px 0 10px}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(220px,1fr));gap:12px}
figure{margin:0;background:var(--card);border:1px solid var(--line);border-radius:8px;overflow:hidden}
figure.pick{outline:3px solid var(--accent)}
figure.src{border:2px dashed var(--muted)}
.img{background:repeating-conic-gradient(var(--c1) 0 25%,var(--c2) 0 50%) 0 0/16px 16px}
img{display:block;width:100%;height:auto;image-rendering:auto}
figcaption{padding:6px 8px;font-weight:600;display:flex;justify-content:space-between}
figcaption span{font-weight:400;color:var(--muted)}
.err{padding:8px;color:var(--accent)}
"""


def build_sheet(issue_dir: Path):
    rounds = sorted(
        (p for p in issue_dir.glob("round-*") if (p / "meta.json").is_file()),
        key=lambda p: int(p.name.split("-")[1]),
        reverse=True,
    )
    pick = {}
    if (issue_dir / "pick.json").is_file():
        pick = json.loads((issue_dir / "pick.json").read_text())
    e = html.escape
    parts = [
        "<!doctype html><html><head><meta charset=utf-8>",
        "<meta name=viewport content='width=device-width,initial-scale=1'>",
        "<meta http-equiv=refresh content=30>",
        f"<title>{e(issue_dir.name)} concepts</title><style>{SHEET_CSS}</style></head><body>",
        f"<h1>{e(issue_dir.name)}</h1>",
        f"<p class=sub>{len(rounds)} round(s) · ${issue_cost(issue_dir):.4f} spent"
        + (f" · picked <b>{e(pick['ref'])}</b> {e(pick.get('note', ''))}" if pick else "")
        + " · auto-refreshes every 30s</p>",
    ]
    for rd in rounds:
        meta = json.loads((rd / "meta.json").read_text())
        n = meta["round"]
        parts.append(f"<section><h2>Round {n} <small>· {e(meta['model'])} · {e(meta['created'])}</small></h2>")
        if meta.get("feedback"):
            parts.append(f"<div class=fb>{e(feedback_caption(meta))}</div>")
        if meta.get("lint"):
            parts.append(f"<div class=fb>lint: {e('; '.join(meta['lint']))}</div>")
        parts.append(f"<details><summary>prompt</summary><pre>{e(meta['prompt'])}</pre>")
        if meta.get("backend") == "comfy":
            ctl = f" · <a href='{rd.name}/{e(meta['control'])}'>control</a>" if meta.get("control") else ""
            knobs = " · ".join(f"{k}: {meta[k]}" for k in ("steps", "cfg", "denoise") if k in meta)
            parts.append(
                f"<pre>negative: {e(meta.get('negative') or '')}\nseeds: {e(str(meta.get('seeds')))}"
                f" · size: {e(str(meta.get('size')))} · workflow: {e(meta.get('workflow', ''))}"
                + (f"\n{e(knobs)}" if knobs else "") + f"</pre>{ctl}"
            )
        parts.append("</details>")
        refine = meta.get("refine")
        if refine:
            knobs = ", ".join(f"{k} {meta[k]}" for k in ("denoise", "steps", "cfg") if k in meta)
            parts.append(f"<div class=fb>{e(refine['mode'])} of {e(refine.get('from', ''))}"
                         + (f" · {e(knobs)}" if knobs else "") + "</div>")
        parts.append("<div class=grid>")
        if refine and meta.get("ref"):
            src = f"{rd.name}/{meta['ref']}"
            parts.append(
                f"<figure class=src><a class=img href='{src}'><img loading=lazy src='{src}' alt='source'></a>"
                f"<figcaption>source<span>{e(refine.get('from', ''))}</span></figcaption></figure>"
            )
        for v in meta["variations"]:
            ref = f"r{n}/v{v['v']}"
            if "file" in v:
                cls = " class=pick" if pick.get("ref") == ref else ""
                src = f"{rd.name}/{v['file']}"
                parts.append(
                    f"<figure{cls}><a class=img href='{src}'><img loading=lazy src='{src}' alt='{ref}'></a>"
                    f"<figcaption>{ref}<span>{v['size'][0]}×{v['size'][1]}</span></figcaption></figure>"
                )
            else:
                parts.append(f"<figure><div class=err>{ref} failed: {e(v.get('error', ''))}</div></figure>")
        parts.append("</div></section>")
    parts.append("</body></html>")
    (issue_dir / "index.html").write_text("\n".join(parts))


def cmd_sheet(args):
    d = concepts_dir(args) / args.issue
    if not d.is_dir():
        die(f"no concepts for {args.issue} in {d.parent}")
    build_sheet(d)
    print(d / "index.html")


# ---------------------------------------------------------------- processing

def remove_bg(img: Image.Image, mode: str, key: tuple[int, int, int], tol: int) -> Image.Image:
    img = img.convert("RGBA")
    if mode == "none":
        return img
    if mode == "key":
        px = img.load()
        soft = tol * 1.5
        for y in range(img.height):
            for x in range(img.width):
                r, g, b, a = px[x, y]
                d = ((r - key[0]) ** 2 + (g - key[1]) ** 2 + (b - key[2]) ** 2) ** 0.5
                if d <= tol:
                    px[x, y] = (r, g, b, 0)
                elif d < soft:
                    px[x, y] = (r, g, b, int(a * (d - tol) / (soft - tol)))
        return img
    if mode == "flood":
        # Flood-fill the background from every corner with a sentinel colour, then key it out.
        rgb = img.convert("RGB")
        sentinel = (1, 254, 3)
        for xy in [(0, 0), (img.width - 1, 0), (0, img.height - 1), (img.width - 1, img.height - 1)]:
            if rgb.getpixel(xy) != sentinel:
                ImageDraw.floodfill(rgb, xy, sentinel, thresh=tol)
        chans = [c.point(lambda v, s=s: 255 if v == s else 0) for c, s in zip(rgb.split(), sentinel)]
        bg = ImageChops.multiply(ImageChops.multiply(chans[0], chans[1]), chans[2])
        img.putalpha(ImageChops.subtract(img.getchannel("A"), bg))
        return img
    die(f"unknown bg mode {mode}")


def fit(img: Image.Image, size: tuple[int, int], how: str, pixel: bool) -> Image.Image:
    resample = Image.NEAREST if pixel else Image.LANCZOS
    if how == "stretch":
        return img.resize(size, resample)
    if how == "cover":
        return ImageOps.fit(img, size, method=resample)
    # contain: keep aspect, centre on a transparent canvas
    scale = min(size[0] / img.width, size[1] / img.height)
    im = img.resize((max(1, round(img.width * scale)), max(1, round(img.height * scale))), resample)
    canvas = Image.new("RGBA", size, (0, 0, 0, 0))
    canvas.paste(im, ((size[0] - im.width) // 2, (size[1] - im.height) // 2), im)
    return canvas


def cmd_process(args):
    ins = parse_slice(args.slice) if args.slice else None
    if ins and args.trim:
        die("--trim would cut into the 9-slice insets; a frame keeps its exact size (drop --trim)")
    img = Image.open(args.input)
    img = remove_bg(img, args.bg, parse_hex(args.key_color), args.tolerance)
    if args.trim:
        bbox = img.getchannel("A").getbbox()
        if bbox:
            img = img.crop(bbox)
    if args.size:
        img = fit(img, parse_size(args.size), args.fit, args.pixel)
    if ins:
        fit_problem = slice_fit_problem(img.size, ins)
        if fit_problem:
            die(fit_problem)
        img = even_slice_size(img, ins)
    Path(args.output).parent.mkdir(parents=True, exist_ok=True)
    img.save(args.output, optimize=True)
    print(json.dumps({"output": args.output, "size": list(img.size)}))


def cmd_recolor(args):
    img = Image.open(args.input).convert("RGBA")
    alpha = img.getchannel("A")
    grey = ImageOps.grayscale(img.convert("RGB"))
    tinted = ImageOps.colorize(grey, black=(0, 0, 0), white=parse_hex(args.color), mid=None)
    if args.strength < 1:
        tinted = Image.blend(img.convert("RGB"), tinted, args.strength)
    out = tinted.convert("RGBA")
    out.putalpha(alpha)
    Path(args.output).parent.mkdir(parents=True, exist_ok=True)
    out.save(args.output, optimize=True)
    print(args.output)


def cmd_pack(args):
    frames = [Image.open(f).convert("RGBA") for f in args.frames]
    w, h = frames[0].size
    if any(f.size != (w, h) for f in frames):
        die("all frames must be the same size (run process --size first)")
    cols = args.cols or len(frames)
    rows = (len(frames) + cols - 1) // cols
    pad = args.padding
    sheet = Image.new("RGBA", (cols * w + (cols - 1) * pad, rows * h + (rows - 1) * pad), (0, 0, 0, 0))
    for i, f in enumerate(frames):
        sheet.paste(f, ((i % cols) * (w + pad), (i // cols) * (h + pad)))
    Path(args.output).parent.mkdir(parents=True, exist_ok=True)
    sheet.save(args.output, optimize=True)
    layout = {
        "tile_size": [w, h],
        "columns": cols,
        "rows": rows,
        "padding": [pad, pad] if pad else None,
        "frames": [Path(f).name for f in args.frames],
        "bevy": f"TextureAtlasLayout::from_grid(UVec2::new({w}, {h}), {cols}, {rows}, "
        + (f"Some(UVec2::splat({pad}))" if pad else "None")
        + ", None)",
    }
    Path(args.output).with_suffix(".json").write_text(json.dumps(layout, indent=2))
    print(json.dumps(layout, indent=2))


def cmd_verify(args):
    p = Path(args.file)
    problems = []
    img = Image.open(p)
    if args.size and img.size != parse_size(args.size):
        problems.append(f"size {img.size[0]}x{img.size[1]} != {args.size}")
    if args.alpha:
        if img.mode != "RGBA":
            problems.append(f"mode {img.mode}, expected RGBA")
        else:
            lo, hi = img.getchannel("A").getextrema()
            if lo == 255:
                problems.append("no transparent pixels")
            if hi == 0:
                problems.append("fully transparent")
    kb = p.stat().st_size / 1024
    if args.max_kb and kb > args.max_kb:
        problems.append(f"{kb:.0f} KB > {args.max_kb} KB")
    if args.slice:
        problems += slice_problems(img, parse_slice(args.slice), args.tile_sides)
    print(json.dumps({"file": str(p), "size": list(img.size), "mode": img.mode, "kb": round(kb, 1), "problems": problems}))
    sys.exit(1 if problems else 0)


# ---------------------------------------------------------------- 9-slice

# A 9-slice frame: corners fixed, sides stretched along one axis, centre both
# ways. Insets are (left, top, right, bottom) in image pixels, authored at 2×.
# Uniformity is the standard deviation of premultiplied RGBA (0-255), so a
# transparent centre counts as flat whatever RGB its pixels hold. Up to 4.0
# allows PNG/resampling noise; a visible gradient is far above it.
SLICE_MAX_STD = 4.0
# The engine side (Bevy's TextureSlicer): corners never grow past this, so a
# 2× frame shows its corners at 1× logical size.
SLICE_MAX_CORNER_SCALE = 0.5
# Look-check node sizes in logical px (width, height), and the UiScales.
SLICE_PREVIEW_SIZES = (("button", (240, 56)), ("panel", (300, 500)), ("card", (600, 120)))
SLICE_PREVIEW_SCALES = (1.0, 1.25, 1.5)


def parse_slice(s: str) -> tuple[int, int, int, int]:
    try:
        ins = tuple(int(v) for v in s.split(","))
    except ValueError:
        ins = ()
    if len(ins) != 4 or min(ins) < 0:
        die(f"bad --slice {s!r}: want l,t,r,b (four non-negative ints)")
    return ins


def slice_fit_problem(size: tuple[int, int], ins: tuple[int, int, int, int]) -> str | None:
    l, t, r, b = ins
    w, h = size
    if w > l + r and h > t + b:
        return None
    return f"insets: {l}+{r} x {t}+{b} don't fit a {w}x{h} image (it must be larger than l+r by t+b)"


def _std(img: Image.Image) -> float:
    return max(ImageStat.Stat(img).stddev) if img.width and img.height else 0.0


def slice_problems(img: Image.Image, ins: tuple[int, int, int, int], tile_sides: bool = False) -> list[str]:
    """Every 9-slice check that fails, each prefixed with its name
    (insets / even / centre / sides / corners)."""
    img = img.convert("RGBA")
    fit = slice_fit_problem(img.size, ins)
    if fit:
        return [fit]
    l, t, r, b = ins
    w, h = img.size
    problems = []
    odd = [f"{n} {v}" for n, v in zip(("width", "height", "left", "top", "right", "bottom"), (w, h, *ins)) if v % 2]
    if odd:
        problems.append("even: authored at 2x, sizes and insets must be even (odd: " + ", ".join(odd) + ")")
    pm = img.convert("RGBa")  # premultiplied: transparent pixels compare equal
    centre = _std(pm.crop((l, t, w - r, h - b)))
    if centre > SLICE_MAX_STD:
        problems.append(f"centre: not flat (std {centre:.1f} > {SLICE_MAX_STD}); no gradient or texture in the centre")
    if not tile_sides:
        strips = {
            "top": [pm.crop((l, y, w - r, y + 1)) for y in range(t)],
            "bottom": [pm.crop((l, y, w - r, y + 1)) for y in range(h - b, h)],
            "left": [pm.crop((x, t, x + 1, h - b)) for x in range(l)],
            "right": [pm.crop((x, t, x + 1, h - b)) for x in range(w - r, w)],
        }
        for side, lines in strips.items():
            worst = max((_std(line) for line in lines), default=0.0)
            if worst > SLICE_MAX_STD:
                problems.append(f"sides: {side} side changes along its stretch axis (std {worst:.1f} > {SLICE_MAX_STD});"
                                " pass --tile-sides for a seamless tiled pattern")
    alpha = img.getchannel("A")
    corners = {
        "top-left": (0, 0, l, t), "top-right": (w - r, 0, w, t),
        "bottom-left": (0, h - b, l, h), "bottom-right": (w - r, h - b, w, h),
    }
    for name, box in corners.items():
        region = alpha.crop(box)
        if not region.width or not region.height or region.getextrema()[1] < 250:
            problems.append(f"corners: {name} corner has no opaque line pixels")
    return problems


def even_slice_size(img: Image.Image, ins: tuple[int, int, int, int]) -> Image.Image:
    """Pads an odd width/height to even by repeating the middle column/row of
    the centre (flat by contract), so the insets and edges stay exact."""
    l, t, r, b = ins
    if img.width % 2:
        x = l + (img.width - l - r) // 2
        out = Image.new(img.mode, (img.width + 1, img.height))
        out.paste(img.crop((0, 0, x + 1, img.height)), (0, 0))
        out.paste(img.crop((x, 0, img.width, img.height)), (x + 1, 0))
        img = out
    if img.height % 2:
        y = t + (img.height - t - b) // 2
        out = Image.new(img.mode, (img.width, img.height + 1))
        out.paste(img.crop((0, 0, img.width, y + 1)), (0, 0))
        out.paste(img.crop((0, y, img.width, img.height)), (0, y + 1))
        img = out
    return img


def render_slice(img: Image.Image, ins: tuple[int, int, int, int], node: tuple[int, int], ui_scale: float,
                 tile_sides: bool = False) -> Image.Image:
    """What Bevy's UI slicer draws for a node of `node` logical px at `ui_scale`:
    corners scale by min(node/image, max_corner_scale) × ui_scale, sides
    stretch (or tile) along their axis, the centre stretches both ways."""
    img = img.convert("RGBA")
    l, t, r, b = ins
    w, h = img.size
    out_w, out_h = round(node[0] * ui_scale), round(node[1] * ui_scale)
    k = min(node[0] / w, node[1] / h, SLICE_MAX_CORNER_SCALE) * ui_scale
    L, T, R, B = (round(v * k) for v in ins)
    inner_w, inner_h = max(out_w - L - R, 0), max(out_h - T - B, 0)
    out = Image.new("RGBA", (out_w, out_h), (0, 0, 0, 0))

    def put(box, size, at, tile_axis=None):
        if size[0] <= 0 or size[1] <= 0 or box[2] <= box[0] or box[3] <= box[1]:
            return
        part = img.crop(box)
        if tile_axis is None:
            out.alpha_composite(part.resize(size, Image.LANCZOS), at)
            return
        # Tile at the corner scale along the axis, like SliceScaleMode::Tile.
        unit = (max(round(part.width * k), 1), size[1]) if tile_axis == "x" else (size[0], max(round(part.height * k), 1))
        piece = part.resize(unit, Image.LANCZOS)
        strip = Image.new("RGBA", size, (0, 0, 0, 0))
        for o in range(0, size[0] if tile_axis == "x" else size[1], unit[0] if tile_axis == "x" else unit[1]):
            strip.alpha_composite(piece, (o, 0) if tile_axis == "x" else (0, o))
        out.alpha_composite(strip, at)

    tx = "x" if tile_sides else None
    ty = "y" if tile_sides else None
    put((0, 0, l, t), (L, T), (0, 0))
    put((w - r, 0, w, t), (R, T), (out_w - R, 0))
    put((0, h - b, l, h), (L, B), (0, out_h - B))
    put((w - r, h - b, w, h), (R, B), (out_w - R, out_h - B))
    put((l, 0, w - r, t), (inner_w, T), (L, 0), tx)
    put((l, h - b, w - r, h), (inner_w, B), (L, out_h - B), tx)
    put((0, t, l, h - b), (L, inner_h), (0, T), ty)
    put((w - r, t, w, h - b), (R, inner_h), (out_w - R, T), ty)
    put((l, t, w - r, h - b), (inner_w, inner_h), (L, T))
    return out


def slice_preview_sheet(img: Image.Image, ins: tuple[int, int, int, int], title: str,
                        tile_sides: bool = False) -> Image.Image:
    """One PNG: a row per look-check size, a column per UiScale, each cell
    labelled, on a dark backdrop so transparent parts read as such."""
    pad, label_h, bg = 16, 18, (26, 31, 38, 255)
    cells = [[render_slice(img, ins, size, sc, tile_sides) for sc in SLICE_PREVIEW_SCALES]
             for _, size in SLICE_PREVIEW_SIZES]
    col_w = [max(row[c].width for row in cells) for c in range(len(SLICE_PREVIEW_SCALES))]
    row_h = [max(cell.height for cell in row) for row in cells]
    sheet = Image.new("RGBA", (pad + sum(cw + pad for cw in col_w),
                               pad + label_h + sum(rh + label_h + pad for rh in row_h)), bg)
    draw = ImageDraw.Draw(sheet)
    draw.text((pad, pad // 2), title, fill=(221, 230, 241, 255))
    y = pad + label_h
    for (name, size), row, rh in zip(SLICE_PREVIEW_SIZES, cells, row_h):
        x = pad
        for sc, cell, cw in zip(SLICE_PREVIEW_SCALES, row, col_w):
            draw.text((x, y), f"{name} {size[0]}x{size[1]} @ UiScale {sc}", fill=(138, 154, 171, 255))
            sheet.alpha_composite(cell, (x, y + label_h))
            x += cw + pad
        y += rh + label_h + pad
    return sheet


def cmd_slice_preview(args):
    img = Image.open(args.image).convert("RGBA")
    ins = parse_slice(args.slice)
    fit = slice_fit_problem(img.size, ins)
    if fit:
        die(fit)
    out = Path(args.out) if args.out else concepts_dir(args) / "_slice" / f"{Path(args.image).stem}.png"
    title = (f"{Path(args.image).name} {img.width}x{img.height} slice {args.slice}"
             f" · max_corner_scale {SLICE_MAX_CORNER_SCALE}" + (" · tiled sides" if args.tile_sides else ""))
    out.parent.mkdir(parents=True, exist_ok=True)
    slice_preview_sheet(img, ins, title, args.tile_sides).save(out, optimize=True)
    print(json.dumps({"output": str(out), "sizes": [list(s) for _, s in SLICE_PREVIEW_SIZES],
                      "ui_scales": list(SLICE_PREVIEW_SCALES)}))


# ---------------------------------------------------------------- CLI

# ---------------------------------------------------------------------------
# ref-pick: choose the reference image for a ref-style (IP-Adapter) round
# ---------------------------------------------------------------------------

PICK_RE = re.compile(r"([\w/.-]+)=r(\d+)/v(\d+)(\s+cells?)?")
ROUND_RE = re.compile(r"\br(\d+)/v(\d+)\b")


def expand_braces(pattern: str) -> list[str]:
    """`a_{x,y}_{1,2}.png` -> a_x_1.png, a_x_2.png, ... (no nesting; enough for manifest file lists)."""
    m = re.search(r"\{([^{}]*)\}", pattern)
    if not m:
        return [pattern]
    out = []
    for alt in m.group(1).split(","):
        out += expand_braces(pattern[:m.start()] + alt + pattern[m.end():])
    return out


def stem_tokens(path: str | Path) -> set[str]:
    return {t for t in re.split(r"[_\-.]+", Path(path).stem.lower()) if t}


def shipped_assets(manifest: dict, repo: Path) -> dict[str, dict]:
    """Shipped file (repo-relative) -> the LAST manifest entry that lists it (later entries reskin earlier ones)."""
    out: dict[str, dict] = {}
    for entry in manifest.get("asset", []):
        for f in entry.get("files", []):
            for g in expand_braces(f):
                if (repo / g).is_file():
                    out[g] = entry
    return out


def concept_pick(entry: dict, file: str) -> tuple[int, int] | None:
    """The full-size concept pick (round, variation) for `file` from the entry's free-text `source`.

    Recognises `name=rN/vK` where name (or one of `a/b/c=`) is the file's stem or one of its tokens,
    and a source that is a single bare `rN/vK`. A pick marked `cells` (cropped from a sheet) is not
    full-size, so it doesn't count. Anything else is ambiguous -> None.
    """
    src = str(entry.get("source", ""))
    stem = Path(file).stem.lower()
    toks = stem_tokens(file)
    for m in PICK_RE.finditer(src):
        names = [n.lower() for n in m.group(1).split("/")]
        if any(n == stem or n in toks for n in names):
            return None if m.group(4) else (int(m.group(2)), int(m.group(3)))
    if "=" not in src:
        rounds = ROUND_RE.findall(src)
        if len(rounds) == 1:
            return int(rounds[0][0]), int(rounds[0][1])
    return None


def pick_ref(asset: str, manifest: dict, repo: Path, concepts: Path, brief_ref: str | None = None,
             default_ref: str | None = None) -> dict:
    """Reference for a new sprite `asset` (repo-relative target path), in the sim-7bu.2 order:
    brief `ref:` (a path wins, `none` opts out) -> the pinned `--default-ref` (art.comfy.ref_image) ->
    the family's full-size concept pick -> the shipped PNG
    -> none (the caller falls back to the brief's own refs, or sprite.json without a ref)."""
    if brief_ref is not None:
        if brief_ref.strip().lower() == "none":
            return {"ref": None, "reason": "brief says ref: none"}
        p = Path(brief_ref).expanduser()
        if not p.is_absolute():
            p = repo / p
        if not p.is_file():
            die(f"brief ref not found: {p}")
        return {"ref": str(p), "reason": "brief names it (ref: line)"}
    if default_ref:
        p = Path(default_ref).expanduser()
        if not p.is_absolute():
            p = repo / p
        if not p.is_file():
            die(f"pinned default ref not found: {p} (art.comfy.ref_image)")
        return {"ref": str(p), "reason": "pinned default reference (art.comfy.ref_image)"}
    shipped = shipped_assets(manifest, repo)
    if not shipped:
        return {"ref": None, "reason": "no shipped assets in the manifest"}
    target = Path(asset)
    root_depth = min(len(Path(f).parent.parts) for f in shipped)
    in_family_dir = len(target.parent.parts) > root_depth
    order = {f: i for i, f in enumerate(shipped)}  # dict order = last listing wins, so later = newer
    cands = []
    for f, entry in shipped.items():
        if Path(f).parent != target.parent or Path(f).name == target.name:
            continue
        shared = len(stem_tokens(f) & stem_tokens(target))
        if shared == 0 and not in_family_dir:
            continue  # a flat folder (e.g. sprites/) is not a family by itself
        pick = concept_pick(entry, f)
        full = None
        if pick:
            p = concepts / entry["issue"] / f"round-{pick[0]}" / f"v{pick[1]}.png"
            full = p if p.is_file() else None
        cands.append((shared, full is not None, order[f], f, entry, full))
    if not cands:
        return {"ref": None, "reason": f"no shipped asset of the same family as {asset}"}
    shared, _, _, f, entry, full = max(cands, key=lambda c: c[:3])
    family = f"same family as {asset}: shipped {f} ({entry['issue']}, {shared} shared name token(s))"
    if full:
        return {"ref": str(full), "reason": f"{family}; its full-size concept pick", "shipped": f,
                "issue": entry["issue"]}
    return {"ref": str(repo / f), "reason": f"{family}; no full-size concept pick, so the shipped PNG",
            "shipped": f, "issue": entry["issue"]}


RECIPE_PROCESS_RE = re.compile(r"^\s*process\s+round-(\d+)/v(\d+)\.png\s*->\s*(\S+)")
RECIPE_RECOLOR_RE = re.compile(
    r"^\s*recolou?r\s+(\S+)\s*->\s*(\S+)(?=.*--color\s+(#[0-9a-fA-F]{6}))(?:.*--strength\s+([\d.]+))?")


def recipe_step(entry: dict, name: str) -> tuple | None:
    """How the entry's `processing` lines made the file called `name` (a basename):
    ("process", round, variation) or ("recolor", source basename, colour, strength), else None."""
    for line in entry.get("processing", []):
        m = RECIPE_PROCESS_RE.match(str(line))
        if m and Path(m.group(3)).name == name:
            return "process", int(m.group(1)), int(m.group(2))
        m = RECIPE_RECOLOR_RE.match(str(line))
        if m and Path(m.group(2)).name == name:
            return "recolor", Path(m.group(1)).name, m.group(3), float(m.group(4) or 1.0)
    return None


def asset_source(asset: str, manifest: dict, repo: Path, concepts: Path) -> dict:
    """The image a refine of the shipped `asset` starts from (sim-7bu.7, "refine shipped art").

    Unlike `pick_ref` (a reference for a NEW sprite, from a same-family other asset), this is the
    asset's OWN origin, from the LAST manifest entry that lists it (later entries reskin earlier ones):
      1. a `processing` recipe line `process round-N/vK.png -> <file>`;
      2. a recolour recipe `recolor <base> -> <file> --color #hex`: follow it to the base's own
         source and return the recolour steps too (refine the base, re-apply the recolour);
      3. the entry's `source` field (`name=rN/vK`, or one bare `rN/vK`; a `cells` crop is not
         full-size and doesn't count);
      4. `pick.json` of the entry's issue, when the entry lists exactly one file;
    and the concept file must exist under <concepts>/<issue>/round-N/vK.png. Otherwise the shipped
    PNG (img2img snaps it to the SDXL bucket for its aspect)."""
    shipped = shipped_assets(manifest, repo)
    if asset not in shipped:
        die(f"{asset} is not a shipped file in the manifest (or not on disk under {repo})")
    entry = shipped[asset]
    issue = entry.get("issue", "")
    files = [g for f in entry.get("files", []) for g in expand_braces(f)]
    by_name = {Path(f).name: f for f in files}
    recolor: list[dict] = []
    cur, seen, how, pick = asset, set(), None, None
    while True:
        name = Path(cur).name
        if name in seen:
            die(f"recolour loop in the manifest recipe for {asset}")
        seen.add(name)
        step = recipe_step(entry, name)
        if step and step[0] == "recolor":
            base = by_name.get(step[1], str(Path(cur).parent / step[1]))
            recolor.insert(0, {"from": base, "to": cur, "color": step[2], "strength": step[3]})
            cur = base
            continue
        if step:
            pick, how = step[1:], "recipe"
        elif (cp := concept_pick(entry, cur)):
            pick, how = cp, "source field"
        elif len(files) == 1 and (pj := concepts / issue / "pick.json").is_file():
            m = ROUND_RE.search(str(json.loads(pj.read_text()).get("ref", "")))
            if m:
                pick, how = (int(m.group(1)), int(m.group(2))), "pick.json"
        break
    older = [e.get("issue", "") for e in manifest.get("asset", []) if e is not entry
             and any(asset in expand_braces(f) for f in e.get("files", []))]
    out = {"asset": asset, "issue": issue, "entry": entry.get("id", ""), "recolor": recolor,
           "superseded": older}  # earlier entries that listed this file; their picks are an older look
    if recolor:
        out["base"] = cur
    if pick:
        full = concepts / issue / f"round-{pick[0]}" / f"v{pick[1]}.png"
        label = f"r{pick[0]}/v{pick[1]}"
        if full.is_file():
            via = f" via the recolour of {cur}" if recolor else ""
            return out | {"source": str(full), "kind": "pick", "pick": label,
                          "reason": f"its own full-size concept pick {issue} {label} ({how}){via}"}
        why = f"its pick {issue} {label} ({how}) is not on disk at {full}"
    else:
        why = f"no full-size concept pick for it in {issue}'s manifest entry"
    out.pop("base", None)  # the shipped PNG is the asset itself, not the recolour base
    return out | {"source": str(repo / asset), "kind": "shipped", "pick": None, "recolor": [],
                  "reason": f"{why}, so the shipped PNG"}


def cmd_source(args):
    print(json.dumps(asset_source(args.asset, load_manifest(args), Path(args.repo).expanduser().resolve(),
                                  concepts_dir(args)), indent=2))


def load_manifest(args) -> dict:
    import tomllib  # 3.11+
    repo = Path(args.repo).expanduser()
    manifest_path = Path(args.manifest) if args.manifest else repo / "art" / "manifest.toml"
    if not manifest_path.is_file():
        die(f"manifest not found: {manifest_path}")
    return tomllib.loads(manifest_path.read_text())


def cmd_ref_pick(args):
    repo = Path(args.repo).expanduser()
    print(json.dumps(pick_ref(args.asset, load_manifest(args), repo, concepts_dir(args), args.brief_ref,
                              args.default_ref),
                     indent=2))


def main(argv: list[str] | None = None):
    ap = argparse.ArgumentParser(prog="artgen", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--concepts-dir")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("models").set_defaults(fn=cmd_models)

    g = sub.add_parser("gen")
    g.add_argument("--issue", required=True)
    g.add_argument("--backend", choices=["openrouter", "comfy"], default="openrouter")
    g.add_argument("--model", help="OpenRouter model id (required for openrouter); a label for comfy")
    g.add_argument("--prompt")
    g.add_argument("--prompt-file")
    g.add_argument("--n", type=int, default=4)
    g.add_argument("--ref", action="append", help="reference image (repeatable)")
    g.add_argument("--round", type=int)
    g.add_argument("--feedback", help="the user feedback this round answers (shown on the sheet)")
    g.add_argument("--feedback-pos", help="positive tags the --feedback became (comfy; shown on the sheet)")
    g.add_argument("--feedback-neg", help="negative tags the --feedback became (comfy; shown on the sheet)")
    g.add_argument("--strict", action="store_true",
                   help="comfy: exit 3 before generating if the prompt has lint findings (default: warn)")
    g.add_argument("--ref-note", help="why this --ref was chosen (recorded in meta.json as ref_note)")
    c = g.add_argument_group("comfy backend")
    c.add_argument("--workflow", help="ComfyUI API-format workflow JSON (Workflow → Export (API))")
    c.add_argument("--negative", help="negative prompt (artgen:negative)")
    c.add_argument("--negative-file")
    c.add_argument("--seed", type=int, help="seed for v1; variation i uses seed+i-1 (default random)")
    c.add_argument("--size", help="generation WxH (artgen:size)")
    c.add_argument("--control", help="control PNG for artgen:control (overrides --control-size)")
    c.add_argument("--denoise", type=float,
                   help=f"img2img strength 0..1 for artgen:denoise (default {DENOISE_DEFAULT} when the workflow has that slot)")
    c.add_argument("--steps", type=int,
                   help=f"sampler steps for the artgen:sampler node(s) ({STEPS_RANGE[0]}..{STEPS_RANGE[1]}; "
                        "default: the graph's own value)")
    c.add_argument("--cfg", type=float,
                   help=f"CFG scale for the artgen:sampler node(s) (above {CFG_RANGE[0]:g}, at most "
                        f"{CFG_RANGE[1]:g}; default: the graph's own value)")
    c.add_argument("--refine", choices=["refine", "variants"],
                   help="mark this img2img round as a refine/variants round of an existing image "
                        "(recorded as meta.refine; the sheet shows the source next to the results)")
    c.add_argument("--refine-from", metavar="LABEL",
                   help="what the source image is, e.g. r3/v2 or assets/sprites/brick.png (default: the --ref path)")
    c.add_argument("--control-size", help="asset WxH: draw a rounded-rect silhouette at that aspect as the control")
    c.add_argument("--ref-prep", choices=REF_PREP_MODES,
                   help="prepare --ref before upload: auto (default) floods a key-coloured border to light grey, "
                        "grey also makes it greyscale, none sends it as-is (pass art.comfy.ref_prep)")
    c.add_argument("--ref-key", action="append", metavar="HEX",
                   help=f"key colour for --ref-prep (repeatable; default {' '.join(REF_KEYS_DEFAULT)})")
    c.add_argument("--ref-bg", metavar="HEX", help=f"colour a key border is flooded to (default {REF_BG_DEFAULT})")
    c.add_argument("--timeout", type=float, default=600, help="seconds to wait per variation (default 600)")
    c.add_argument("--keep-loaded", action="store_true",
                   help="don't unload ComfyUI's models after the round (faster back-to-back rounds)")
    c.add_argument("--comfy-url", help=f"default $COMFYUI_URL or {COMFY_DEFAULT_URL}")
    g.set_defaults(fn=cmd_gen)

    rp = sub.add_parser("ref-pick", help="choose the --ref for a ref-style sprite round")
    rp.add_argument("--asset", required=True, help="repo-relative path of the sprite being made (brief contract)")
    rp.add_argument("--brief-ref", help="the brief's ref: line (a path, or none)")
    rp.add_argument("--default-ref", help="pinned reference (art.comfy.ref_image); wins over the family pick")
    rp.add_argument("--repo", default=".", help="repo root (default .)")
    rp.add_argument("--manifest", help="default <repo>/art/manifest.toml")
    rp.set_defaults(fn=cmd_ref_pick)

    so = sub.add_parser("source", help="the image a refine of a shipped asset starts from (its own pick)")
    so.add_argument("--asset", required=True, help="repo-relative path of the shipped file to refine")
    so.add_argument("--repo", default=".", help="repo root (default .)")
    so.add_argument("--manifest", help="default <repo>/art/manifest.toml")
    so.set_defaults(fn=cmd_source)

    ci = sub.add_parser("comfy-info")
    ci.add_argument("--workflow")
    ci.add_argument("--comfy-url")
    ci.set_defaults(fn=cmd_comfy_info)

    for name, fn in (("sheet", cmd_sheet), ("cost", cmd_cost)):
        s = sub.add_parser(name)
        s.add_argument("--issue", required=True)
        s.set_defaults(fn=fn)

    pk = sub.add_parser("pick")
    pk.add_argument("--issue", required=True)
    pk.add_argument("ref", help="r<round>/v<variation>")
    pk.add_argument("--note")
    pk.set_defaults(fn=cmd_pick)

    pr = sub.add_parser("process")
    pr.add_argument("input")
    pr.add_argument("output")
    pr.add_argument("--size")
    pr.add_argument("--bg", choices=["key", "flood", "none"], default="flood")
    pr.add_argument("--key-color", default="#ff00ff")
    pr.add_argument("--tolerance", type=int, default=40)
    pr.add_argument("--trim", action="store_true")
    pr.add_argument("--fit", choices=["contain", "cover", "stretch"], default="contain")
    pr.add_argument("--pixel", action="store_true", help="nearest-neighbour resampling (pixel art)")
    pr.add_argument("--slice", metavar="L,T,R,B",
                    help="9-slice frame: keep the exact size (no --trim), pad odd sizes to even in the centre,"
                         " reject insets that don't fit")
    pr.set_defaults(fn=cmd_process)

    rc = sub.add_parser("recolor")
    rc.add_argument("input")
    rc.add_argument("output")
    rc.add_argument("--color", required=True)
    rc.add_argument("--strength", type=float, default=1.0)
    rc.set_defaults(fn=cmd_recolor)

    pa = sub.add_parser("pack")
    pa.add_argument("output")
    pa.add_argument("frames", nargs="+")
    pa.add_argument("--cols", type=int)
    pa.add_argument("--padding", type=int, default=0)
    pa.set_defaults(fn=cmd_pack)

    v = sub.add_parser("verify")
    v.add_argument("file")
    v.add_argument("--size")
    v.add_argument("--alpha", action="store_true")
    v.add_argument("--max-kb", type=float)
    v.add_argument("--slice", metavar="L,T,R,B", help="also run the 9-slice checks (insets, even, centre, sides, corners)")
    v.add_argument("--tile-sides", action="store_true", help="sides tile (a seamless pattern): skip the sides check")
    v.set_defaults(fn=cmd_verify)

    sp = sub.add_parser("slice-preview", help="a 9-slice frame at the look-check sizes x UiScales, one PNG")
    sp.add_argument("image")
    sp.add_argument("--slice", metavar="L,T,R,B", required=True)
    sp.add_argument("--tile-sides", action="store_true", help="tile the sides instead of stretching them")
    sp.add_argument("--out", help="PNG path (default: <concepts>/_slice/<image stem>.png)")
    sp.set_defaults(fn=cmd_slice_preview)

    args = ap.parse_args(argv)
    args.fn(args)


if __name__ == "__main__":
    main()
