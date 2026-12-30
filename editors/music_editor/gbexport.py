#!/usr/bin/env python3
"""
Graveblood project scanner, exporter, pad manager, track cleaner, and reverse importer.
Metadata lives inside <game_project>/sounds/for-music/tracker_meta.json.
"""
import base64
import hashlib
import io
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import time
import wave
from pathlib import Path

import numpy as np

from sf2core import (
    FFMPEG_BIN,
    _finalize_pcm16,
    _midi_program_evs,
    _midi_rpn_pitch_range,
    build_midi_bytes,
    extract_custom_sample_wav,
    extract_sf2_preset_pad,
    extract_sf2_sample,
    extract_wav_pad,
    render_custom_sample_note,
    render_midi_to_wav,
    render_sf2_single_note,
    shift_wav_file_pcm16,
    trim_wav_to_loop,
)

SAMPLE_RATE = 16384
CUSTOM_SAMPLES_DIR = Path(__file__).resolve().parent / "custom_samples"
RAW_PADS_DIR = Path(__file__).resolve().parent / "_cache" / "rawpads"
META_REL = Path("sounds/for-music/tracker_meta.json")
BASE_PROTECTED_ENUMS = {
    "TRK_SND_CRASH",
    "TRK_SND_HIHAT_CLOSED",
    "TRK_SND_HIHAT_OPEN",
    "TRK_SND_KICK",
    "TRK_SND_SNARE",
}


def find_wav2incl(project_dir: Path) -> Path | None:
    candidates = [
        project_dir.parent / "tools" / "wav2incl",
        Path(__file__).resolve().parents[2] / "tools" / "wav2incl",
    ]
    for c in candidates:
        if c.exists() and os.access(c, os.X_OK):
            return c
    return None


