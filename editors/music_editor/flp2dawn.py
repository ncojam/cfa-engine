#!/usr/bin/env python3
"""
Convert an FL Studio (.flp) project into a DAWN (dawn/2) project file.

Usage:
    python3 editors/music_editor/flp2dawn.py /path/to/Track.flp
    python3 editors/music_editor/flp2dawn.py /path/to/Track.flp -o editors/music_editor/projects/Track.dawn
"""
import argparse
import json
import math
import re
import struct
from pathlib import Path

HERE = Path(__file__).resolve().parent
CONFIG_PATH = HERE / "config.json"

NOTE_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
PASTEL = [
    "#ff9ecf", "#9fd3ff", "#fff09e", "#b8f59e", "#c3a6ff",
    "#8fe8cf", "#ffc59e", "#ffb3b3", "#d4b8ff", "#a0f0e0",
]

GM_NAMES = [
    "Acoustic Grand Piano", "Bright Acoustic Piano", "Electric Grand Piano", "Honky-tonk Piano",
    "Electric Piano 1", "Electric Piano 2", "Harpsichord", "Clavinet",
    "Celesta", "Glockenspiel", "Music Box", "Vibraphone",
    "Marimba", "Xylophone", "Tubular Bells", "Dulcimer",
    "Drawbar Organ", "Percussive Organ", "Rock Organ", "Church Organ",
    "Reed Organ", "Accordion", "Harmonica", "Tango Accordion",
    "Acoustic Guitar (nylon)", "Acoustic Guitar (steel)", "Electric Guitar (jazz)", "Electric Guitar (clean)",
    "Electric Guitar (muted)", "Overdriven Guitar", "Distortion Guitar", "Guitar Harmonics",
    "Acoustic Bass", "Electric Bass (finger)", "Electric Bass (pick)", "Fretless Bass",
    "Slap Bass 1", "Slap Bass 2", "Synth Bass 1", "Synth Bass 2",
    "Violin", "Viola", "Cello", "Contrabass",
    "Tremolo Strings", "Pizzicato Strings", "Orchestral Harp", "Timpani",
    "String Ensemble 1", "String Ensemble 2", "SynthStrings 1", "SynthStrings 2",
    "Choir Aahs", "Voice Oohs", "Synth Voice", "Orchestra Hit",
    "Trumpet", "Trombone", "Tuba", "Muted Trumpet",
    "French Horn", "Brass Section", "SynthBrass 1", "SynthBrass 2",
    "Soprano Sax", "Alto Sax", "Tenor Sax", "Baritone Sax",
    "Oboe", "English Horn", "Bassoon", "Clarinet",
    "Piccolo", "Flute", "Recorder", "Pan Flute",
    "Blown Bottle", "Shakuhachi", "Whistle", "Ocarina",
    "Lead 1 (square)", "Lead 2 (sawtooth)", "Lead 3 (calliope)", "Lead 4 (chiff)",
    "Lead 5 (charang)", "Lead 6 (voice)", "Lead 7 (fifths)", "Lead 8 (bass + lead)",
    "Pad 1 (new age)", "Pad 2 (warm)", "Pad 3 (polysynth)", "Pad 4 (choir)",
    "Pad 5 (bowed)", "Pad 6 (metallic)", "Pad 7 (halo)", "Pad 8 (sweep)",
    "FX 1 (rain)", "FX 2 (soundtrack)", "FX 3 (crystal)", "FX 4 (atmosphere)",
    "FX 5 (brightness)", "FX 6 (goblins)", "FX 7 (echoes)", "FX 8 (sci-fi)",
    "Sitar", "Banjo", "Shamisen", "Koto",
    "Kalimba", "Bagpipe", "Fiddle", "Shanai",
    "Tinkle Bell", "Agogo", "Steel Drums", "Woodblock",
    "Taiko Drum", "Melodic Tom", "Synth Drum", "Reverse Cymbal",
    "Guitar Fret Noise", "Breath Noise", "Seashore", "Bird Tweet",
    "Telephone Ring", "Helicopter", "Applause", "Gunshot",
]


def midi_to_name(n: int) -> str:
    n = max(0, min(127, int(n)))
    return f"{NOTE_NAMES[n % 12]}{n // 12 - 1}"


