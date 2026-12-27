#!/usr/bin/env python3
"""
Graveblood — Music Editor (Standalone DAWN.graveblood + Local SF2 / GBA Export Bridge)

    python3 server.py                 # http://127.0.0.1:8775 (opens browser)
    python3 server.py --port 8775 --no-browser
    python3 server.py --project /path/to/game/project --sf2 /path/to/soundfont.sf2
"""
import argparse
import base64
import json
import mimetypes
import os
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import gbexport  # noqa: E402
import sf2core  # noqa: E402

LOCK = threading.Lock()
DEFAULT_GAME_PROJECT = Path(__file__).resolve().parents[2] / "project"
DEFAULT_DAWN_DIR = Path("/home/nikita/Проекты/nikita-os/modules/dawn.os/public/js/apps/dawn")
CONFIG_PATH = HERE / "config.json"
STATIC_DIR = HERE / "static"
PROJECTS_DIR = HERE / "projects"
CACHE_DIR = HERE / "_cache"

CFG = {}
SF2_CACHE = {}


def load_cfg(args):
    saved = {}
    if CONFIG_PATH.exists():
        try:
            saved = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        except Exception:
            saved = {}

    game_proj = args.project or saved.get("gameProjectDir") or str(DEFAULT_GAME_PROJECT)
    raw_sf2_list = saved.get("sf2Paths") if isinstance(saved.get("sf2Paths"), list) else []
    sf2_paths = gbexport._normalize_sf2_paths(args.sf2 or saved.get("sf2Path") or "", raw_sf2_list)
    if args.sf2:
        # Put CLI --sf2 first while preserving other saved soundfonts
        p_cli = str(Path(args.sf2).expanduser())
        sf2_paths = [p_cli, *[p for p in sf2_paths if p != p_cli]]
    if not sf2_paths:
        # Auto-discover an .sf2 if user has one in standard places
        for cand in [
            Path("/usr/share/sounds/sf2/FluidR3_GM.sf2"),
            Path("/usr/share/soundfonts/FluidR3_GM.sf2"),
            Path("/usr/share/soundfonts/default.sf2"),
        ]:
            if cand.exists():
                sf2_paths = [str(cand)]
                break

    dawn_dir = Path(args.dawn_dir or saved.get("dawnDir") or DEFAULT_DAWN_DIR)
    if not dawn_dir.exists():
        # Fallback to materialized nikita-os path
        alt = Path("/home/nikita/Проекты/nikita-os/public/js/apps/dawn")
        if alt.exists():
            dawn_dir = alt

    CFG.update({
        "gameProjectDir": str(Path(game_proj).expanduser()),
        "sf2Path": sf2_paths[0] if sf2_paths else "",
        "sf2Paths": sf2_paths,
        "projectsDir": str(Path(saved.get("projectsDir") or PROJECTS_DIR)),
        "dawnDir": str(dawn_dir),
    })
    Path(CFG["projectsDir"]).mkdir(parents=True, exist_ok=True)
    CACHE_DIR.mkdir(parents=True, exist_ok=True)