def read_text(path: Path) -> str:
    data = path.read_bytes()
    for enc in ("utf-8", "cp1251"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1")


def write_text_lf(path: Path, text: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text.replace("\r\n", "\n"), encoding="utf-8", newline="\n")


def sanitize_ident(name: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9_]+", "_", str(name or "track")).strip("_")
    if not s:
        s = "track"
    if s[0].isdigit():
        s = "t_" + s
    return s


def sanitize_enum(name: str) -> str:
    s = re.sub(r"[^A-Za-z0-9_]+", "_", str(name or "SMP")).strip("_").upper()
    if not s:
        s = "SMP"
    if s[0].isdigit():
        s = "S_" + s
    return s


def _normalize_sf2_paths(sf2_path: str = "", sf2_paths: list[str] | None = None) -> list[str]:
    out = []
    seen = set()
    for raw in [*(sf2_paths or []), *([sf2_path] if sf2_path else [])]:
        s = str(raw or "").strip()
        if not s:
            continue
        norm = str(Path(s).expanduser())
        if norm not in seen:
            seen.add(norm)
            out.append(norm)
    return out


def _resolve_sf2_path(requested: str | None, available_paths: list[str], fallback: str = "") -> str:
    req = str(requested or "").strip()
    if req:
        p = Path(req).expanduser()
        if p.is_file():
            return str(p)
        bname = p.name
        for cand in available_paths:
            if cand == req or Path(cand).name == bname:
                return cand
    if fallback and Path(fallback).expanduser().is_file():
        return str(Path(fallback).expanduser())
    for cand in available_paths:
        if Path(cand).expanduser().is_file():
            return str(Path(cand).expanduser())
    return req or fallback or (available_paths[0] if available_paths else "")


def resolve_custom_sample_path(name: str, custom_dir: Path | None = None) -> Path:
    cdir = (custom_dir or CUSTOM_SAMPLES_DIR).resolve()
    raw = str(name or "").removeprefix("custom:").strip()
    if not raw:
        raise ValueError("Missing custom sample name")
    target = (cdir / Path(raw).name).resolve()
    if target.parent != cdir:
        raise ValueError("Invalid custom sample path")
    return target


def list_custom_samples(custom_dir: Path | None = None) -> list[dict]:
    cdir = custom_dir or CUSTOM_SAMPLES_DIR
    if not cdir.exists():
        return []
    out = []
    for f in sorted(cdir.glob("*.wav"), key=lambda x: x.name.lower()):
        try:
            with wave.open(str(f), "rb") as w:
                sr = w.getframerate() or 44100
                dur_sec = round(w.getnframes() / float(sr), 2)
                len16k = (max(4, int(round(w.getnframes() * SAMPLE_RATE / float(sr)))) // 4) * 4
            file_hash = hashlib.sha1(f.read_bytes()).hexdigest()[:12]
        except Exception:
            dur_sec = 0.0
            len16k = 0
            file_hash = ""
        out.append({
            "file": f.name,
            "name": f.stem,
            "path": str(f),
            "durSec": dur_sec,
            "length16k": len16k,
            "hash": file_hash,
        })
    return out


def load_meta(project_dir: Path) -> dict:
    mp = project_dir / META_REL
    if mp.exists():
        try:
            d = json.loads(mp.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                d.setdefault("samples", {})
                d.setdefault("tracks", {})
                d.setdefault("instruments", {})
                paths = _normalize_sf2_paths(d.get("sf2Path", ""), d.get("sf2Paths"))
                d["sf2Paths"] = paths
                d["sf2Path"] = paths[0] if paths else ""
                return d
        except Exception:
            pass
    return {"sf2Path": "", "sf2Paths": [], "samples": {}, "tracks": {}, "instruments": {}}


def save_meta(project_dir: Path, meta: dict):
    mp = project_dir / META_REL
    mp.parent.mkdir(parents=True, exist_ok=True)
    write_text_lf(mp, json.dumps(meta, ensure_ascii=False, indent=2) + "\n")


def backup_file(project_dir: Path, path: Path):
    if not path.exists():
        return
    bdir = Path(__file__).resolve().parent / "backups" / time.strftime("%Y%m%d_%H%M%S")
    bdir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, bdir / path.name)


def parse_res_tracker_sounds(project_dir: Path) -> list[dict]:
    """
    Parse src/audio/res_tracker_sounds.h and src/audio/res_tracker_sounds.cpp
    and pair enum entries in order with TRK_LIB_ENTRY / TRK_PAD_ENTRY rows.
    """
    h_path = project_dir / "src/audio/res_tracker_sounds.h"
    cpp_path = project_dir / "src/audio/res_tracker_sounds.cpp"
    if not h_path.exists() or not cpp_path.exists():
        return []

    h_text = read_text(h_path)
    cpp_text = read_text(cpp_path)

    m_enum = re.search(r"enum\s+TrackerSampleEntries\s*\{([\s\S]*?)\};", h_text)
    enums = []
    if m_enum:
        for line in m_enum.group(1).splitlines():
            clean = line.split("//", 1)[0].strip()
            if not clean:
                continue
            m = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)\s*(?:=\s*[^,]+)?\s*,?$", clean)
            if m and m.group(1) != "TRK_SND_COUNT":
                enums.append(m.group(1))

    m_arr = re.search(r"trackerSampleLib\s*\[\s*TRK_SND_COUNT\s*\]\s*=\s*\{([\s\S]*?)\};", cpp_text)
    lib_rows = []
    if m_arr:
        for line in m_arr.group(1).splitlines():
            clean = line.split("//", 1)[0].strip()
            if not clean:
                continue
            mp = re.match(r"TRK_PAD_ENTRY\s*\(\s*([A-Za-z_][A-Za-z0-9_]*)\s*,\s*([^,]+)\s*,\s*([^)]+)\s*\)", clean)
            if mp:
                lib_rows.append({
                    "cName": mp.group(1),
                    "isPad": True,
                    "loopStart": int(mp.group(2).strip(), 0) if mp.group(2).strip().isdigit() else 0,
                    "loopEnd": int(mp.group(3).strip(), 0) if mp.group(3).strip().isdigit() else 0,
                })
                continue
            ml = re.match(r"TRK_LIB_ENTRY\s*\(\s*([A-Za-z_][A-Za-z0-9_]*)\s*\)", clean)
            if ml:
                lib_rows.append({
                    "cName": ml.group(1),
                    "isPad": False,
                    "loopStart": 0,
                    "loopEnd": 0,
                })

    out = []
    for i, enum_name in enumerate(enums):
        row = lib_rows[i] if i < len(lib_rows) else {"cName": enum_name.lower(), "isPad": False, "loopStart": 0, "loopEnd": 0}
        cname = row["cName"]
        wav_for_music = project_dir / "sounds/for-music" / f"{cname}.wav"
        wav_root = project_dir / "sounds" / f"{cname}.wav"
        wav_path = wav_for_music if wav_for_music.exists() else (wav_root if wav_root.exists() else None)
        rom_bytes = 0
        if wav_path and wav_path.exists():
            try:
                rom_bytes = max(4, (((wav_path.stat().st_size - 44) // 2 + 3) // 4) * 4)
            except Exception:
                rom_bytes = 0
        out.append({
            "index": i,
            "enumName": enum_name,
            "cName": cname,
            "isPad": row["isPad"],
            "loopStart": row["loopStart"],
            "loopEnd": row["loopEnd"],
            "wavExists": wav_path is not None,
            "wavPath": str(wav_path) if wav_path else None,
            "romBytes": rom_bytes,
            "protected": enum_name in BASE_PROTECTED_ENUMS,
        })
    return out


def parse_tracks(project_dir: Path) -> list[dict]:
    md_h = project_dir / "src/music/music_data.h"
    md_cpp = project_dir / "src/music/music_data.cpp"
    music_dir = project_dir / "src/music"
    if not music_dir.exists():
        return []

    registered = {}
    if md_cpp.exists():
        cpp_t = read_text(md_cpp)
        for m in re.finditer(r"^\s*&\s*(trackerSong_\w+)\s*,?\s*(?://\s*(\w+))?", cpp_t, re.MULTILINE):
            registered[m.group(1)] = m.group(2) or ""

    tracks = []
    for f in sorted(music_dir.glob("track_*.cpp")):
        text = read_text(f)
        m_song = re.search(r"const\s+TrackerSong\s+(trackerSong_\w+)\s*=\s*\{([\s\S]*?)\};", text)
        song_sym = m_song.group(1) if m_song else f.stem
        song_name = song_sym.replace("trackerSong_", "", 1)
        body_items = [x.strip() for x in re.sub(r"//[^\n]*", "", m_song.group(2)).split(",") if x.strip()] if m_song else []
        def_pat_len = int(body_items[4]) if len(body_items) > 4 and body_items[4].isdigit() else 16
        def_tps = int(body_items[5]) if len(body_items) > 5 and body_items[5].isdigit() else 16
        def_tps8 = int(body_items[6]) if len(body_items) > 6 and body_items[6].isdigit() else 0
        def_ch = int(body_items[7]) if len(body_items) > 7 and body_items[7].isdigit() else 1

        # Count used sample enums in pattern arrays
        used_enums = set()
        for m_ev in re.finditer(r"\{\s*([123])\s*,\s*([A-Za-z_][A-Za-z0-9_]*)\s*,", text):
            used_enums.add(m_ev.group(2))

        # Parse allPatterns count & orderList length
        pat_count = len(re.findall(r"static\s+const\s+TrackerEvent\s+pat\d+_events\s*\[", text))
        if def_ch == 1 and pat_count > 0:
            km = len(re.findall(r"//\s*КАНАЛ\s+\d+", text.split("pat1_events")[0]))
            if km >= 1:
                def_ch = min(8, km)
        m_ord = re.search(r"orderList\s*\[\s*\]\s*=\s*\{([^}]*)\}", text)
        order = [int(x.strip()) for x in m_ord.group(1).split(",") if x.strip().isdigit()] if m_ord else []

        tracks.append({
            "name": song_name,
            "symbol": song_sym,
            "enumId": registered.get(song_sym, ""),
            "active": song_sym in registered,
            "file": f.name,
            "patternCount": pat_count,
            "orderLength": len(order),
            "defaultPatternLength": def_pat_len,
            "ticksPerStep": def_tps,
            "ticksPerStep8": def_tps8,
            "channelCount": def_ch,
            "usedSamples": sorted(used_enums),
        })
    return tracks


def scan_project(project_dir: Path) -> dict:
    meta = load_meta(project_dir)
    samples = parse_res_tracker_sounds(project_dir)
    tracks = parse_tracks(project_dir)

    sample_users = {}
    for tr in tracks:
        for s_enum in tr["usedSamples"]:
            sample_users.setdefault(s_enum, []).append(tr["name"])

    for tr in tracks:
        tmeta = meta["tracks"].get(tr["name"], {})
        dpath = str(tmeta.get("dawnPath") or "").strip()
        tr["dawnPath"] = dpath
        tr["dawnExists"] = bool(dpath and Path(dpath).is_file())

    for s in samples:
        s["usedInTracks"] = sample_users.get(s["enumName"], [])
        s["meta"] = meta["samples"].get(s["enumName"], None)

    return {
        "projectDir": str(project_dir),
        "valid": (project_dir / "src/audio/res_tracker_sounds.h").exists() and (project_dir / "src/music/music_data.h").exists(),
        "sf2Path": meta.get("sf2Path", ""),
        "sf2Paths": meta.get("sf2Paths", []),
        "samples": samples,
        "customSamples": list_custom_samples(),
        "tracks": tracks,
        "instruments": meta.get("instruments", {}),
        "meta": meta,
    }


def rebuild_tracker_inc(project_dir: Path, entries: list[dict] | None = None):
    """
    Rebuild out/tracker_snd_bank.inc cleanly from all entries in res_tracker_sounds.cpp.
    Uses CFA_Engine/tools/wav2incl if available, otherwise exact Python u32 s8 packer.
    """
    if entries is None:
        entries = parse_res_tracker_sounds(project_dir)

    inc_path = project_dir / "out/tracker_snd_bank.inc"
    inc_path.parent.mkdir(parents=True, exist_ok=True)
    wav2incl = find_wav2incl(project_dir)

    chunks = []
    if inc_path.exists():
        inc_path.unlink()

    for idx, ent in enumerate(entries):
        cname = ent["cName"]
        wpath = Path(ent["wavPath"]) if ent.get("wavPath") else None
        if not wpath or not wpath.exists():
            # Fallback empty 4-byte placeholder so C++ compiles cleanly
            chunks.append(f"const int {cname}_size = 4;\nconst unsigned int {cname}[] = {{\n0x0}};\n\n")
            continue

        if wav2incl is not None:
            out_arg = f"+{inc_path}" if idx > 0 or chunks else str(inc_path)
            if chunks:
                inc_path.write_text("".join(chunks), encoding="utf-8")
                chunks.clear()
                out_arg = f"+{inc_path}"
            subprocess.run([str(wav2incl), str(wpath), out_arg, cname], capture_output=True, text=True, check=True)
        else:
            with wave.open(str(wpath), "rb") as w:
                frames = w.readframes(w.getnframes())
            pcm = np.frombuffer(frames, dtype=np.int16)
            if len(pcm) == 0:
                pcm = np.zeros(4, dtype=np.int16)
            lines = [f"const int {cname}_size = {len(pcm)};\nconst unsigned int {cname}[] = {{"]
            vals = []
            for i in range(0, len(pcm), 4):
                word = 0
                for j in range(4):
                    xr = int(pcm[i + j]) if i + j < len(pcm) else int(pcm[-1])
                    xb = (xr // 256) & 0xFF
                    word |= (xb << (j * 8))
                vals.append(f"0x{word:x}")
            for k in range(0, len(vals), 8):
                lines.append(",".join(vals[k:k + 8]) + ("," if k + 8 < len(vals) else ""))
            lines.append("};\n\n")
            chunks.append("\n".join(lines))

    if chunks:
        mode = "a" if inc_path.exists() else "w"
        with open(inc_path, mode, encoding="utf-8", newline="\n") as fh:
            fh.write("".join(chunks))


def write_res_tracker_files(project_dir: Path, entries: list[dict]):
    h_path = project_dir / "src/audio/res_tracker_sounds.h"
    cpp_path = project_dir / "src/audio/res_tracker_sounds.cpp"
    backup_file(project_dir, h_path)
    backup_file(project_dir, cpp_path)

    h_lines = [
        "// res_tracker_sounds.h",
        "#ifndef RES_TRACKER_SOUNDS_H",
        "#define RES_TRACKER_SOUNDS_H",
        "",
        "// Индексы семплов для трекерной музыки",
        "// ПОРЯДОК СТРОГО СОВПАДАЕТ с trackerSampleLib[] в res_tracker_sounds.cpp",
        "enum TrackerSampleEntries",
        "{",
    ]
    for i, e in enumerate(entries):
        eq = " = 0" if i == 0 else ""
        h_lines.append(f"    {e['enumName']}{eq},{' ' * max(1, 28 - len(e['enumName']) - len(eq))}// {e['cName']}")
    h_lines += [
        "",
        "    TRK_SND_COUNT",
        "};",
        "",
        "#endif",
        "",
    ]
    write_text_lf(h_path, "\n".join(h_lines))

    cpp_lines = [
        "// res_tracker_sounds.cpp",
        '#include "utils.h"',
        '#include "sound_common.h"',
        '#include "res_tracker_sounds.h"',
        '#include "tracker_snd_bank.inc"',
        "",
        "#define TRK_LIB_ENTRY(name) { name, (int)sizeof(name), 0, 0 }",
        "#define TRK_PAD_ENTRY(name, loopStartBytes, loopEndBytes) { name, (int)sizeof(name), (loopStartBytes), (loopEndBytes) }",
        "",
        "extern const TrackerSampleEntry trackerSampleLib[TRK_SND_COUNT] = {",
    ]
    for i, e in enumerate(entries):
        if e.get("isPad") and int(e.get("loopEnd", 0)) > int(e.get("loopStart", 0)):
            ls = (int(e["loopStart"]) // 4) * 4
            le = (int(e["loopEnd"]) // 4) * 4
            macro = f"TRK_PAD_ENTRY({e['cName']}, {ls}, {le}),"
        else:
            macro = f"TRK_LIB_ENTRY({e['cName']}),"
        cpp_lines.append(f"    {macro:<44} // {i:<3} = {e['enumName']}")
    cpp_lines += ["};", ""]
    write_text_lf(cpp_path, "\n".join(cpp_lines))


def link_sample(project_dir: Path, payload: dict) -> dict:
    enum_name = payload["enumName"]
    meta = load_meta(project_dir)
    if payload.get("sf2Path"):
        meta["sf2Paths"] = _normalize_sf2_paths(payload["sf2Path"], meta.get("sf2Paths"))
        meta["sf2Path"] = meta["sf2Paths"][0] if meta["sf2Paths"] else payload["sf2Path"]

    entries = parse_res_tracker_sounds(project_dir)
    target = next((e for e in entries if e["enumName"] == enum_name), None)
    if not target:
        raise KeyError(f"Sample {enum_name} not found in res_tracker_sounds")

    if "isPad" in payload:
        target["isPad"] = bool(payload["isPad"])
    if "loopStart" in payload:
        target["loopStart"] = (max(0, int(payload["loopStart"])) // 4) * 4
    if "loopEnd" in payload:
        target["loopEnd"] = (max(0, int(payload["loopEnd"])) // 4) * 4
    trim_s = (max(0, int(payload.get("trimStart", 0) or 0)) // 4) * 4
    if "isPad" in payload or "loopStart" in payload or "loopEnd" in payload or trim_s > 0:
        if target.get("isPad") and target.get("loopEnd", 0) > target.get("loopStart", 0) and target.get("wavPath"):
            wp = Path(target["wavPath"])
            if wp.is_file():
                wb_t, ls_t, le_t = trim_wav_to_loop(wp.read_bytes(), target["loopStart"], target["loopEnd"], crossfade=True, trim_start=trim_s)
                wp.write_bytes(wb_t)
                target["loopStart"] = ls_t
                target["loopEnd"] = le_t
                rebuild_tracker_inc(project_dir, entries)
        write_res_tracker_files(project_dir, entries)

    cur = meta["samples"].get(enum_name, {})
    cur.update({k: v for k, v in payload.items() if k in ("kind", "sf2", "bank", "preset", "presetName", "note", "sampleId", "sampleName", "loopStart", "loopEnd", "checksum", "isPad")})
    if target.get("isPad") and target.get("loopEnd", 0) > target.get("loopStart", 0):
        base_ps = (max(0, int(cur.get("basePadStart", 0) or 0)) + trim_s) if trim_s > 0 else int(cur.get("basePadStart", 0) or 0)
        cur["loopStart"] = target["loopStart"]
        cur["loopEnd"] = target["loopEnd"]
        if base_ps > 0:
            cur["basePadStart"] = base_ps
        cur["baseLoopStart"] = base_ps + target["loopStart"]
        cur["baseLoopEnd"] = base_ps + target["loopEnd"]
    meta["samples"][enum_name] = cur
    save_meta(project_dir, meta)
    return scan_project(project_dir)


def save_instrument_profile(project_dir: Path, sf2_path: str, payload: dict) -> dict:
    meta = load_meta(project_dir)
    use_sf2 = str(payload.get("sf2Path") or sf2_path or "").strip()
    if use_sf2:
        meta["sf2Paths"] = _normalize_sf2_paths(use_sf2, meta.get("sf2Paths"))
        if not meta.get("sf2Path"):
            meta["sf2Path"] = use_sf2
    inst_name = str(payload.get("instName") or payload.get("presetName") or "").strip()[:40]
    if not inst_name:
        raise ValueError("Missing instName")
    custom_smp = str(payload.get("customSample") or "").strip()
    meta.setdefault("instruments", {})[inst_name] = {
        "instName": inst_name,
        "bank": int(payload.get("bank", 0)),
        "preset": int(payload.get("preset", 0)),
        "presetName": str(payload.get("presetName") or ""),
        "noteSteps": round(max(0.5, min(64.0, float(payload.get("noteSteps", 4) or 4))), 2),
        "fadeOut": bool(payload.get("fadeOut", False)),
        "fadeOutSteps": round(max(0.25, min(64.0, float(payload.get("fadeOutSteps", 1.0) or 1.0))), 2),
        "sf2": Path(use_sf2).name if (use_sf2 and not custom_smp) else "",
        "sf2Path": use_sf2 if not custom_smp else "",
        **({"customSample": custom_smp, "customRoot": int(payload.get("customRoot", 60))} if custom_smp else {}),
    }
    save_meta(project_dir, meta)
    return scan_project(project_dir)


def purge_unused_samples(project_dir: Path) -> dict:
    meta = load_meta(project_dir)
    entries = parse_res_tracker_sounds(project_dir)
    still_used = set(BASE_PROTECTED_ENUMS)
    search_dirs = [
        (project_dir / "src/music", {"music_data.cpp"}),
        (project_dir / "src/audio", {"res_tracker_sounds.cpp", "tracker_music.cpp"}),
    ]
    for sdir, skip in search_dirs:
        if not sdir.exists():
            continue
        for mf in sdir.glob("*.cpp"):
            if mf.name in skip:
                continue
            txt = read_text(mf)
            for en in entries:
                if re.search(rf"\b{re.escape(en['enumName'])}\b", txt):
                    still_used.add(en["enumName"])

    removed_samples = []
    kept = []
    for e in entries:
        if e["enumName"] in still_used or e["protected"]:
            kept.append(e)
        else:
            removed_samples.append(e["enumName"])
            meta["samples"].pop(e["enumName"], None)
            wav_f = project_dir / "sounds/for-music" / f"{e['cName']}.wav"
            wav_f.unlink(missing_ok=True)
    if removed_samples:
        write_res_tracker_files(project_dir, kept)
        rebuild_tracker_inc(project_dir, kept)
    save_meta(project_dir, meta)
    return {"status": scan_project(project_dir), "removedSamples": removed_samples}


def prepare_wav_pad(payload: dict) -> dict:
    raw_b = base64.b64decode(str(payload.get("wavBase64") or ""))
    if not raw_b:
        raise ValueError("Пустой WAV буфер")
    root_note = int(payload.get("origPitch") or payload.get("root") or 60)
    name = str(payload.get("name") or "Synth Pad")
    t_ls = payload.get("targetLs")
    t_le = payload.get("targetLe")
    wb, info = extract_wav_pad(raw_b, target_sr=SAMPLE_RATE, midi_note=root_note, name=name, target_ls=t_ls, target_le=t_le)
    return {"wavBase64": base64.b64encode(wb).decode("ascii"), "info": info}


def render_chord_pad(sf2_path: str, payload: dict) -> dict:
    notes = list(payload.get("notes") or [])
    if not notes:
        raise ValueError("Нет нот для рендера корда")
    bpm = max(20.0, float(payload.get("bpm") or 120.0))
    root_note = int(payload.get("origPitch") or payload.get("root") or min(int(n["midiNote"]) for n in notes))
    name = str(payload.get("name") or "Chord Pad")
    sec_per_beat = 60.0 / bpm
    max_end_b = max(float(n.get("startBeat", 0.0)) + float(n.get("durBeats", 1.0)) for n in notes)
    dur_beats = max(max_end_b, 2.8 / sec_per_beat)
    held_notes = [{**n, "durBeats": max(float(n.get("durBeats", 1.0)), dur_beats - float(n.get("startBeat", 0.0)))} for n in notes]
    avail_sf2s = _normalize_sf2_paths(sf2_path, payload.get("sf2Paths"))
    with tempfile.TemporaryDirectory() as td:
        tmp_wav = Path(td) / "chord_raw.wav"
        _render_slice_wav(sf2_path, held_notes, bpm, 0.0, dur_beats, tmp_wav, available_sf2s=avail_sf2s)
        wb, info = extract_wav_pad(tmp_wav.read_bytes(), target_sr=SAMPLE_RATE, midi_note=root_note, name=name)
    return {"wavBase64": base64.b64encode(wb).decode("ascii"), "info": info}


def save_pad_from_sf2(project_dir: Path, sf2_path: str, payload: dict) -> dict:
    raw_sid = payload.get("sampleId")
    wav_b64 = payload.get("wavBase64")
    is_wav = payload.get("source") == "wav_base64" or bool(wav_b64)
    custom_name = str(payload.get("customSample") or (raw_sid[7:] if isinstance(raw_sid, str) and raw_sid.startswith("custom:") else "") or "").strip()
    is_custom = not is_wav and (payload.get("source") == "custom" or bool(custom_name))
    is_preset = not is_wav and not is_custom and (payload.get("source") == "preset" or raw_sid in (None, "", "preset"))
    bank = int(payload.get("bank") or 0)
    preset = int(payload.get("preset") or 0)
    default_cname = "pad_synth" if is_wav else (f"pad_{Path(custom_name).stem}" if is_custom else (f"pad_{bank}_{preset}" if is_preset else f"pad_s{raw_sid}"))
    c_name = sanitize_ident(payload.get("cName") or default_cname)
    enum_name = sanitize_enum(payload.get("enumName") or c_name)
    if is_wav:
        root_note = int(payload.get("root") or 60)
        raw_bytes = base64.b64decode(str(wav_b64 or ""))
        if not raw_bytes:
            raise ValueError("Пустой WAV буфер для педа")
        if payload.get("already16k"):
            with wave.open(io.BytesIO(raw_bytes), "rb") as w:
                n_smp = (w.getnframes() // 4) * 4
                sr_w = w.getframerate() or SAMPLE_RATE
            wav_bytes = raw_bytes
            info = {
                "index": "wav",
                "name": str(payload.get("presetName") or c_name),
                "sampleRate": sr_w,
                "origPitch": root_note,
                "lengthSamples": max(4, n_smp),
                "loopStart": 0,
                "loopEnd": max(4, n_smp),
            }
        else:
            wav_bytes, info = extract_wav_pad(raw_bytes, target_sr=SAMPLE_RATE, midi_note=root_note, name=str(payload.get("presetName") or c_name))
        RAW_PADS_DIR.mkdir(parents=True, exist_ok=True)
        (RAW_PADS_DIR / f"{enum_name}.wav").write_bytes(wav_bytes)
        sample_id = str(payload.get("sampleId") or payload.get("padSampleId") or "synth")
    elif is_custom:
        root_note = int(payload.get("root") or 60)
        cpath = resolve_custom_sample_path(custom_name)
        wav_bytes, info = extract_custom_sample_wav(cpath, target_sr=SAMPLE_RATE, root_note=root_note)
        sample_id = f"custom:{cpath.name}"
    elif is_preset:
        root_note = int(payload.get("root") or 60)
        wav_bytes, info = extract_sf2_preset_pad(sf2_path, bank, preset, midi_note=root_note, target_sr=SAMPLE_RATE)
        sample_id = "preset"
    else:
        sample_id = int(raw_sid)
        wav_bytes, info = extract_sf2_sample(sf2_path, sample_id, target_sr=SAMPLE_RATE)

    ps = payload.get("padStart")
    ps = (max(0, min(int(ps or 0), max(0, info["lengthSamples"] - 4))) // 4) * 4
    ls = payload.get("loopStart")
    le = payload.get("loopEnd")
    ls = int(ls) if ls is not None else int(info["loopStart"])
    le = int(le) if le is not None else int(info["loopEnd"])
    ls = (max(ps, min(ls, max(ps, info["lengthSamples"] - 4))) // 4) * 4
    le = (max(ls + 4, min(le, info["lengthSamples"])) // 4) * 4
    if le <= ls:
        ps = 0
        ls = 0
        le = (info["lengthSamples"] // 4) * 4

    # Trim WAV to [ps .. le) so GBA ROM stores neither cut intro nor unused tail after loopEnd
    wav_bytes, ls_out, le_out = trim_wav_to_loop(wav_bytes, ls, le, crossfade=True, trim_start=ps)
    out_wav = project_dir / "sounds/for-music" / f"{c_name}.wav"
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    out_wav.write_bytes(wav_bytes)

    entries = parse_res_tracker_sounds(project_dir)
    existing = next((e for e in entries if e["enumName"] == enum_name), None)
    if existing:
        existing.update({"cName": c_name, "isPad": True, "loopStart": ls_out, "loopEnd": le_out, "wavPath": str(out_wav), "wavExists": True})
    else:
        entries.append({
            "index": len(entries),
            "enumName": enum_name,
            "cName": c_name,
            "isPad": True,
            "loopStart": ls_out,
            "loopEnd": le_out,
            "wavPath": str(out_wav),
            "wavExists": True,
        })

    write_res_tracker_files(project_dir, entries)
    rebuild_tracker_inc(project_dir, entries)

    meta = load_meta(project_dir)
    if not is_custom and not is_wav and sf2_path:
        meta["sf2Paths"] = _normalize_sf2_paths(sf2_path, meta.get("sf2Paths"))
        if not meta.get("sf2Path"):
            meta["sf2Path"] = sf2_path
    meta["samples"][enum_name] = {
        "cName": c_name,
        "kind": "pad",
        "isPad": True,
        "sf2": "" if (is_custom or is_wav) else Path(sf2_path).name,
        "sf2Path": "" if (is_custom or is_wav) else sf2_path,
        **({"customSample": cpath.name} if is_custom else {}),
        **({"padSource": str(payload.get("padSource") or "wav")} if (is_wav or payload.get("padSource")) else {}),
        **({"osc3Hash": str(payload["osc3Hash"])} if payload.get("osc3Hash") else {}),
        **({"osc3Desc": str(payload["osc3Desc"])} if payload.get("osc3Desc") else {}),
        **({"chordNotes": str(payload["chordNotes"])} if payload.get("chordNotes") else {}),
        "bank": int(payload.get("bank", 0)),
        "preset": int(payload.get("preset", 0)),
        "presetName": payload.get("presetName", ""),
        "sampleId": sample_id,
        "sampleName": info["name"],
        "note": int(payload.get("root", info["origPitch"])),
        "loopStart": ls_out,
        "loopEnd": le_out,
        "padStart": ps,
        "basePadStart": ps,
        "baseLoopStart": ls,
        "baseLoopEnd": le,
    }
    save_meta(project_dir, meta)
    return {"status": scan_project(project_dir), "enumName": enum_name, "cName": c_name, "info": {**info, "loopStart": ls_out, "loopEnd": le_out, "padStart": ps, "basePadStart": ps, "baseLoopStart": ls, "baseLoopEnd": le}}


def _render_slice_group_midi(sf2_path: str, bank_notes: list[dict], bpm: float, start_beat: float, dur_beats: float, out_wav: Path):
    ppq = 480
    evs = []
    # Assign MIDI channels 0..8, 10..15 for melodic, 9 for bank>=128
    ch_map = {}
    next_ch = 0

    for bn in bank_notes:
        bank = int(bn.get("bank", 0))
        preset = int(bn.get("preset", 0))
        key = (bank, preset)
        if key not in ch_map:
            if bank >= 128:
                ch = 9
            else:
                ch = next_ch if next_ch != 9 else 10
                next_ch = ch + 1
                if ch > 15:
                    ch = 0
            ch_map[key] = ch
            evs += _midi_program_evs(ch, bank, preset, 0)
            evs += _midi_rpn_pitch_range(ch, 24, 0)

        ch = ch_map[key]
        t0_b = max(0.0, float(bn["startBeat"]))
        d_b = max(0.05, float(bn["durBeats"]))
        tk0 = int(round(t0_b * ppq))
        tk1 = max(tk0 + 20, int(round((t0_b + d_b) * ppq)))
        vel = max(1, min(127, int(round(float(bn.get("vel", 0.85)) * 127))))
        note_m = max(0, min(127, int(bn["midiNote"])))
        evs.append({"tick": tk0, "raw": bytes([0x90 | ch, note_m, vel])})
        evs.append({"tick": tk1, "raw": bytes([0x80 | ch, note_m, 0])})

        if bn.get("bendSegs"):
            bd = 60.0 / max(20.0, float(bpm))
            t_b = 0.0
            while t_b <= d_b + 1e-6:
                t_sec = t_b * bd
                semi = 0.0
                for seg in bn["bendSegs"]:
                    if t_sec >= seg["t1"]:
                        semi = seg["toSemi"]
                    elif t_sec >= seg["t0"]:
                        frac = (t_sec - seg["t0"]) / max(0.001, seg["t1"] - seg["t0"])
                        semi = seg["fromSemi"] + (seg["toSemi"] - seg["fromSemi"]) * frac
                        break
                pb = max(0, min(16383, int(round(8192 + (semi / 24.0) * 8191))))
                tk_p = int(round((t0_b + t_b) * ppq))
                evs.append({"tick": tk_p, "raw": bytes([0xE0 | ch, pb & 0x7F, (pb >> 7) & 0x7F])})
                t_b += 0.05

    midi_bytes = build_midi_bytes(bpm, evs, ppq=ppq)
    sec_per_beat = 60.0 / max(20.0, float(bpm))
    s_sec = start_beat * sec_per_beat
    d_sec = max(0.02, dur_beats * sec_per_beat)
    render_midi_to_wav(sf2_path, midi_bytes, out_wav, sample_rate=SAMPLE_RATE, trim_silence=False, slice_start_sec=s_sec, slice_dur_sec=d_sec)


def _render_slice_wav(sf2_path: str, bank_notes: list[dict], bpm: float, start_beat: float, dur_beats: float, out_wav: Path, available_sf2s: list[str] | None = None):
    """
    Render one merged multi-instrument/multi-track/multi-SF2/custom slice over [start_beat, start_beat + dur_beats).
    bank_notes: [{ sf2Path?, customSample?, customRoot?, bank, preset, midiNote, vel(0..1), startBeat, durBeats, bendSegs? }]
    """
    avail = available_sf2s or ([sf2_path] if sf2_path else [])
    sf2_notes = [bn for bn in bank_notes if not bn.get("customSample")]
    custom_notes = [bn for bn in bank_notes if bn.get("customSample")]
    by_sf2 = {}
    for bn in sf2_notes:
        p = _resolve_sf2_path(bn.get("sf2Path") or sf2_path, avail, sf2_path)
        by_sf2.setdefault(p, []).append(bn)
    if not custom_notes and len(by_sf2) <= 1:
        only_sf2 = next(iter(by_sf2.keys()), sf2_path)
        _render_slice_group_midi(only_sf2, sf2_notes, bpm, start_beat, dur_beats, out_wav)
        return

    parts = []
    temps = []
    cache_dir = Path(__file__).resolve().parent / "_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    sec_per_beat = 60.0 / max(20.0, float(bpm))
    total_frames = max(16, int(round(max(0.02, float(dur_beats) * sec_per_beat) * SAMPLE_RATE)))
    try:
        for idx, (sf2_grp, grp_notes) in enumerate(by_sf2.items()):
            tmp = out_wav.with_name(f"{out_wav.stem}__mix{idx}.wav")
            temps.append(tmp)
            _render_slice_group_midi(sf2_grp, grp_notes, bpm, start_beat, dur_beats, tmp)
            with wave.open(str(tmp), "rb") as w:
                pcm = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32)
                parts.append(pcm)
        if custom_notes:
            cmix = np.zeros(total_frames, dtype=np.float32)
            for cn in custom_notes:
                cpath = resolve_custom_sample_path(cn["customSample"])
                d_sec = max(0.04, float(cn["durBeats"]) * sec_per_beat)
                vel = max(1, min(127, int(round(float(cn.get("vel", 0.85)) * 127))))
                cw = render_custom_sample_note(
                    cpath, int(cn.get("customRoot", 60)), int(cn["midiNote"]),
                    cache_dir, duration_sec=d_sec, velocity=vel, sample_rate=SAMPLE_RATE,
                    trim_silence=False, bend_segs=cn.get("bendSegs"),
                )
                with wave.open(str(cw), "rb") as w:
                    cpcm = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32)
                off_s = max(0, int(round((float(cn["startBeat"]) - float(start_beat)) * sec_per_beat * SAMPLE_RATE)))
                take = min(len(cpcm), max(0, total_frames - off_s))
                if take > 0:
                    cmix[off_s:off_s + take] += cpcm[:take]
            parts.append(cmix)
        max_len = max((len(p) for p in parts), default=total_frames)
        mixed = np.zeros(max_len, dtype=np.float32)
        for p in parts:
            mixed[:len(p)] += p
        mixed = np.clip(mixed, -32768.0, 32767.0).astype(np.int16)
        with wave.open(str(out_wav), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(SAMPLE_RATE)
            w.writeframes(mixed.tobytes())
    finally:
        for tmp in temps:
            if tmp.exists():
                tmp.unlink()


def _scale_pad_start(base_ps: int, rate: float, length_samples: int) -> int:
    """Scale trim-start point by pitch-shift rate and align to 4 samples."""
    n_aln = (max(4, int(length_samples)) // 4) * 4
    if base_ps <= 0 or rate <= 0:
        return 0
    return (max(0, min(n_aln - 4, int(round(base_ps / rate)))) // 4) * 4


def _scale_pad_loop(base_ls: int, base_le: int, rate: float, length_samples: int, fallback_ls: int = 0, fallback_le: int = 0) -> tuple[int, int]:
    """Scale loop points [base_ls, base_le) by pitch-shift rate and align to 4 samples."""
    n_aln = (max(4, int(length_samples)) // 4) * 4
    if base_le > base_ls and rate > 0:
        ls = (max(0, min(n_aln - 4, int(round(base_ls / rate)))) // 4) * 4
        le = (max(ls + 4, min(n_aln, int(round(base_le / rate)))) // 4) * 4
        if le > ls:
            return ls, le
    if fallback_le > fallback_ls:
        ls = (max(0, min(n_aln - 4, int(fallback_ls))) // 4) * 4
        le = (max(ls + 4, min(n_aln, int(fallback_le))) // 4) * 4
        if le > ls:
            return ls, le
    return 0, n_aln


def export_track(project_dir: Path, sf2_path: str, payload: dict) -> dict:
    """
    Export track C++ files, render missing WAV samples, update res_tracker_sounds & music_data & tracker_meta.
    """
    song_slug = sanitize_ident(payload["songName"]).lower()
    song_ident = sanitize_ident(payload["songName"])
    track_enum = f"MUSIC_TRACK_{song_ident.upper()}"
    sf2_to_use = payload.get("sf2Path") or sf2_path

    entries = parse_res_tracker_sounds(project_dir)
    by_enum = {e["enumName"]: e for e in entries}
    meta = load_meta(project_dir)
    avail_sf2s = _normalize_sf2_paths(sf2_to_use, payload.get("sf2Paths") or meta.get("sf2Paths"))
    if avail_sf2s:
        meta["sf2Paths"] = avail_sf2s
        meta["sf2Path"] = avail_sf2s[0]

    sounds_dir = project_dir / "sounds/for-music"
    sounds_dir.mkdir(parents=True, exist_ok=True)
    cache_dir = Path(__file__).resolve().parent / "_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)

    required_enums = set()

    # Ensure every required sample exists as 16384 Hz mono WAV & is registered
    for req in payload.get("requiredSamples", []):
        en = sanitize_enum(req["enumName"])
        required_enums.add(en)
        cn = sanitize_ident(req["cName"]).lower()
        kind = req.get("kind", "note")
        wav_path = sounds_dir / f"{cn}.wav"
        is_pad = kind == "pad" or bool(req.get("isPad"))
        ls = (int(req.get("loopStart", 0)) // 4) * 4
        le = (int(req.get("loopEnd", 0)) // 4) * 4
        midi_note = int(req.get("midiNote", 60))
        base_pitch = int(req.get("baseOrigPitch", midi_note))
        pad_rate = 2.0 ** ((midi_note - base_pitch) / 12.0)
        base_ps = max(0, int(req.get("basePadStart") or req.get("padStart") or 0))
        base_ls = int(req.get("baseLoopStart") or ls or 0)
        base_le = int(req.get("baseLoopEnd") or le or 0)
        req_custom = str(req.get("customSample") or "").strip()
        req_sf2 = "" if req_custom else _resolve_sf2_path(req.get("sf2Path"), avail_sf2s, sf2_to_use)
        base_pad_enum = sanitize_enum(req["basePadEnum"]) if req.get("basePadEnum") else ""

        existing = by_enum.get(en)
        need_render = (not wav_path.exists()) or bool(req.get("forceRender"))
        custom_hash = ""
        if req_custom:
            try:
                cpath_hash = resolve_custom_sample_path(req_custom)
                if cpath_hash.is_file():
                    custom_hash = hashlib.sha1(cpath_hash.read_bytes()).hexdigest()[:12]
            except Exception:
                custom_hash = ""
        if need_render and (not existing or not existing.get("wavExists") or req.get("forceRender")):
            if kind == "chord":
                hard_dur = float(req.get("durSec")) if req.get("durSec") is not None else None
                fo_from = float(req.get("fadeOutFromSec")) if req.get("fadeOutFromSec") is not None else None
                if req.get("wavBase64"):
                    raw_b = base64.b64decode(str(req.get("wavBase64") or ""))
                    if not raw_b:
                        raise RuntimeError(f"Пустой WAV буфер для корда {en}")
                    if not Path(FFMPEG_BIN).exists():
                        raise RuntimeError(f"ffmpeg not found at {FFMPEG_BIN}")
                    with tempfile.TemporaryDirectory() as td:
                        in_f = Path(td) / "chord_in.wav"
                        conv_f = Path(td) / "chord_16k.wav"
                        in_f.write_bytes(raw_b)
                        subprocess.run(
                            [FFMPEG_BIN, "-y", "-i", str(in_f), "-ac", "1", "-ar", str(SAMPLE_RATE), "-sample_fmt", "s16", str(conv_f)],
                            capture_output=True, text=True, check=True,
                        )
                        with wave.open(str(conv_f), "rb") as w:
                            arr = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).copy()
                else:
                    if not any(bn.get("customSample") for bn in req.get("sliceNotes", [])) and (not req_sf2 or not Path(req_sf2).exists()):
                        raise RuntimeError(f"Нужен SoundFont (.sf2) для рендера корда {en}")
                    _render_slice_wav(
                        req_sf2,
                        req.get("sliceNotes", []),
                        float(payload.get("bpm", 120)),
                        float(req.get("sliceStartBeat", 0.0)),
                        float(req.get("sliceDurBeats", 0.5)),
                        wav_path,
                        available_sf2s=avail_sf2s,
                    )
                    with wave.open(str(wav_path), "rb") as w:
                        arr = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).copy()
                arr = _finalize_pcm16(
                    arr,
                    sample_rate=SAMPLE_RATE,
                    trim_silence=False,
                    hard_dur_sec=hard_dur,
                    fade_out_from_sec=fo_from,
                )
                with wave.open(str(wav_path), "wb") as w:
                    w.setnchannels(1)
                    w.setsampwidth(2)
                    w.setframerate(SAMPLE_RATE)
                    w.writeframes(arr.tobytes())
            elif kind == "slice":
                if not any(bn.get("customSample") for bn in req.get("sliceNotes", [])) and (not req_sf2 or not Path(req_sf2).exists()):
                    raise RuntimeError(f"Нужен SoundFont (.sf2) для рендера семпла {en}")
                _render_slice_wav(
                    req_sf2,
                    req.get("sliceNotes", []),
                    float(payload.get("bpm", 120)),
                    float(req.get("sliceStartBeat", 0.0)),
                    float(req.get("sliceDurBeats", 0.5)),
                    wav_path,
                    available_sf2s=avail_sf2s,
                )
            elif req_custom:
                cpath = resolve_custom_sample_path(req_custom)
                croot = int(req.get("customRoot", 60))
                if kind == "pad":
                    wb, info = extract_custom_sample_wav(cpath, target_sr=SAMPLE_RATE, root_note=croot, midi_note=midi_note)
                    c_rate = 2.0 ** ((midi_note - croot) / 12.0)
                    ps = _scale_pad_start(base_ps, c_rate, info["lengthSamples"])
                    if le <= ls:
                        ls, le = _scale_pad_loop(base_ls, base_le, c_rate, info["lengthSamples"], info["loopStart"], info["loopEnd"])
                    ps = min(ps, max(0, ls))
                    wb, ls, le = trim_wav_to_loop(wb, ls, le, crossfade=True, trim_start=ps)
                    wav_path.write_bytes(wb)
                else:
                    tmp_wav = render_custom_sample_note(
                        wav_path=cpath,
                        root_note=croot,
                        midi_note=midi_note,
                        cache_dir=cache_dir,
                        duration_sec=float(req.get("durSec", 1.2)),
                        velocity=int(req.get("velocity", 110)),
                        sample_rate=SAMPLE_RATE,
                        trim_silence=not is_pad,
                        bend_segs=req.get("bendSegs"),
                        fade_out_from_sec=req.get("fadeOutFromSec"),
                        fade_in_sec=req.get("fadeInSec"),
                    )
                    shutil.copy2(tmp_wav, wav_path)
            elif kind == "pad":
                sid = req.get("sampleId")
                is_sf2_sample_id = isinstance(sid, int) or (isinstance(sid, str) and sid.isdigit())
                is_synth_or_chord = (
                    sid == "synth"
                    or (isinstance(sid, str) and sid.startswith("chord:"))
                    or req.get("padSource") in ("osc3", "chord", "wav", "synth")
                )
                if is_sf2_sample_id:
                    if not req_sf2 or not Path(req_sf2).exists():
                        raise RuntimeError(f"Нужен SoundFont (.sf2) для рендера семпла {en}")
                    wb, info = extract_sf2_sample(
                        req_sf2,
                        int(sid),
                        target_sr=SAMPLE_RATE,
                        midi_note=midi_note,
                        orig_pitch=base_pitch if req.get("baseOrigPitch") is not None else None,
                    )
                    ps = _scale_pad_start(base_ps, pad_rate, info["lengthSamples"])
                    if le <= ls:
                        ls, le = _scale_pad_loop(base_ls, base_le, pad_rate, info["lengthSamples"], info["loopStart"], info["loopEnd"])
                    ps = min(ps, max(0, ls))
                    wb, ls, le = trim_wav_to_loop(wb, ls, le, crossfade=True, trim_start=ps)
                    wav_path.write_bytes(wb)
                elif not is_synth_or_chord and req_sf2 and Path(req_sf2).exists() and (sid == "preset" or req.get("preset") is not None):
                    wb, info = extract_sf2_preset_pad(
                        req_sf2,
                        int(req.get("bank", 0)),
                        int(req.get("preset", 0)),
                        midi_note=midi_note,
                        cache_dir=cache_dir,
                        target_sr=SAMPLE_RATE,
                        target_ls=base_ls if base_le > base_ls else None,
                        target_le=base_le if base_le > base_ls else None,
                    )
                    if le <= ls:
                        ls = (info["loopStart"] // 4) * 4
                        le = (info["loopEnd"] // 4) * 4
                    ps = (max(0, min(base_ps, ls)) // 4) * 4
                    wb, ls, le = trim_wav_to_loop(wb, ls, le, crossfade=True, trim_start=ps)
                    wav_path.write_bytes(wb)
                elif base_pad_enum and ((RAW_PADS_DIR / f"{base_pad_enum}.wav").is_file() or by_enum.get(base_pad_enum, {}).get("wavPath")):
                    raw_pad_f = RAW_PADS_DIR / f"{base_pad_enum}.wav"
                    if raw_pad_f.is_file():
                        wb, info = shift_wav_file_pcm16(raw_pad_f, target_sr=SAMPLE_RATE, root_note=base_pitch, midi_note=midi_note)
                        ps = _scale_pad_start(base_ps, pad_rate, info["lengthSamples"])
                        if le <= ls:
                            ls, le = _scale_pad_loop(base_ls, base_le, pad_rate, info["lengthSamples"], info["loopStart"], info["loopEnd"])
                        ps = min(ps, max(0, ls))
                        wb, ls, le = trim_wav_to_loop(wb, ls, le, crossfade=True, trim_start=ps)
                    else:
                        base_wav = Path(by_enum[base_pad_enum]["wavPath"])
                        wb, info = shift_wav_file_pcm16(base_wav, target_sr=SAMPLE_RATE, root_note=base_pitch, midi_note=midi_note)
                        adj_base_ls = max(0, base_ls - base_ps)
                        adj_base_le = max(adj_base_ls + 4, base_le - base_ps)
                        if le <= ls:
                            ls, le = _scale_pad_loop(adj_base_ls, adj_base_le, pad_rate, info["lengthSamples"], info["loopStart"], info["loopEnd"])
                        else:
                            ls = max(0, ls - base_ps)
                            le = max(ls + 4, le - base_ps)
                        wb, ls, le = trim_wav_to_loop(wb, ls, le, crossfade=True, trim_start=0)
                    wav_path.write_bytes(wb)
                else:
                    raise RuntimeError(f"Нужен SoundFont (.sf2) или исходный WAV для рендера педа {en}")
            else:
                if not req_sf2 or not Path(req_sf2).exists():
                    raise RuntimeError(f"Нужен SoundFont (.sf2) для рендера семпла {en}")
                tmp_wav = render_sf2_single_note(
                    sf2_path=req_sf2,
                    bank=int(req.get("bank", 0)),
                    preset=int(req.get("preset", 0)),
                    midi_note=midi_note,
                    cache_dir=cache_dir,
                    duration_sec=float(req.get("durSec", 1.2)),
                    velocity=int(req.get("velocity", 110)),
                    sample_rate=SAMPLE_RATE,
                    trim_silence=not is_pad,
                    bend_segs=req.get("bendSegs"),
                    fade_out_from_sec=req.get("fadeOutFromSec"),
                    fade_in_sec=req.get("fadeInSec"),
                )
                shutil.copy2(tmp_wav, wav_path)

        if existing:
            if is_pad and le > ls:
                existing["isPad"] = True
                existing["loopStart"] = ls
                existing["loopEnd"] = le
            existing["wavPath"] = str(wav_path) if wav_path.exists() else existing.get("wavPath")
            existing["wavExists"] = existing.get("wavPath") is not None
        else:
            item = {
                "index": len(entries),
                "enumName": en,
                "cName": cn,
                "isPad": is_pad and le > ls,
                "loopStart": ls,
                "loopEnd": le,
                "wavPath": str(wav_path),
                "wavExists": wav_path.exists(),
            }
            entries.append(item)
            by_enum[en] = item

        prev_s_meta = meta.get("samples", {}).get(en, {})
        base_s_meta = meta.get("samples", {}).get(base_pad_enum, {}) if base_pad_enum else {}
        pad_src = req.get("padSource") or prev_s_meta.get("padSource") or base_s_meta.get("padSource")
        osc3_hash = req.get("osc3Hash") or prev_s_meta.get("osc3Hash") or base_s_meta.get("osc3Hash")
        osc3_desc = req.get("osc3Desc") or prev_s_meta.get("osc3Desc") or base_s_meta.get("osc3Desc")
        chord_notes = req.get("chordNotes") or prev_s_meta.get("chordNotes") or base_s_meta.get("chordNotes")
        chord_spec = req.get("chordSpec") or prev_s_meta.get("chordSpec")
        meta["samples"][en] = {
            "cName": cn,
            "kind": kind,
            "isPad": is_pad and le > ls,
            "sf2": Path(req_sf2).name if req_sf2 else "",
            "sf2Path": req_sf2,
            **({"customSample": req_custom, "customRoot": int(req.get("customRoot", 60)), **({"customHash": custom_hash} if custom_hash else {})} if req_custom else {}),
            **({"basePadEnum": base_pad_enum} if base_pad_enum else {}),
            **({"padSource": pad_src} if pad_src else {}),
            **({"osc3Hash": osc3_hash} if osc3_hash else {}),
            **({"osc3Desc": osc3_desc} if osc3_desc else {}),
            **({"chordNotes": chord_notes} if chord_notes else {}),
            **({"chordSpec": chord_spec} if chord_spec else {}),
            "bank": int(req.get("bank", 0)),
            "preset": int(req.get("preset", 0)),
            "presetName": req.get("presetName", ""),
            "instName": req.get("instName", req.get("presetName", "")),
            "note": midi_note,
            "noteSteps": round(float(req["noteSteps"]), 2) if req.get("noteSteps") is not None else None,
            "durSec": round(float(req.get("durSec", 1.2)), 4) if req.get("durSec") is not None else None,
            "fadeOut": bool(req.get("fadeOut", False)),
            "fadeOutSteps": round(float(req["fadeOutSteps"]), 2) if req.get("fadeOutSteps") is not None else None,
            "fadeOutFromSec": round(float(req["fadeOutFromSec"]), 4) if req.get("fadeOutFromSec") is not None else None,
            "sampleId": req.get("sampleId"),
            "loopStart": ls,
            "loopEnd": le,
            **({"basePadStart": base_ps, "baseLoopStart": base_ls, "baseLoopEnd": base_le} if is_pad and (base_le > base_ls or base_ps > 0) else {}),
            "checksum": req.get("checksum", ""),
        }

    for inst in payload.get("instruments", []):
        iname = str(inst.get("instName") or "").strip()[:40]
        if iname:
            icust = str(inst.get("customSample") or "").strip()
            inst_sf2 = "" if icust else _resolve_sf2_path(inst.get("sf2Path"), avail_sf2s, sf2_to_use)
            meta.setdefault("instruments", {})[iname] = {
                "instName": iname,
                "bank": int(inst.get("bank", 0)),
                "preset": int(inst.get("preset", 0)),
                "presetName": str(inst.get("presetName") or ""),
                "noteSteps": round(max(0.5, min(64.0, float(inst.get("noteSteps", 4) or 4))), 2),
                "fadeOut": bool(inst.get("fadeOut", False)),
                "fadeOutSteps": round(max(0.25, min(64.0, float(inst.get("fadeOutSteps", 1.0) or 1.0))), 2),
                "sf2": Path(inst_sf2).name if inst_sf2 else "",
                "sf2Path": inst_sf2,
                **({"customSample": icust, "customRoot": int(inst.get("customRoot", 60))} if icust else {}),
            }

    # Generate track_<slug>.h and track_<slug>.cpp before rebuilding sample bank so stale baked samples can be pruned
    h_out = project_dir / f"src/music/track_{song_slug}.h"
    cpp_out = project_dir / f"src/music/track_{song_slug}.cpp"
    backup_file(project_dir, h_out)
    backup_file(project_dir, cpp_out)

    h_text = "\n".join([
        f"// track_{song_slug}.h",
        f"#ifndef TRACK_{song_ident.upper()}_H",
        f"#define TRACK_{song_ident.upper()}_H",
        "",
        '#include "tracker_music.h"',
        "",
        f"extern const TrackerSong trackerSong_{song_ident};",
        "",
        "#endif",
        "",
    ])
    write_text_lf(h_out, h_text)

    patterns = payload["patterns"]
    order_list = payload["orderList"]
    ch_count = max(1, min(8, int(payload.get("channelCount", 1))))
    def_tps = max(1, int(payload.get("ticksPerStep", 16)))
    def_tps8 = max(256, int(payload.get("ticksPerStep8", def_tps << 8)))
    pat_lengths = sorted(set(int(p["length"]) for p in patterns))

    cpp_lines = [
        f"// track_{song_slug}.cpp",
        f'#include "track_{song_slug}.h"',
        '#include "res_tracker_sounds.h"',
        "",
        "// ======== ДЛИНЫ ПАТТЕРНОВ ========",
    ]
    for pl in pat_lengths:
        cpp_lines.append(f"#define PATLEN_{pl} {pl}")
    cpp_lines.append("")

    for pi, pat in enumerate(patterns):
        plen = int(pat["length"])
        ptps = max(1, int(pat.get("ticksPerStep", def_tps)))
        ptps8 = max(256, int(pat.get("ticksPerStep8", def_tps8)))
        pch = max(1, min(8, int(pat.get("channelCount", ch_count))))
        cpp_lines.append(f"// ======== ПАТТЕРН {pi} ({plen} шагов, ch={pch}, tps={ptps}, tps8={ptps8}) ========")
        cpp_lines.append(f"static const TrackerEvent pat{pi}_events[] = {{")
        channels_ev = pat["channels"]
        for ci in range(pch):
            cpp_lines.append(f"    // КАНАЛ {ci}")
            ev_list = channels_ev[ci] if ci < len(channels_ev) else []
            row_buf = []
            for st in range(plen):
                ev = ev_list[st] if st < len(ev_list) and ev_list[st] else None
                if ev and int(ev.get("note", 0)) > 0:
                    note_t = int(ev["note"])
                    inst_s = sanitize_enum(ev["instrument"]) if ev.get("instrument") else "0"
                    vol_i = max(0, min(0x0100, int(ev.get("volume", 0x0100))))
                    ps_i = max(0, min(0xFFFF, int(ev.get("pitchStep", 0) or 0)))
                    if ps_i == 0x1000:
                        ps_i = 0
                    ps_s = f"0x{ps_i:04X}" if ps_i else "0"
                    row_buf.append(f"{{{note_t}, {inst_s}, 0x{vol_i:04X}, {ps_s}}}")
                else:
                    row_buf.append("{0, 0, 0x0000, 0}")
                if len(row_buf) == 4:
                    cpp_lines.append("    " + ", ".join(row_buf) + ",")
                    row_buf.clear()
            if row_buf:
                cpp_lines.append("    " + ", ".join(row_buf) + ",")
        cpp_lines.append("};")
        t_regs = [
            (
                max(0, min(plen, int(tr.get("startStep", 0)))),
                max(0, min(plen, int(tr.get("endStep", 0)))),
                max(256, int(tr.get("ticksPerStep8", ptps8))),
            )
            for tr in (pat.get("tempoRegions") or [])
            if int(tr.get("endStep", 0)) > int(tr.get("startStep", 0))
        ]
        if t_regs:
            cpp_lines.append(f"static const TrackerTempoRegion pat{pi}_tempoRegions[] = {{")
            for ss, es, tt8 in t_regs:
                cpp_lines.append(f"    {{ {ss}, {es}, {tt8} }},")
            cpp_lines.append("};")
        cpp_lines.append("")

    cpp_lines.append("// ======== МАССИВ ВСЕХ ПАТТЕРНОВ ========")
    cpp_lines.append("static const TrackerPattern allPatterns[] = {")
    for pi, pat in enumerate(patterns):
        plen = int(pat["length"])
        ptps = max(1, int(pat.get("ticksPerStep", def_tps)))
        ptps8 = max(256, int(pat.get("ticksPerStep8", def_tps8)))
        pch = max(1, min(8, int(pat.get("channelCount", ch_count))))
        tsig = int(pat.get("timeSignature", 4))
        t_regs = [tr for tr in (pat.get("tempoRegions") or []) if int(tr.get("endStep", 0)) > int(tr.get("startStep", 0))]
        if t_regs:
            cpp_lines.append(f"    {{ pat{pi}_events, PATLEN_{plen}, {ptps}, {tsig}, {ptps8}, {pch}, pat{pi}_tempoRegions, {len(t_regs)} }},")
        else:
            cpp_lines.append(f"    {{ pat{pi}_events, PATLEN_{plen}, {ptps}, {tsig}, {ptps8}, {pch} }},")
    cpp_lines += ["};", "", "// ======== ORDER LIST ========", "static const u8 orderList[] = {"]
    cpp_lines.append("    " + ", ".join(str(int(x)) for x in order_list))
    cpp_lines += [
        "};",
        "",
        f"const TrackerSong trackerSong_{song_ident} = {{",
        "    allPatterns,",
        "    sizeof(allPatterns) / sizeof(allPatterns[0]),",
        "    orderList,",
        "    sizeof(orderList) / sizeof(orderList[0]),",
        f"    {patterns[0]['length'] if patterns else 16},",
        f"    {def_tps},",
        f"    {def_tps8},",
        f"    {ch_count},",
        "};",
        "",
    ]
    write_text_lf(cpp_out, "\n".join(cpp_lines))

    # Clean up stale track-baked samples (STEP_/POLY_/SMP_/BEND_<SONG>_*) left over from previous exports of this track
    baked_prefix = f"{song_ident.upper()}_"
    baked_prefixes = (f"STEP_{baked_prefix}", f"POLY_{baked_prefix}", f"SMP_{baked_prefix}", f"BEND_{baked_prefix}")
    still_used = set(BASE_PROTECTED_ENUMS) | required_enums
    for sdir, skip in [
        (project_dir / "src/music", {"music_data.cpp"}),
        (project_dir / "src/audio", {"res_tracker_sounds.cpp", "tracker_music.cpp"}),
    ]:
        if not sdir.exists():
            continue
        for mf in sdir.glob("*.cpp"):
            if mf.name in skip:
                continue
            txt = read_text(mf)
            for ent in entries:
                if re.search(rf"\b{re.escape(ent['enumName'])}\b", txt):
                    still_used.add(ent["enumName"])
    kept_entries = []
    for ent in entries:
        en = ent["enumName"]
        if en.startswith(baked_prefixes) and en not in still_used:
            meta["samples"].pop(en, None)
            (sounds_dir / f"{ent['cName']}.wav").unlink(missing_ok=True)
        else:
            kept_entries.append(ent)
    entries = kept_entries

    # Update C++ sample library & .inc
    write_res_tracker_files(project_dir, entries)
    rebuild_tracker_inc(project_dir, entries)

    # Register in music_data.h / music_data.cpp
    _register_in_music_data(project_dir, song_ident, song_slug, track_enum)

    prev_dawn_path = str(meta["tracks"].get(song_ident, {}).get("dawnPath") or "")
    meta["tracks"][song_ident] = {
        "songName": payload["songName"],
        "slug": song_slug,
        "enumId": track_enum,
        "bpm": payload.get("bpm", 120),
        "channelCount": ch_count,
        "ticksPerStep": def_tps,
        "ticksPerStep8": def_tps8,
        "dawnPath": payload.get("dawnPath") or prev_dawn_path,
        "updatedAt": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    save_meta(project_dir, meta)
    return {"status": scan_project(project_dir), "trackEnum": track_enum, "file": f"src/music/track_{song_slug}.cpp"}


def _register_in_music_data(project_dir: Path, song_ident: str, song_slug: str, track_enum: str):
    md_h = project_dir / "src/music/music_data.h"
    md_cpp = project_dir / "src/music/music_data.cpp"
    backup_file(project_dir, md_h)
    backup_file(project_dir, md_cpp)

    ht = read_text(md_h)
    if track_enum not in ht:
        ht = re.sub(r"(\s*MUSIC_TRACK_COUNT)", f"\n    {track_enum},\\1", ht, count=1)
        write_text_lf(md_h, ht)

    ct = read_text(md_cpp)
    inc_line = f'#include "track_{song_slug}.h"'
    if inc_line not in ct:
        ct = re.sub(r'(#include\s+"music_data\.h"[^\n]*\n)', f"\\1{inc_line}\n", ct, count=1)
    sym_ref = f"&trackerSong_{song_ident}"
    if sym_ref not in ct:
        ct = re.sub(
            r"(const\s+TrackerSong\*\s+musicTracks\s*\[\s*MUSIC_TRACK_COUNT\s*\]\s*=\s*\{[\s\S]*?)(\};)",
            lambda m: m.group(1) + f"    {sym_ref}, // {track_enum}\n" + m.group(2),
            ct,
            count=1,
        )
    write_text_lf(md_cpp, ct)


def delete_track(project_dir: Path, track_name: str, purge_unused: bool = True) -> dict:
    tracks = parse_tracks(project_dir)
    tr = next((t for t in tracks if t["name"].lower() == track_name.lower() or t["symbol"] == track_name), None)
    if not tr:
        raise KeyError(f"Track '{track_name}' not found")

    slug = tr["file"].replace("track_", "", 1).replace(".cpp", "")
    h_p = project_dir / f"src/music/track_{slug}.h"
    c_p = project_dir / f"src/music/track_{slug}.cpp"
    backup_file(project_dir, h_p)
    backup_file(project_dir, c_p)
    h_p.unlink(missing_ok=True)
    c_p.unlink(missing_ok=True)

    md_h = project_dir / "src/music/music_data.h"
    md_cpp = project_dir / "src/music/music_data.cpp"
    if md_cpp.exists():
        backup_file(project_dir, md_cpp)
        ct = read_text(md_cpp)
        ct = re.sub(rf'^[ \t]*#include\s+"track_{re.escape(slug)}\.h"[ \t]*\n?', "", ct, flags=re.MULTILINE)
        ct = re.sub(rf'^[ \t]*&{re.escape(tr["symbol"])}\b[^\n]*\n?', "", ct, flags=re.MULTILINE)
        write_text_lf(md_cpp, ct)

    if md_h.exists() and tr["enumId"]:
        backup_file(project_dir, md_h)
        ht = read_text(md_h)
        ht = re.sub(rf"^[ \t]*{re.escape(tr['enumId'])}\s*,?[ \t]*(?://[^\n]*)?\n?", "", ht, flags=re.MULTILINE)
        write_text_lf(md_h, ht)

    meta = load_meta(project_dir)
    meta["tracks"].pop(tr["name"], None)
    save_meta(project_dir, meta)

    removed_samples = []
    if purge_unused:
        res_p = purge_unused_samples(project_dir)
        removed_samples = res_p["removedSamples"]
        return {"status": res_p["status"], "removedTrack": tr["name"], "removedSamples": removed_samples}

    return {"status": scan_project(project_dir), "removedTrack": tr["name"], "removedSamples": removed_samples}


def reverse_import_track(project_dir: Path, track_name: str) -> dict:
    """
    Reconstruct a dawn/2 JSON project from src/music/track_<name>.cpp + tracker_meta.json
    so existing game tracks can be viewed/edited in DAWN.
    """
    tracks = parse_tracks(project_dir)
    tr = next((t for t in tracks if t["name"].lower() == track_name.lower() or t["symbol"] == track_name), None)
    if not tr:
        raise KeyError(f"Track '{track_name}' not found")

    cpp_t = read_text(project_dir / "src/music" / tr["file"])
    meta = load_meta(project_dir)
    entries = {e["enumName"]: e for e in parse_res_tracker_sounds(project_dir)}
    tr_meta = meta["tracks"].get(tr["name"], {})

    pat_defs = re.findall(r"\{\s*(pat\d+_events)\s*,\s*([A-Za-z0-9_]+)(?:\s*,\s*(\d+))?(?:\s*,\s*(\d+))?(?:\s*,\s*(\d+))?(?:\s*,\s*(\d+))?(?:\s*,\s*([A-Za-z0-9_]+)\s*,\s*(\d+))?\s*\}", cpp_t)
    defines = {m.group(1): int(m.group(2)) for m in re.finditer(r"#define\s+(PATLEN_\w+)\s+(\d+)", cpp_t)}

    # Collect per-pattern events
    m_ord = re.search(r"orderList\s*\[\s*\]\s*=\s*\{([^}]*)\}", cpp_t)
    order = [int(x.strip()) for x in m_ord.group(1).split(",") if x.strip().isdigit()] if m_ord else [0]

    def resolve_len(tok: str) -> int:
        return defines.get(tok, int(tok) if tok.isdigit() else 16)

    bpm = float(tr_meta.get("bpm") or 120)
    tps_ref = tr["ticksPerStep8"] / 256.0 if tr["ticksPerStep8"] else float(tr["ticksPerStep"])
    beats_per_step = (tps_ref / 64.0) * (bpm / 60.0)
    # Snap step duration softly to 1/16 if close
    q_step = max(0.0625, round(beats_per_step * 4.0) / 4.0)

    n_ch = max(1, min(8, tr["channelCount"] or 1))
    ch_ids = [f"ch{c + 1}" for c in range(n_ch)]
    dawn_patterns = []

    first_sample_by_ch = {cid: None for cid in ch_ids}

    for pi, pd in enumerate(pat_defs):
        arr_name, len_tok, _tps, tsig, _tps8, pch_s, tr_arr_name, _tr_cnt = pd
        plen = resolve_len(len_tok)
        pch = int(pch_s) if pch_s else n_ch
        m_arr = re.search(rf"static\s+const\s+TrackerEvent\s+{re.escape(arr_name)}\s*\[\s*\]\s*=\s*\{{([\s\S]*?)\}};", cpp_t)
        ev_tuples = re.findall(r"\{\s*(\d+)\s*,\s*([A-Za-z0-9_]+)\s*,\s*(0x[0-9A-Fa-f]+|\d+)(?:\s*,\s*(0x[0-9A-Fa-f]+|\d+))?[^}]*\}", m_arr.group(1)) if m_arr else []

        notes_by_ch = {cid: [] for cid in ch_ids}
        bends_by_ch = {cid: [] for cid in ch_ids}
        chord_counter = 1
        for c in range(min(n_ch, pch)):
            active = None
            vol_points = []
            for st in range(plen):
                idx = c * plen + st
                if idx >= len(ev_tuples):
                    break
                nt_t, inst_s, vol_s = int(ev_tuples[idx][0]), ev_tuples[idx][1], int(ev_tuples[idx][2], 0)
                ps_i = int(ev_tuples[idx][3], 0) if len(ev_tuples[idx]) > 3 and ev_tuples[idx][3] else 0
                if nt_t == 1:
                    if active is not None:
                        notes_by_ch[ch_ids[c]].append(active)
                        if vol_points:
                            bends_by_ch[ch_ids[c]].extend(vol_points)
                        active = None
                    sm = meta["samples"].get(inst_s, {})
                    if not first_sample_by_ch[ch_ids[c]] and sm and sm.get("kind") not in ("slice", "chord"):
                        first_sample_by_ch[ch_ids[c]] = (inst_s, sm)
                    if sm.get("kind") == "chord" and isinstance(sm.get("chordSpec"), list) and len(sm["chordSpec"]) >= 2:
                        cid_chord = f"c{chord_counter}"
                        chord_counter += 1
                        s0_b = round(st * q_step, 4)
                        for cn_item in sm["chordSpec"]:
                            rs_b = float(cn_item[0]) if len(cn_item) > 0 else 0.0
                            dl_b = max(q_step, float(cn_item[1]) if len(cn_item) > 1 else q_step)
                            mn_c = int(cn_item[2]) if len(cn_item) > 2 else 60
                            vl_c = min(1.0, float(cn_item[3]) if len(cn_item) > 3 else 0.85)
                            notes_by_ch[ch_ids[c]].append({"s": round(s0_b + rs_b, 4), "l": round(dl_b, 4), "n": mn_c, "v": round(vl_c, 2), "sample": inst_s, "chord": cid_chord})
                        vol_points = []
                    else:
                        midi_n = int(sm.get("note", 60))
                        if ps_i > 0 and ps_i != 0x1000:
                            midi_n = max(0, min(127, int(round(midi_n + 12.0 * math.log2(ps_i / 4096.0)))))
                        active = {"s": round(st * q_step, 4), "l": q_step, "n": midi_n, "v": min(1.0, round(vol_s / 256.0, 2)), "sample": inst_s}
                        vol_points = []
                elif nt_t == 2 and active is not None:
                    active["l"] = max(q_step, round(st * q_step - active["s"], 4))
                    notes_by_ch[ch_ids[c]].append(active)
                    if vol_points:
                        bends_by_ch[ch_ids[c]].extend(vol_points)
                    active = None
                    vol_points = []
                elif nt_t == 3 and active is not None:
                    active["l"] = round((st + 1) * q_step - active["s"], 4)
                    vol_points.append({"s": round(st * q_step, 4), "l": q_step, "n": active["n"], "v": max(0.01, min(1.0, round(vol_s / 256.0, 2)))})
                elif nt_t == 0 and active is not None:
                    active["l"] = round((st + 1) * q_step - active["s"], 4)
            if active is not None:
                notes_by_ch[ch_ids[c]].append(active)
                if vol_points:
                    bends_by_ch[ch_ids[c]].extend(vol_points)

        note_names = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
        fmt_notes = {}
        for cid, lst in notes_by_ch.items():
            b_lst = bends_by_ch.get(cid, [])
            if not lst and not b_lst:
                continue
            rows = [[x["s"], x["l"], note_names[x["n"] % 12] + str(x["n"] // 12 - 1), x["v"], 0, 1, 0, "", 0, x["chord"]] if x.get("chord") else [x["s"], x["l"], note_names[x["n"] % 12] + str(x["n"] // 12 - 1), x["v"]] for x in lst]
            for bx in b_lst:
                rows.append([bx["s"], bx["l"], note_names[bx["n"] % 12] + str(bx["n"] // 12 - 1), bx["v"], 0, 1, 1])
            fmt_notes[cid] = rows

        pat_regions = []
        if tr_arr_name and tr_arr_name != "nullptr":
            m_tr = re.search(rf"static\s+const\s+TrackerTempoRegion\s+{re.escape(tr_arr_name)}\s*\[\s*\]\s*=\s*\{{([\s\S]*?)\}};", cpp_t)
            if m_tr:
                for ss, es, tt8 in re.findall(r"\{\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*\}", m_tr.group(1)):
                    sec_per_step = (int(tt8) / 256.0) / 64.0
                    rbpm = round((60.0 * q_step) / max(0.01, sec_per_step), 1)
                    pat_regions.append({
                        "id": f"reg{len(pat_regions) + 1}",
                        "s": round(int(ss) * q_step, 4),
                        "e": round(int(es) * q_step, 4),
                        "root": 0,
                        "mode": "chromatic",
                        "sig": f"{int(tsig) if tsig else 4}/4",
                        "bpm": max(40.0, min(300.0, rbpm)),
                    })

        pat_obj = {
            "id": f"pat{pi + 1}",
            "name": f"Pattern {pi + 1}",
            "sig": f"{int(tsig) if tsig else 4}/4",
            "length": round(plen * q_step, 4),
            "notes": fmt_notes,
        }
        if pat_regions:
            pat_obj["regions"] = pat_regions
        dawn_patterns.append(pat_obj)

    # Playlist from orderList
    playlist = []
    pos_b = 0.0
    pat_len_map = {p["id"]: p["length"] for p in dawn_patterns}
    for oi in order:
        if 0 <= oi < len(dawn_patterns):
            pid = dawn_patterns[oi]["id"]
            ln = pat_len_map[pid]
            playlist.append({"pattern": pid, "track": 1, "start": round(pos_b, 4), "length": round(ln, 4)})
            pos_b += ln

    channels = []
    gb_channels = {}
    for c, cid in enumerate(ch_ids):
        sm_pair = first_sample_by_ch.get(cid)
        sm = sm_pair[1] if sm_pair else {}
        is_pad_ch = bool(sm.get("isPad") or sm.get("kind") == "pad")
        inst_nm = str(sm.get("instName") or sm.get("presetName") or f"GB Ch {c + 1}").strip()
        channels.append({
            "id": cid,
            "type": "sampler",
            "name": inst_nm[:24],
            "vol": 0.85,
            "mixer": c + 1,
            "sample": None,
        })
        gb_channels[cid] = {
            "render": True,
            "slot": c,
            "mode": "pad" if is_pad_ch else "auto",
            "sf2Path": sm.get("sf2Path") or "",
            "sf2Bank": sm.get("bank"),
            "sf2Preset": sm.get("preset"),
            "sf2Name": sm.get("presetName") or "",
            "instName": inst_nm,
            "noteSteps": sm.get("noteSteps") or 4,
            "fadeOut": bool(sm.get("fadeOut", False)),
            "fadeOutSteps": sm.get("fadeOutSteps") or 1,
            "padEnum": sm.get("basePadEnum") or (sm_pair[0] if is_pad_ch and sm_pair else ""),
            "padSampleId": sm.get("sampleId") if is_pad_ch else None,
            "padLoopStart": sm.get("loopStart", 0) if is_pad_ch else 0,
            "padLoopEnd": sm.get("loopEnd", 0) if is_pad_ch else 0,
            "padOrigPitch": sm.get("note", 60) if is_pad_ch else 60,
        }

    return {
        "format": "dawn/2",
        "name": tr["name"],
        "bpm": bpm,
        "mode": "song",
        "current": dawn_patterns[0]["id"] if dawn_patterns else "pat1",
        "graveblood": {
            "enabled": True,
            "channelCount": n_ch,
            "stepBeats": q_step,
            "ticksPerStep": tr["ticksPerStep"],
            "tpsAuto": True,
            "previewGba": False,
            "channels": gb_channels,
        },
        "channels": channels,
        "patterns": dawn_patterns,
        "playlist": playlist,
        "mixer": [{"name": "Master"}] + [{"name": f"GB Ch {c + 1}"} for c in range(n_ch)],
    }