def q4(x: float) -> float:
    return round(float(x), 4)


def slugify(name: str, used: set[str]) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", (name or "item").lower()).strip("-") or "item"
    s = base
    i = 2
    while s in used:
        s = f"{base}-{i}"
        i += 1
    used.add(s)
    return s


def read_utf16(b: bytes) -> str:
    return b.decode("utf-16-le", errors="replace").rstrip("\x00").strip()


def parse_flp(path: Path) -> dict:
    data = path.read_bytes()
    if data[:4] != b"FLhd":
        raise ValueError(f"{path}: not an FLP file (missing FLhd)")
    hlen, fmt, nch, ppq = struct.unpack_from("<IHHH", data, 4)
    off = 8 + hlen
    if data[off:off + 4] != b"FLdt":
        raise ValueError(f"{path}: missing FLdt chunk")
    dlen = struct.unpack_from("<I", data, off + 4)[0]
    pos = off + 8
    end = min(len(data), pos + dlen)

    bpm = 120.0
    sig_n, sig_d = 4, 4
    channels: dict[int, dict] = {}
    patterns: dict[int, dict] = {}
    playlist_raw = b""

    cur_ch = None
    cur_pat = None

    while pos < end:
        eid = data[pos]
        pos += 1
        if eid < 64:
            val = data[pos]
            pos += 1
        elif eid < 128:
            val = struct.unpack_from("<H", data, pos)[0]
            pos += 2
        elif eid < 192:
            val = struct.unpack_from("<I", data, pos)[0]
            pos += 4
        else:
            ln = 0
            sh = 0
            while True:
                b = data[pos]
                pos += 1
                ln |= (b & 0x7F) << sh
                if not (b & 0x80):
                    break
                sh += 7
            val = data[pos:pos + ln]
            pos += ln

        if eid == 156:
            bpm = val / 1000.0 if val > 1000 else float(val)
        elif eid == 17:
            sig_n = int(val) or 4
        elif eid == 18:
            sig_d = int(val) or 4
        elif eid == 64:
            cur_ch = int(val)
            channels[cur_ch] = {
                "idx": cur_ch, "name": "", "plugin": "",
                "type": 0, "midi_ch": None, "gm_prog": None,
            }
        elif eid == 21 and cur_ch is not None:
            channels[cur_ch]["type"] = int(val)
        elif eid == 201 and cur_ch is not None:
            channels[cur_ch]["plugin"] = read_utf16(val)
        elif eid == 203 and cur_ch is not None:
            channels[cur_ch]["name"] = read_utf16(val)
        elif eid == 213 and cur_ch is not None:
            ch = channels[cur_ch]
            if ch["plugin"] == "MIDI Out" and len(val) >= 32:
                ch["midi_ch"] = int(struct.unpack_from("<I", val, 4)[0])
                ch["gm_prog"] = int(val[30])
        elif eid == 65:
            cur_pat = int(val)
            patterns.setdefault(cur_pat, {"idx": cur_pat, "name": "", "notes": []})
        elif eid == 193 and cur_pat is not None:
            name = read_utf16(val)
            if name:
                patterns[cur_pat]["name"] = name
        elif eid == 224 and cur_pat is not None:
            notes = patterns[cur_pat]["notes"]
            for i in range(0, len(val) - 23, 24):
                tick, flags, rack, length, key = struct.unpack_from("<IHHII", val, i)
                fine, u1, rel, midich, pan, vel = struct.unpack_from("<BBBBBB", val, i + 18)
                notes.append({
                    "tick": tick,
                    "rack": rack,
                    "len": length,
                    "key": key,
                    "vel": vel,
                })
        elif eid == 233:
            playlist_raw = val

    playlist = []
    if playlist_raw and len(playlist_raw) % 60 == 0:
        for i in range(0, len(playlist_raw), 60):
            tick, pat_base, item_idx, length, trk_idx = struct.unpack_from("<IHHII", playlist_raw, i)
            so_i, eo_i = struct.unpack_from("<ii", playlist_raw, i + 24)
            pat_idx = item_idx - pat_base
            if pat_idx not in patterns or length == 0:
                continue
            track = max(0, 500 - trk_idx - 1)
            playlist.append({
                "pat_idx": pat_idx,
                "tick": tick,
                "len": length,
                "track": track,
                "start_off": so_i if so_i >= 0 else 0,
            })

    return {
        "ppq": ppq or 96,
        "bpm": round(bpm, 2),
        "sig": [sig_n, sig_d],
        "channels": channels,
        "patterns": patterns,
        "playlist": playlist,
    }