def save_cfg():
    CONFIG_PATH.write_text(json.dumps({
        "gameProjectDir": CFG["gameProjectDir"],
        "sf2Path": CFG["sf2Path"],
        "sf2Paths": CFG["sf2Paths"],
        "projectsDir": CFG["projectsDir"],
        "dawnDir": CFG["dawnDir"],
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def get_sf2(sf2_path: str | None = None) -> dict | None:
    p = sf2_path or CFG.get("sf2Path") or ""
    if not p or not Path(p).is_file():
        return None
    mt = Path(p).stat().st_mtime
    cached = SF2_CACHE.get(p)
    if cached and cached.get("mtime") == mt:
        return cached["data"]
    data = sf2core.parse_sf2(p)
    SF2_CACHE[p] = {"mtime": mt, "data": data}
    return data


def list_dawn_projects() -> list[dict]:
    pdir = Path(CFG["projectsDir"])
    pdir.mkdir(parents=True, exist_ok=True)
    out = []
    for f in sorted(pdir.glob("*.dawn")):
        st = f.stat()
        out.append({"name": f.stem, "file": f.name, "path": str(f), "size": st.st_size, "mtime": int(st.st_mtime)})
    return out


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _cors_headers(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")

    def _send_bytes(self, code: int, body: bytes, ctype: str):
        self.send_response(code)
        self._cors_headers()
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, obj):
        self._send_bytes(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def _read_json(self) -> dict:
        n = int(self.headers.get("Content-Length") or "0")
        raw = self.rfile.read(n) if n > 0 else b"{}"
        return json.loads(raw.decode("utf-8"))

    def do_OPTIONS(self):
        self.send_response(204)
        self._cors_headers()
        self.end_headers()

    def do_GET(self):
        u = urlparse(self.path)
        p = u.path
        qs = {k: v[0] for k, v in parse_qs(u.query).items()}

        try:
            if p == "/" or p == "/index.html":
                return self._serve_file(STATIC_DIR / "index.html")

            if p.startswith("/dawn/"):
                rel = p[len("/dawn/"):].lstrip("/")
                target = (Path(CFG["dawnDir"]) / rel).resolve()
                root = Path(CFG["dawnDir"]).resolve()
                if root not in target.parents and target != root:
                    return self._json(403, {"error": "Forbidden"})
                return self._serve_file(target)

            if p == "/api/fs":
                fp = Path(qs.get("path", ""))
                if not fp.is_absolute():
                    cand = Path(CFG["projectsDir"]) / fp
                    if cand.exists():
                        fp = cand
                    else:
                        fp = Path(CFG["gameProjectDir"]) / fp
                if not fp.is_file():
                    return self._json(404, {"error": f"File not found: {fp}"})
                return self._serve_file(fp)

            if p == "/api/files/list":
                return self._json(200, {"projectsDir": CFG["projectsDir"], "projects": list_dawn_projects()})

            if p == "/api/config" or p == "/api/gb/ping":
                return self._json(200, {
                    "ok": True,
                    "gameProjectDir": CFG["gameProjectDir"],
                    "sf2Path": CFG["sf2Path"],
                    "sf2Paths": CFG["sf2Paths"],
                    "projectsDir": CFG["projectsDir"],
                })

            if p == "/api/gb/status":
                with LOCK:
                    proj_dir = Path(qs.get("projectDir") or CFG["gameProjectDir"])
                    st = gbexport.scan_project(proj_dir)
                    paths = list(CFG.get("sf2Paths") or [])
                    if not paths and st.get("sf2Paths"):
                        paths = list(st["sf2Paths"])
                    if not paths and st.get("sf2Path"):
                        paths = [st["sf2Path"]]
                    sf2_infos = []
                    for sf2_p in paths:
                        if not sf2_p:
                            continue
                        if Path(sf2_p).is_file():
                            try:
                                d = get_sf2(sf2_p)
                                sf2_infos.append({
                                    "path": d["path"],
                                    "name": d["name"],
                                    "presetCount": len(d["presets"]),
                                    "sampleCount": len(d["samples"]),
                                })
                            except Exception as e:
                                sf2_infos.append({"path": sf2_p, "name": Path(sf2_p).name, "error": str(e)})
                        else:
                            sf2_infos.append({"path": sf2_p, "name": Path(sf2_p).name, "error": "Файл не найден"})
                    st["sf2Paths"] = paths
                    st["sf2Path"] = paths[0] if paths else ""
                    st["sf2Infos"] = sf2_infos
                    st["sf2Info"] = sf2_infos[0] if sf2_infos else None
                    st["projectsDir"] = CFG["projectsDir"]
                    st["dawnProjects"] = list_dawn_projects()
                    return self._json(200, st)

            if p == "/api/gb/sf2/presets":
                one_sf2 = qs.get("sf2")
                if one_sf2:
                    d = get_sf2(one_sf2)
                    if not d:
                        return self._json(200, {"presets": [], "samples": [], "soundfonts": [], "error": "SoundFont не найден"})
                    prs = [{**pr, "sf2Path": d["path"], "sf2Name": d["name"]} for pr in d["presets"]]
                    sms = [{**sm, "sf2Path": d["path"], "sf2Name": d["name"]} for sm in d["samples"]]
                    return self._json(200, {
                        "path": d["path"], "name": d["name"], "paths": [d["path"]],
                        "soundfonts": [{"path": d["path"], "name": d["name"], "presets": prs, "samples": sms}],
                        "presets": prs, "samples": sms,
                    })
                paths = list(CFG.get("sf2Paths") or [])
                if not paths and CFG.get("sf2Path"):
                    paths = [CFG["sf2Path"]]
                soundfonts = []
                merged_presets = []
                merged_samples = []
                for sp in paths:
                    try:
                        d = get_sf2(sp)
                    except Exception:
                        d = None
                    if not d:
                        continue
                    prs = [{**pr, "sf2Path": d["path"], "sf2Name": d["name"]} for pr in d["presets"]]
                    sms = [{**sm, "sf2Path": d["path"], "sf2Name": d["name"]} for sm in d["samples"]]
                    soundfonts.append({"path": d["path"], "name": d["name"], "presets": prs, "samples": sms})
                    merged_presets.extend(prs)
                    merged_samples.extend(sms)
                if not soundfonts:
                    return self._json(200, {"presets": [], "samples": [], "soundfonts": [], "paths": [], "error": "SoundFont не выбран или не найден"})
                return self._json(200, {
                    "path": soundfonts[0]["path"],
                    "name": soundfonts[0]["name"],
                    "paths": [sf["path"] for sf in soundfonts],
                    "soundfonts": soundfonts,
                    "presets": merged_presets,
                    "samples": merged_samples,
                })

            if p == "/api/gb/pads/raw_wav":
                en = gbexport.sanitize_enum(qs.get("enum", ""))
                raw_f = gbexport.RAW_PADS_DIR / f"{en}.wav"
                if not raw_f.is_file():
                    return self._json(404, {"error": f"Raw pad WAV not found: {en}"})
                return self._send_bytes(200, raw_f.read_bytes(), "audio/wav")

            if p == "/api/gb/sf2/sample_wav":
                sr = int(qs["sr"]) if "sr" in qs and qs["sr"].isdigit() else 16384
                if qs.get("mode") == "custom" or qs.get("custom"):
                    cpath = gbexport.resolve_custom_sample_path(qs.get("custom", ""))
                    root = int(qs.get("root", "60"))
                    wb, _info = sf2core.extract_custom_sample_wav(cpath, target_sr=sr, root_note=root)
                    return self._send_bytes(200, wb, "audio/wav")
                sf2_p = qs.get("sf2") or CFG["sf2Path"]
                if qs.get("mode") == "preset" or qs.get("sampleId") == "preset":
                    bank = int(qs.get("bank", "0"))
                    preset = int(qs.get("preset", "0"))
                    note = int(qs.get("note", "60"))
                    wb, _info = sf2core.extract_sf2_preset_pad(sf2_p, bank, preset, midi_note=note, cache_dir=CACHE_DIR, target_sr=sr)
                    return self._send_bytes(200, wb, "audio/wav")
                sid = int(qs.get("sampleId", "0"))
                wb, _info = sf2core.extract_sf2_sample(sf2_p, sid, target_sr=None if "sr" not in qs else sr)
                return self._send_bytes(200, wb, "audio/wav")

            if p == "/api/gb/sf2/sample_info":
                sr = int(qs["sr"]) if "sr" in qs and qs["sr"].isdigit() else 16384
                if qs.get("mode") == "custom" or qs.get("custom"):
                    cpath = gbexport.resolve_custom_sample_path(qs.get("custom", ""))
                    root = int(qs.get("root", "60"))
                    _wb, info = sf2core.extract_custom_sample_wav(cpath, target_sr=sr, root_note=root)
                    return self._json(200, info)
                sf2_p = qs.get("sf2") or CFG["sf2Path"]
                if qs.get("mode") == "preset" or qs.get("sampleId") == "preset":
                    bank = int(qs.get("bank", "0"))
                    preset = int(qs.get("preset", "0"))
                    note = int(qs.get("note", "60"))
                    _wb, info = sf2core.extract_sf2_preset_pad(sf2_p, bank, preset, midi_note=note, cache_dir=CACHE_DIR, target_sr=sr)
                    return self._json(200, info)
                sid = int(qs.get("sampleId", "0"))
                _wb, info = sf2core.extract_sf2_sample(sf2_p, sid, target_sr=sr)
                return self._json(200, info)

            if p == "/api/gb/sf2/preview":
                note = int(qs.get("note", "60"))
                dur = float(qs.get("dur", "1.2"))
                fade_out_raw = qs.get("fadeOutFrom", "")
                fade_out_from = float(fade_out_raw) if fade_out_raw not in ("", "null", "none") else None
                vel = int(qs.get("vel", "110"))
                gba = qs.get("gba", "0") == "1"
                sr = 16384 if gba else 44100
                if qs.get("custom"):
                    cpath = gbexport.resolve_custom_sample_path(qs["custom"])
                    if not cpath.is_file():
                        return self._json(404, {"error": f"Свой семпл не найден: {cpath.name}"})
                    root = int(qs.get("root", "60"))
                    wav_p = sf2core.render_custom_sample_note(
                        cpath, root, note, CACHE_DIR,
                        duration_sec=dur, velocity=vel, sample_rate=sr,
                        trim_silence=False, quantize_8bit=gba, fade_out_from_sec=fade_out_from,
                    )
                    return self._serve_file(wav_p)
                sf2_p = qs.get("sf2") or CFG["sf2Path"]
                if not sf2_p or not Path(sf2_p).is_file():
                    return self._json(400, {"error": "SoundFont (.sf2) не подключён"})
                bank = int(qs.get("bank", "0"))
                preset = int(qs.get("preset", "0"))
                wav_p = sf2core.render_sf2_single_note(
                    sf2_p, bank, preset, note, CACHE_DIR,
                    duration_sec=dur, velocity=vel, sample_rate=sr,
                    trim_silence=False, quantize_8bit=gba, fade_out_from_sec=fade_out_from,
                )
                return self._serve_file(wav_p)

            if p == "/api/gb/track/import":
                name = qs.get("name", "")
                with LOCK:
                    proj_dir = Path(CFG["gameProjectDir"])
                    dawn_proj = gbexport.reverse_import_track(proj_dir, name)
                    return self._json(200, {"project": dawn_proj})

            if p == "/api/gb/browse":
                raw_path = qs.get("path") or CFG["gameProjectDir"]
                cur = Path(raw_path).expanduser()
                if cur.is_file():
                    cur = cur.parent
                if not cur.exists():
                    cur = Path.home()
                dirs = []
                files = []
                ext_filter = qs.get("ext", "")
                for child in sorted(cur.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower())):
                    if child.name.startswith("."):
                        continue
                    if child.is_dir():
                        dirs.append({"name": child.name, "path": str(child)})
                    elif not ext_filter or child.suffix.lower() in ext_filter.split(","):
                        files.append({"name": child.name, "path": str(child), "size": child.stat().st_size})
                return self._json(200, {
                    "cwd": str(cur),
                    "parent": str(cur.parent) if cur.parent != cur else None,
                    "dirs": dirs,
                    "files": files,
                })

            return self._json(404, {"error": f"Unknown endpoint: {p}"})
        except Exception as e:
            return self._json(500, {"error": str(e)})

    def do_POST(self):
        u = urlparse(self.path)
        p = u.path
        try:
            body = self._read_json()

            if p == "/api/files/save":
                raw_p = str(body.get("path") or "projects/track.dawn")
                fp = Path(raw_p)
                if not fp.is_absolute():
                    name = fp.name if fp.name.endswith(".dawn") else fp.name + ".dawn"
                    fp = Path(CFG["projectsDir"]) / name
                fp.parent.mkdir(parents=True, exist_ok=True)
                fp.write_text(str(body.get("data", "")), encoding="utf-8", newline="\n")
                return self._json(200, {"ok": True, "path": str(fp)})

            if p == "/api/files/delete":
                fp = Path(str(body.get("path") or ""))
                if fp.is_file() and fp.suffix == ".dawn":
                    fp.unlink()
                    return self._json(200, {"ok": True})
                return self._json(404, {"error": "File not found"})

            if p == "/api/config" or p == "/api/gb/config":
                with LOCK:
                    if "gameProjectDir" in body and body["gameProjectDir"]:
                        CFG["gameProjectDir"] = str(Path(body["gameProjectDir"]).expanduser())
                    if "sf2Paths" in body and isinstance(body["sf2Paths"], list):
                        CFG["sf2Paths"] = gbexport._normalize_sf2_paths("", body["sf2Paths"])
                        CFG["sf2Path"] = CFG["sf2Paths"][0] if CFG["sf2Paths"] else ""
                    if body.get("addSf2Path"):
                        CFG["sf2Paths"] = gbexport._normalize_sf2_paths(body["addSf2Path"], CFG.get("sf2Paths"))
                        if not CFG["sf2Path"] and CFG["sf2Paths"]:
                            CFG["sf2Path"] = CFG["sf2Paths"][0]
                    if body.get("removeSf2Path"):
                        rem = str(Path(body["removeSf2Path"]).expanduser())
                        CFG["sf2Paths"] = [x for x in (CFG.get("sf2Paths") or []) if x != rem and x != body["removeSf2Path"]]
                        CFG["sf2Path"] = CFG["sf2Paths"][0] if CFG["sf2Paths"] else ""
                    if "sf2Path" in body and "sf2Paths" not in body and not body.get("addSf2Path") and not body.get("removeSf2Path"):
                        sp = str(Path(body["sf2Path"]).expanduser()) if body["sf2Path"] else ""
                        if sp:
                            CFG["sf2Paths"] = [sp, *[x for x in (CFG.get("sf2Paths") or []) if x != sp]]
                            CFG["sf2Path"] = sp
                        else:
                            CFG["sf2Path"] = ""
                    if "projectsDir" in body and body["projectsDir"]:
                        CFG["projectsDir"] = str(Path(body["projectsDir"]).expanduser())
                        Path(CFG["projectsDir"]).mkdir(parents=True, exist_ok=True)
                    save_cfg()
                    proj_dir = Path(CFG["gameProjectDir"])
                    if (proj_dir / "sounds").exists():
                        meta = gbexport.load_meta(proj_dir)
                        meta["sf2Paths"] = list(CFG["sf2Paths"])
                        meta["sf2Path"] = CFG["sf2Path"]
                        gbexport.save_meta(proj_dir, meta)
                    return self._json(200, {"ok": True, "config": CFG})

            if p == "/api/gb/samples/link":
                with LOCK:
                    proj_dir = Path(CFG["gameProjectDir"])
                    res = gbexport.link_sample(proj_dir, {**body, "sf2Path": CFG["sf2Path"]})
                    return self._json(200, res)

            if p == "/api/gb/custom_samples/upload":
                with LOCK:
                    proj_dir = Path(CFG["gameProjectDir"])
                    raw_name = str(body.get("filename") or "sample.wav")
                    stem = gbexport.sanitize_ident(Path(raw_name).stem).lower()
                    ext = Path(raw_name).suffix or ".wav"
                    data_b = base64.b64decode(str(body.get("dataBase64") or ""))
                    if not data_b:
                        return self._json(400, {"error": "Пустой файл"})
                    gbexport.CUSTOM_SAMPLES_DIR.mkdir(parents=True, exist_ok=True)
                    out_wav = gbexport.CUSTOM_SAMPLES_DIR / f"{stem}.wav"
                    sf2core.convert_custom_sample_to_wav(data_b, ext, out_wav, target_sr=44100)
                    st = gbexport.scan_project(proj_dir)
                    item = next((x for x in st.get("customSamples", []) if x["file"] == out_wav.name), None)
                    return self._json(200, {"ok": True, "sample": item, "status": st})

            if p == "/api/gb/custom_samples/delete":
                with LOCK:
                    proj_dir = Path(CFG["gameProjectDir"])
                    cpath = gbexport.resolve_custom_sample_path(body.get("file") or body.get("name") or "")
                    if cpath.is_file():
                        cpath.unlink()
                    return self._json(200, {"ok": True, "status": gbexport.scan_project(proj_dir)})

            if p == "/api/gb/pads/prepare_wav":
                res = gbexport.prepare_wav_pad(body)
                return self._json(200, res)

            if p == "/api/gb/pads/render_chord":
                sf2_p = body.get("sf2Path") or CFG["sf2Path"]
                res = gbexport.render_chord_pad(sf2_p, {
                    **body,
                    "sf2Paths": body.get("sf2Paths") or CFG.get("sf2Paths") or ([sf2_p] if sf2_p else []),
                })
                return self._json(200, res)

            if p == "/api/gb/pads/save":
                with LOCK:
                    proj_dir = Path(CFG["gameProjectDir"])
                    sf2_p = body.get("sf2Path") or CFG["sf2Path"]
                    is_wav = body.get("source") == "wav_base64" or bool(body.get("wavBase64"))
                    is_custom = not is_wav and (body.get("source") == "custom" or bool(body.get("customSample")))
                    if not is_wav and not is_custom and (not sf2_p or not Path(sf2_p).is_file()):
                        return self._json(400, {"error": "SoundFont (.sf2) не подключён"})
                    res = gbexport.save_pad_from_sf2(proj_dir, sf2_p, body)
                    return self._json(200, res)

            if p == "/api/gb/export":
                with LOCK:
                    proj_dir = Path(CFG["gameProjectDir"])
                    sf2_p = body.get("sf2Path") or CFG["sf2Path"]
                    body_with_paths = {**body, "sf2Paths": body.get("sf2Paths") or CFG.get("sf2Paths") or ([sf2_p] if sf2_p else [])}
                    res = gbexport.export_track(proj_dir, sf2_p, body_with_paths)
                    return self._json(200, res)

            if p == "/api/gb/track/delete":
                with LOCK:
                    proj_dir = Path(CFG["gameProjectDir"])
                    res = gbexport.delete_track(proj_dir, body["trackName"], bool(body.get("purgeUnused", True)))
                    return self._json(200, res)

            if p == "/api/gb/samples/purge":
                with LOCK:
                    proj_dir = Path(CFG["gameProjectDir"])
                    res = gbexport.purge_unused_samples(proj_dir)
                    return self._json(200, res)

            if p == "/api/gb/instruments/save":
                with LOCK:
                    proj_dir = Path(CFG["gameProjectDir"])
                    sf2_p = body.get("sf2Path") or CFG["sf2Path"]
                    res = gbexport.save_instrument_profile(proj_dir, sf2_p, body)
                    return self._json(200, res)

            return self._json(404, {"error": f"Unknown endpoint: {p}"})
        except Exception as e:
            return self._json(500, {"error": str(e)})

    def _serve_file(self, path: Path):
        if not path.is_file():
            return self._json(404, {"error": f"Not found: {path}"})
        data = path.read_bytes()
        ctype, _ = mimetypes.guess_type(str(path))
        if path.suffix == ".js" or path.suffix == ".mjs":
            ctype = "text/javascript; charset=utf-8"
        elif path.suffix == ".css":
            ctype = "text/css; charset=utf-8"
        elif path.suffix == ".html":
            ctype = "text/html; charset=utf-8"
        elif path.suffix == ".wav":
            ctype = "audio/wav"
        elif not ctype:
            ctype = "application/octet-stream"
        self._send_bytes(200, data, ctype)


def main():
    ap = argparse.ArgumentParser(description="DAWN.graveblood Music Editor")
    ap.add_argument("--port", type=int, default=8775)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--project", default=None, help="Game project directory (default: CFA_Engine/project)")
    ap.add_argument("--sf2", default=None, help="Path to .sf2 SoundFont")
    ap.add_argument("--dawn-dir", default=None, help="Path to modules/dawn.os/public/js/apps/dawn")
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args()

    load_cfg(args)
    srv = ThreadingHTTPServer((args.host, args.port), Handler)
    url = f"http://{args.host}:{args.port}/"
    print(f"DAWN.graveblood Music Editor running at {url}")
    print(f"  Game project : {CFG['gameProjectDir']}")
    print(f"  SoundFont    : {CFG['sf2Path'] or '(not configured yet)'}")
    print(f"  DAWN module  : {CFG['dawnDir']}")
    print(f"  .dawn folder : {CFG['projectsDir']}")

    if not args.no_browser:
        threading.Timer(0.4, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    main()