def load_default_sf2() -> str:
    if CONFIG_PATH.is_file():
        try:
            cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            return cfg.get("sf2Path") or ""
        except Exception:
            pass
    return ""


def convert_to_dawn(flp: dict, name: str, sf2_path: str = "", include_all_patterns: bool = False) -> dict:
    ppq = float(flp["ppq"])
    sig_str = f"{flp['sig'][0]}/{flp['sig'][1]}"

    if include_all_patterns or not flp["playlist"]:
        used_pat_idxs = sorted(k for k, v in flp["patterns"].items() if v["notes"])
    else:
        used_pat_idxs = sorted({c["pat_idx"] for c in flp["playlist"]})

    used_racks = set()
    for pi in used_pat_idxs:
        for nt in flp["patterns"][pi]["notes"]:
            used_racks.add(nt["rack"])

    ch_ids: dict[int, str] = {}
    used_ch_slugs: set[str] = set()
    dawn_channels = []
    gb_channels = {}
    mixer = [{"name": "Master", "vol": 0.85, "pan": 0, "fx": []}]

    for slot, rack in enumerate(sorted(used_racks)):
        src = flp["channels"].get(rack, {"idx": rack, "name": "", "plugin": "", "midi_ch": None, "gm_prog": None})
        is_drums = (src.get("midi_ch") == 9)
        prog = src.get("gm_prog")
        if is_drums:
            sf2_bank, sf2_preset = 128, 0
            label = "Drums"
        elif prog is not None and 0 <= prog < len(GM_NAMES):
            sf2_bank, sf2_preset = 0, prog
            label = GM_NAMES[prog]
        else:
            sf2_bank, sf2_preset = 0, 0
            label = src.get("name") or f"Ch {rack + 1}"

        if src.get("name") and not src["name"].startswith("MIDI Out"):
            display = src["name"]
        else:
            display = label

        cid = slugify(display, used_ch_slugs)
        ch_ids[rack] = cid
        color = PASTEL[slot % len(PASTEL)]

        mixer.append({"name": display, "color": color, "vol": 0.8, "pan": 0, "fx": []})
        dawn_channels.append({
            "id": cid,
            "type": "sampler",
            "name": display,
            "color": color,
            "vol": 0.8,
            "pan": 0,
            "mixer": slot + 1,
            "sample": None,
            "params": {
                "root": 60, "tune": 0, "start": 0, "att": 0.001, "rel": 0.08,
                "oneshot": True, "rev": False,
            },
        })
        gb_channels[cid] = {
            "render": True,
            "slot": slot,
            "mode": "auto",
            "tailOverlap": False,
            "overflow": "drop",
            "sf2Path": sf2_path,
            "sf2Bank": sf2_bank,
            "sf2Preset": sf2_preset,
            "sf2Name": label,
            "customSample": "",
            "customRoot": 60,
            "instName": display,
            "noteSteps": 1 if is_drums else 2,
            "fadeOut": False,
            "fadeOutSteps": 1,
            "delayOn": False,
            "delaySteps": 2,
            "delayPriority": "same",
            "padEnum": "",
            "padSampleId": None,
            "padSource": "",
            "padOsc3Hash": "",
            "padStart": 0,
            "padLoopStart": 0,
            "padLoopEnd": 0,
            "padOrigPitch": 60,
        }

    pat_ids: dict[int, str] = {}
    used_pat_slugs: set[str] = set()
    dawn_patterns = []

    for idx_i, pi in enumerate(used_pat_idxs):
        src = flp["patterns"][pi]
        pname = src["name"] or f"Pattern {pi}"
        pid = slugify(f"p{pi}-{pname}" if pname.startswith("MIDI Out") else pname, used_pat_slugs)
        pat_ids[pi] = pid

        notes_by_ch: dict[str, list] = {}
        max_end = 0.0
        for nt in src["notes"]:
            cid = ch_ids.get(nt["rack"])
            if not cid:
                continue
            s_beat = q4(nt["tick"] / ppq)
            dur = q4(max(0.0625, nt["len"] / ppq)) if nt["len"] > 0 else 0.25
            vel = round(max(0.05, min(1.0, (nt["vel"] or 100) / 127.0)), 3)
            notes_by_ch.setdefault(cid, []).append([s_beat, dur, midi_to_name(nt["key"]), vel])
            if s_beat + dur > max_end:
                max_end = s_beat + dur

        for lst in notes_by_ch.values():
            lst.sort(key=lambda x: (x[0], x[2]))

        bar_len = flp["sig"][0] * (4.0 / flp["sig"][1])
        pat_len = max(bar_len, math.ceil(max_end / bar_len - 1e-6) * bar_len) if max_end > 0 else bar_len
        dawn_patterns.append({
            "id": pid,
            "name": f"P{pi} {pname}" if pname.startswith("MIDI Out") else pname,
            "color": PASTEL[idx_i % len(PASTEL)],
            "sig": sig_str,
            "length": q4(pat_len),
            "regions": [],
            "notes": notes_by_ch,
        })

    dawn_playlist = []
    for cl in sorted(flp["playlist"], key=lambda x: (x["tick"], x["track"])):
        pid = pat_ids.get(cl["pat_idx"])
        if not pid:
            continue
        item = {
            "pattern": pid,
            "track": cl["track"] + 1,
            "start": q4(cl["tick"] / ppq),
            "length": q4(cl["len"] / ppq),
        }
        if cl["start_off"] > 0:
            item["offset"] = q4(cl["start_off"] / ppq)
        dawn_playlist.append(item)

    return {
        "format": "dawn/2",
        "_about": "DAWN project (nikita.os), converted from FL Studio .flp via flp2dawn.py",
        "name": name,
        "bpm": flp["bpm"],
        "swing": 0,
        "mode": "song" if dawn_playlist else "pat",
        "current": dawn_patterns[0]["id"] if dawn_patterns else "pattern",
        "graveblood": {
            "enabled": True,
            "channelCount": min(14, max(7, len(dawn_channels))),
            "stepBeats": 0.25,
            "ticksPerStep": 16,
            "tpsAuto": True,
            "previewGba": True,
            "channels": gb_channels,
        },
        "channels": dawn_channels,
        "patterns": dawn_patterns,
        "playlist": dawn_playlist,
        "mixer": mixer,
        "mods": [],
        "layout": {},
    }


def main():
    ap = argparse.ArgumentParser(description="Convert FL Studio .flp to DAWN (dawn/2) project")
    ap.add_argument("input", type=Path, help="Path to .flp file")
    ap.add_argument("-o", "--output", type=Path, default=None, help="Output .dawn path")
    ap.add_argument("--name", default=None, help="Project name (default: input stem)")
    ap.add_argument("--sf2", default=None, help="Default SF2 path (default: from config.json)")
    ap.add_argument("--all-patterns", action="store_true", help="Include patterns not placed in playlist")
    args = ap.parse_args()

    inp = args.input.expanduser().resolve()
    name = args.name or inp.stem
    out = args.output or (HERE / "projects" / f"{name}.dawn")
    sf2 = args.sf2 if args.sf2 is not None else load_default_sf2()

    flp = parse_flp(inp)
    dawn = convert_to_dawn(flp, name=name, sf2_path=sf2, include_all_patterns=args.all_patterns)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(dawn, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print(f"Converted: {inp} -> {out}")
    print(f"  BPM: {dawn['bpm']} | Sig: {flp['sig'][0]}/{flp['sig'][1]} | PPQ: {flp['ppq']}")
    print(f"  Channels (used only): {len(dawn['channels'])} (skipped {len(flp['channels']) - len(dawn['channels'])})")
    for ch in dawn["channels"]:
        gbc = dawn["graveblood"]["channels"][ch["id"]]
        print(f"    - {ch['id']:24s} -> SF2 bank={gbc['sf2Bank']} preset={gbc['sf2Preset']} ({gbc['sf2Name']})")
    print(f"  Patterns: {len(dawn['patterns'])} | Playlist clips: {len(dawn['playlist'])}")


if __name__ == "__main__":
    main()
