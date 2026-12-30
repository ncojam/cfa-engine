#!/usr/bin/env python3
"""
Pure-Python SoundFont (.sf2) parser, sample/loop extractor, MIDI writer, and fluidsynth/ffmpeg renderer.
No third-party dependencies required beyond Python stdlib + numpy + system fluidsynth/ffmpeg.
"""
import hashlib
import io
import os
import shutil
import struct
import subprocess
import tempfile
import wave
from pathlib import Path

import numpy as np

FLUIDSYNTH_BIN = shutil.which("fluidsynth") or "/usr/bin/fluidsynth"
FFMPEG_BIN = shutil.which("ffmpeg") or "/usr/bin/ffmpeg"

# SF2 Generator IDs needed for instrument -> sample linking & loop overrides
GEN_START_ADDR_OFS = 0
GEN_END_ADDR_OFS = 1
GEN_STARTLOOP_ADDR_OFS = 2
GEN_ENDLOOP_ADDR_OFS = 3
GEN_START_ADDR_COARSE = 4
GEN_MOD_ENV_TO_PITCH = 7
GEN_END_ADDR_COARSE = 12
GEN_STARTLOOP_ADDR_COARSE = 45
GEN_ENDLOOP_ADDR_COARSE = 50
GEN_KEY_RANGE = 43
GEN_VEL_RANGE = 44
GEN_INSTRUMENT = 41
GEN_SAMPLE_ID = 53
GEN_SAMPLE_MODES = 54
GEN_OVERRIDING_ROOT_KEY = 58


def _iter_chunks(data: bytes, start: int, end: int):
    pos = start
    while pos + 8 <= end:
        cid = data[pos:pos + 4]
        size = struct.unpack_from("<I", data, pos + 4)[0]
        body_start = pos + 8
        body_end = min(end, body_start + size)
        if cid in (b"RIFF", b"LIST"):
            form = data[body_start:body_start + 4]
            yield cid, form, body_start + 4, body_end
        else:
            yield cid, None, body_start, body_end
        pos = body_start + size + (size & 1)


def _decode_cstr(raw: bytes) -> str:
    return raw.split(b"\x00", 1)[0].decode("latin-1", errors="replace").strip()


def parse_sf2(sf2_path: str | Path) -> dict:
    """
    Parse SF2 presets, instruments, sample headers, loop regions, and smpl PCM byte offset.
    Returns { path, size, presets: [...], samples: [...], smplOffset, smplSize }.
    """
    p = Path(sf2_path)
    data = p.read_bytes()
    if len(data) < 12 or data[:4] != b"RIFF" or data[8:12] != b"sfbk":
        raise ValueError(f"Not a valid SoundFont (.sf2): {sf2_path}")

    pdta = {}
    smpl_offset = 0
    smpl_size = 0

    for cid, form, b0, b1 in _iter_chunks(data, 12, len(data)):
        if cid == b"LIST" and form == b"sdta":
            for scid, _, sb0, sb1 in _iter_chunks(data, b0, b1):
                if scid == b"smpl":
                    smpl_offset = sb0
                    smpl_size = sb1 - sb0
        elif cid == b"LIST" and form == b"pdta":
            for pcid, _, pb0, pb1 in _iter_chunks(data, b0, b1):
                pdta[pcid.decode("latin-1")] = data[pb0:pb1]

    def rec_parse(key: str, fmt: str):
        buf = pdta.get(key, b"")
        sz = struct.calcsize(fmt)
        return [struct.unpack_from(fmt, buf, i) for i in range(0, len(buf) - sz + 1, sz)]

    phdrs = rec_parse("phdr", "<20sHHHIII")
    pbags = rec_parse("pbag", "<HH")
    pgens = rec_parse("pgen", "<HH")  # oper(u16), amount(u16/i16)
    insts = rec_parse("inst", "<20sH")
    ibags = rec_parse("ibag", "<HH")
    igens = rec_parse("igen", "<HH")
    shdrs = rec_parse("shdr", "<20sIIIIIBbHH")

    samples = []
    # Last record is EOS
    for idx, rec in enumerate(shdrs[:-1] if len(shdrs) > 1 else []):
        name_b, s_start, s_end, l_start, l_end, s_rate, orig_pitch, pitch_corr, s_link, s_type = rec
        samples.append({
            "index": idx,
            "name": _decode_cstr(name_b),
            "start": int(s_start),
            "end": int(s_end),
            "loopStart": max(0, int(l_start) - int(s_start)),
            "loopEnd": max(0, int(l_end) - int(s_start)),
            "sampleRate": int(s_rate) or 44100,
            "origPitch": int(orig_pitch),
            "pitchCorr": int(pitch_corr),
            "sampleType": int(s_type),
        })

    # Parse instruments -> linked sample IDs + key ranges + loop modes
    inst_zones = []
    for i in range(max(0, len(insts) - 1)):
        iname_b, ibag_idx = insts[i]
        next_ibag = insts[i + 1][1] if i + 1 < len(insts) else len(ibags)
        sample_refs = []
        global_gens = {}
        for z in range(ibag_idx, min(next_ibag, len(ibags))):
            g0 = ibags[z][0]
            g1 = ibags[z + 1][0] if z + 1 < len(ibags) else len(igens)
            z_gens = {}
            for gi in range(g0, min(g1, len(igens))):
                op, amt = igens[gi]
                z_gens[op] = amt
            if GEN_SAMPLE_ID in z_gens:
                merged = {**global_gens, **z_gens}
                sid = merged[GEN_SAMPLE_ID]
                kr = merged.get(GEN_KEY_RANGE, 0x7F00)
                k_lo, k_hi = kr & 0xFF, (kr >> 8) & 0xFF
                root = merged.get(GEN_OVERRIDING_ROOT_KEY, None)
                if root is not None and root >= 128:
                    root = None
                sample_refs.append({
                    "sampleId": int(sid),
                    "keyLo": int(k_lo),
                    "keyHi": int(k_hi),
                    "root": int(root) if root is not None else None,
                    "sampleMode": int(merged.get(GEN_SAMPLE_MODES, 0)),
                })
            else:
                global_gens.update(z_gens)
        inst_zones.append({
            "name": _decode_cstr(iname_b),
            "samples": sample_refs,
        })

    # Parse presets
    presets = []
    for i in range(max(0, len(phdrs) - 1)):
        pname_b, preset_num, bank_num, pbag_idx, _, _, _ = phdrs[i]
        next_pbag = phdrs[i + 1][3] if i + 1 < len(phdrs) else len(pbags)
        linked_samples = []
        seen_sids = set()
        for z in range(pbag_idx, min(next_pbag, len(pbags))):
            g0 = pbags[z][0]
            g1 = pbags[z + 1][0] if z + 1 < len(pbags) else len(pgens)
            for gi in range(g0, min(g1, len(pgens))):
                op, amt = pgens[gi]
                if op == GEN_INSTRUMENT and 0 <= amt < len(inst_zones):
                    for ref in inst_zones[amt]["samples"]:
                        sid = ref["sampleId"]
                        if sid not in seen_sids and 0 <= sid < len(samples):
                            seen_sids.add(sid)
                            s = samples[sid]
                            linked_samples.append({
                                **ref,
                                "sampleName": s["name"],
                                "sampleRate": s["sampleRate"],
                                "lengthSamples": max(0, s["end"] - s["start"]),
                                "loopStart": s["loopStart"],
                                "loopEnd": s["loopEnd"],
                                "origPitch": ref["root"] if ref["root"] is not None else s["origPitch"],
                            })
        presets.append({
            "bank": int(bank_num),
            "preset": int(preset_num),
            "name": _decode_cstr(pname_b),
            "samples": linked_samples,
        })

    presets.sort(key=lambda x: (x["bank"], x["preset"], x["name"]))
    return {
        "path": str(p),
        "name": p.name,
        "size": len(data),
        "presets": presets,
        "samples": samples,
        "smplOffset": smpl_offset,
        "smplSize": smpl_size,
    }


def extract_sf2_sample(
    sf2_path: str | Path,
    sample_index: int,
    target_sr: int | None = None,
    midi_note: int | None = None,
    orig_pitch: int | None = None,
) -> tuple[bytes, dict]:
    """
    Extract one raw mono 16-bit PCM sample directly from .sf2 sdta/smpl chunk.
    Optionally resamples to target_sr and pitch-shifts to midi_note via ffmpeg while scaling loopStart/loopEnd.
    Returns (wav_bytes, metadata).
    """
    meta = parse_sf2(sf2_path)
    if sample_index < 0 or sample_index >= len(meta["samples"]):
        raise IndexError(f"Sample index {sample_index} out of range")
    s = meta["samples"][sample_index]
    smpl_off = meta["smplOffset"]
    raw_bytes_len = meta["smplSize"]
    start_b = s["start"] * 2
    end_b = s["end"] * 2
    if end_b <= start_b or end_b > raw_bytes_len:
        raise ValueError(f"Invalid sample bounds for {s['name']}")

    with open(sf2_path, "rb") as f:
        f.seek(smpl_off + start_b)
        pcm_bytes = f.read(end_b - start_b)

    src_sr = s["sampleRate"]
    loop_s = s["loopStart"]
    loop_e = s["loopEnd"]
    n_samples = len(pcm_bytes) // 2
    base_pitch = int(orig_pitch) if orig_pitch is not None else int(s["origPitch"])
    rate = (2.0 ** ((int(midi_note) - base_pitch) / 12.0)) if (midi_note is not None and int(midi_note) != base_pitch) else 1.0
    out_sr = int(target_sr) if target_sr else src_sr

    if ((target_sr and target_sr != src_sr) or abs(rate - 1.0) > 1e-4) and Path(FFMPEG_BIN).exists():
        with tempfile.TemporaryDirectory() as td:
            in_wav = Path(td) / "in.wav"
            out_wav = Path(td) / "out.wav"
            with wave.open(str(in_wav), "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(src_sr)
                w.writeframes(pcm_bytes)
            af = f"asetrate={src_sr * rate:.6f},aresample={out_sr}" if abs(rate - 1.0) > 1e-4 else f"aresample={out_sr}"
            subprocess.run(
                [FFMPEG_BIN, "-y", "-i", str(in_wav), "-ac", "1", "-af", af, "-sample_fmt", "s16", str(out_wav)],
                capture_output=True,
                check=True,
            )
            wav_bytes = out_wav.read_bytes()
        scale = (out_sr / float(src_sr)) / rate
        loop_s = int(round(loop_s * scale))
        loop_e = int(round(loop_e * scale))
        with wave.open(io.BytesIO(wav_bytes), "rb") as w:
            n_samples = w.getnframes()
    else:
        bio = io.BytesIO()
        with wave.open(bio, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(src_sr)
            w.writeframes(pcm_bytes)
        wav_bytes = bio.getvalue()
        out_sr = src_sr

    # Clamp loop bounds safely
    loop_s = max(0, min(loop_s, n_samples))
    loop_e = max(0, min(loop_e, n_samples))
    if loop_e <= loop_s:
        loop_s, loop_e = 0, 0

    return wav_bytes, {
        "index": sample_index,
        "name": s["name"],
        "sampleRate": out_sr,
        "origSampleRate": src_sr,
        "origPitch": int(midi_note) if midi_note is not None else s["origPitch"],
        "lengthSamples": n_samples,
        "durationSec": n_samples / float(out_sr),
        "loopStart": loop_s,
        "loopEnd": loop_e,
        "loopStartSec": loop_s / float(out_sr),
        "loopEndSec": loop_e / float(out_sr),
    }


def trim_wav_to_loop(wav_bytes: bytes, loop_start: int, loop_end: int, crossfade: bool = True, trim_start: int = 0) -> tuple[bytes, int, int]:
    """
    Trim a mono s16 WAV strictly to [trim_start .. loop_end) (4-sample aligned, no release tail)
    and optionally apply a short crossfade right before loop_end so loop wrap is click-free.
    Returns (trimmed_wav_bytes, rel_loop_start, rel_loop_end).
    """
    with wave.open(io.BytesIO(wav_bytes), "rb") as w:
        sr = w.getframerate() or 16384
        raw = w.readframes(w.getnframes())
    arr = np.frombuffer(raw, dtype=np.int16).astype(np.float32)
    n = (len(arr) // 4) * 4
    if n < 4:
        return wav_bytes, 0, len(arr)
    arr = arr[:n]
    ps = (max(0, min(int(trim_start), n - 4)) // 4) * 4
    ls = (max(ps, min(int(loop_start), n - 4)) // 4) * 4
    le = (max(ls + 4, min(int(loop_end), n)) // 4) * 4
    if crossfade and le > ls + 16 and (ls - ps) >= 16:
        xf = min(192, (le - ls) // 4, ls - ps)
        if xf >= 16:
            alpha = np.linspace(0.0, 1.0, xf, dtype=np.float32)
            arr[le - xf:le] = arr[le - xf:le] * (1.0 - alpha) + arr[ls - xf:ls] * alpha
    out_arr = np.round(np.clip(arr[ps:le], -32767.0, 32767.0)).astype(np.int16)
    return _pcm16_to_wav_bytes(out_arr, sr), ls - ps, le - ps


def _analyze_and_make_pad_wav(
    arr: np.ndarray,
    target_sr: int = 16384,
    midi_note: int = 60,
    name: str = "Pad",
    index: str = "wav",
    orig_sr: int = 44100,
    target_ls: int | None = None,
    target_le: int | None = None,
) -> tuple[bytes, dict]:
    """
    Shared pad analyzer: trims leading dead silence, normalizes quiet audio gently,
    finds a 4-sample-aligned sustain loop with similarity + zero-crossing + end crossfade,
    and returns (wav_bytes, info_dict).
    """
    t_ls_in = int(target_ls) if target_ls is not None and int(target_ls) > 0 else 0
    t_le_in = int(target_le) if target_le is not None and int(target_le) > t_ls_in else 0
    arr = np.asarray(arr, dtype=np.float32).copy()

    nz = np.where(np.abs(arr) > 24)[0]
    if len(nz) and int(nz[0]) > 64:
        cut0 = max(0, ((int(nz[0]) - 16) // 4) * 4)
        arr = arr[cut0:]

    peak = float(np.max(np.abs(arr))) if len(arr) else 0.0
    if 16.0 < peak < 18000.0:
        arr = arr * min(4.0, 24000.0 / peak)
    arr = np.clip(arr, -32760.0, 32760.0)

    n = (len(arr) // 4) * 4
    arr = arr[:max(16, n)]
    n = len(arr)

    if t_le_in > t_ls_in and n >= 64:
        t_ls = max(4, min(n - 32, (t_ls_in // 4) * 4))
        t_le = max(t_ls + 16, min(n, (t_le_in // 4) * 4))
        ls = t_ls
        search_s0 = max(4, t_ls - 128)
        search_s1 = min(t_le - 32, t_ls + 128)
        if search_s1 > search_s0:
            best_ls = ls
            best_score = 1e18
            for cand in range((search_s0 // 4) * 4, search_s1, 4):
                if arr[cand] >= 0 and arr[max(0, cand - 2)] <= 0:
                    sc = abs(arr[cand])
                    if sc < best_score:
                        best_score = sc
                        best_ls = cand
            ls = best_ls
        loop_span = max(32, t_le - ls)
        min_le = min(t_le - 16, max(ls + 32, t_le - min(512, loop_span // 2)))
        le = t_le
        w_len = min(256, max(16, ls // 2))
        if le > min_le + 16 and ls >= w_len:
            ref = arr[ls - w_len:ls]
            best_err = 1e30
            best_le = le
            for cand in range(min_le, t_le + 1, 4):
                seg = arr[cand - w_len:cand]
                err = float(np.mean((seg - ref) ** 2))
                if err < best_err:
                    best_err = err
                    best_le = cand
            le = best_le
    else:
        ls = min(max(4, (int(target_sr * 0.28) // 4) * 4), max(4, (n // 4 // 4) * 4))
        search_s0 = max(4, ls - 256)
        search_s1 = min(n - 512, ls + 256)
        if search_s1 > search_s0:
            best_ls = ls
            best_score = 1e18
            for cand in range((search_s0 // 4) * 4, search_s1, 4):
                if arr[cand] >= 0 and arr[max(0, cand - 2)] <= 0:
                    sc = abs(arr[cand])
                    if sc < best_score:
                        best_score = sc
                        best_ls = cand
            ls = best_ls

        min_le = min(n - 16, ls + max(256, (int(target_sr * 0.5) // 4) * 4))
        le = max(ls + 16, ((n - 16) // 4) * 4)
        w_len = min(256, max(32, ls // 2))
        if le > min_le + 64 and ls >= w_len:
            ref = arr[ls - w_len:ls]
            best_err = 1e30
            best_le = le
            for cand in range(min_le, n - 8, 4):
                seg = arr[cand - w_len:cand]
                err = float(np.mean((seg - ref) ** 2))
                if err < best_err:
                    best_err = err
                    best_le = cand
            le = best_le

    xf = min(256, (le - ls) // 4, ls)
    if xf >= 16:
        alpha = np.linspace(0.0, 1.0, xf, dtype=np.float32)
        arr[le - xf:le] = arr[le - xf:le] * (1.0 - alpha) + arr[ls - xf:ls] * alpha

    out_pcm = np.round(np.clip(arr[:le], -32767.0, 32767.0)).astype(np.int16)
    wav_bytes = _pcm16_to_wav_bytes(out_pcm, target_sr)
    return wav_bytes, {
        "index": index,
        "name": name,
        "sampleRate": int(target_sr),
        "origSampleRate": int(orig_sr),
        "origPitch": int(midi_note),
        "lengthSamples": int(le),
        "durationSec": float(le) / float(target_sr),
        "loopStart": int(ls),
        "loopEnd": int(le),
        "loopStartSec": float(ls) / float(target_sr),
        "loopEndSec": float(le) / float(target_sr),
    }


def extract_wav_pad(
    wav_bytes: bytes,
    target_sr: int = 16384,
    midi_note: int = 60,
    name: str = "Synth Pad",
    target_ls: int | None = None,
    target_le: int | None = None,
) -> tuple[bytes, dict]:
    """
    Convert arbitrary mono/stereo WAV bytes (e.g. rendered 3XOSC or chord from WebAudio)
    to target_sr mono s16 and analyze a seamless sustain loop.
    """
    with wave.open(io.BytesIO(wav_bytes), "rb") as w:
        src_sr = w.getframerate() or target_sr
        nch = w.getnchannels()
        sw = w.getsampwidth()
        raw = w.readframes(w.getnframes())

    if src_sr == target_sr and nch == 1 and sw == 2:
        arr = np.frombuffer(raw, dtype=np.int16).astype(np.float32)
    else:
        if not Path(FFMPEG_BIN).exists():
            raise RuntimeError(f"ffmpeg not found at {FFMPEG_BIN}")
        with tempfile.TemporaryDirectory() as td:
            in_f = Path(td) / "in.wav"
            conv_f = Path(td) / "pad16k.wav"
            in_f.write_bytes(wav_bytes)
            subprocess.run(
                [FFMPEG_BIN, "-y", "-i", str(in_f), "-ac", "1", "-ar", str(target_sr), "-sample_fmt", "s16", str(conv_f)],
                capture_output=True, text=True, check=True,
            )
            with wave.open(str(conv_f), "rb") as w:
                arr = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32)
    return _analyze_and_make_pad_wav(
        arr, target_sr=target_sr, midi_note=midi_note, name=name, index="wav",
        orig_sr=src_sr, target_ls=target_ls, target_le=target_le,
    )


def extract_sf2_preset_pad(
    sf2_path: str | Path,
    bank: int,
    preset: int,
    midi_note: int = 60,
    cache_dir: str | Path | None = None,
    target_sr: int = 16384,
    duration_sec: float = 2.8,
    target_ls: int | None = None,
    target_le: int | None = None,
) -> tuple[bytes, dict]:
    """
    Render the actual SF2 preset (layers, filter, detune, tuning, envelope) through FluidSynth
    and compute a seamless 4-sample-aligned sustain loop with smooth crossfade at loopEnd.
    When target_ls/target_le are provided, keeps the loop within that length budget.
    """
    import json

    t_ls_in = int(target_ls) if target_ls is not None and int(target_ls) > 0 else 0
    t_le_in = int(target_le) if target_le is not None and int(target_le) > t_ls_in else 0
    eff_dur = float(duration_sec)
    if t_le_in > 0:
        eff_dur = max(0.25, min(max(float(duration_sec), t_le_in / float(target_sr) + 0.1), (t_le_in + 256) / float(target_sr)))

    cdir = Path(cache_dir) if cache_dir else Path(tempfile.gettempdir()) / "dawn_gb_pad_cache"
    cdir.mkdir(parents=True, exist_ok=True)
    mt = int(Path(sf2_path).stat().st_mtime) if Path(sf2_path).exists() else 0
    sig = f"{sf2_path}|{mt}|{bank}|{preset}|{midi_note}|{target_sr}|{eff_dur:.2f}|{t_ls_in}|{t_le_in}|padv3"
    h = hashlib.sha1(sig.encode("utf-8")).hexdigest()[:16]
    cached_wav = cdir / f"padpreset_{bank}_{preset}_{midi_note}_{target_sr}_{h}.wav"
    cached_json = cdir / f"padpreset_{bank}_{preset}_{midi_note}_{target_sr}_{h}.json"
    if cached_wav.exists() and cached_json.exists():
        return cached_wav.read_bytes(), json.loads(cached_json.read_text(encoding="utf-8"))

    # Render sustained held note longer than capture window so release tail doesn't interfere
    hold_sec = max(1.6, float(duration_sec) + 0.5, eff_dur + 0.5)
    raw_wav = render_sf2_single_note(
        sf2_path=sf2_path,
        bank=bank,
        preset=preset,
        midi_note=midi_note,
        cache_dir=cdir,
        duration_sec=hold_sec,
        velocity=110,
        sample_rate=44100,
        trim_silence=False,
        quantize_8bit=False,
    )

    with tempfile.TemporaryDirectory() as td:
        conv_f = Path(td) / "pad16k.wav"
        subprocess.run(
            [FFMPEG_BIN, "-y", "-i", str(raw_wav), "-t", f"{eff_dur:.3f}", "-ac", "1", "-ar", str(target_sr), "-sample_fmt", "s16", str(conv_f)],
            capture_output=True, text=True, check=True,
        )
        with wave.open(str(conv_f), "rb") as w:
            frames = w.readframes(w.getnframes())
    arr = np.frombuffer(frames, dtype=np.int16).astype(np.float32)

    wav_bytes, info = _analyze_and_make_pad_wav(
        arr, target_sr=target_sr, midi_note=midi_note,
        name=f"Preset {bank}:{preset}", index="preset", orig_sr=44100,
        target_ls=t_ls_in, target_le=t_le_in,
    )
    cached_wav.write_bytes(wav_bytes)
    cached_json.write_text(json.dumps(info, ensure_ascii=False), encoding="utf-8")
    return wav_bytes, info


def _vlq(val: int) -> bytes:
    val = max(0, int(val))
    out = [val & 0x7F]
    val >>= 7
    while val:
        out.append((val & 0x7F) | 0x80)
        val >>= 7
    return bytes(reversed(out))


def build_midi_bytes(bpm: float, events: list[dict], ppq: int = 480) -> bytes:
    """
    Build a minimal single-track (Type 0) MIDI file in memory.
    events: list of { tick: int, raw: bytes }.
    Supported helpers: program_change, note_on, note_off, pitch_wheel, cc.
    """
    tempo_us = max(1000, int(round(60_000_000.0 / max(20.0, float(bpm)))))
    track = bytearray()
    # Set tempo at tick 0
    track += _vlq(0) + b"\xFF\x51\x03" + tempo_us.to_bytes(3, "big")

    sorted_evs = sorted(events, key=lambda e: e["tick"])
    last_tick = 0
    for ev in sorted_evs:
        tk = max(last_tick, int(ev["tick"]))
        delta = tk - last_tick
        last_tick = tk
        track += _vlq(delta) + ev["raw"]

    track += _vlq(ppq) + b"\xFF\x2F\x00"  # End of track
    header = b"MThd" + struct.pack(">IHHH", 6, 0, 1, ppq)
    trk_chunk = b"MTrk" + struct.pack(">I", len(track)) + bytes(track)
    return header + trk_chunk


def _midi_program_evs(ch: int, bank: int, preset: int, tick: int = 0) -> list[dict]:
    ch = ch & 0x0F
    if ch == 9:
        # In FluidSynth, MIDI channel 9 automatically defaults to percussion bank 128;
        # CC 0/32 data bytes must remain in 0..127.
        return [
            {"tick": tick, "raw": bytes([0xB0 | ch, 0, 0])},
            {"tick": tick, "raw": bytes([0xB0 | ch, 32, 0])},
            {"tick": tick, "raw": bytes([0xC0 | ch, preset & 0x7F])},
        ]
    return [
        {"tick": tick, "raw": bytes([0xB0 | ch, 0, bank & 0x7F])},
        {"tick": tick, "raw": bytes([0xB0 | ch, 32, 0])},
        {"tick": tick, "raw": bytes([0xC0 | ch, preset & 0x7F])},
    ]


def _midi_rpn_pitch_range(ch: int, semitones: int = 24, tick: int = 0) -> list[dict]:
    ch = ch & 0x0F
    return [
        {"tick": tick, "raw": bytes([0xB0 | ch, 101, 0])},
        {"tick": tick, "raw": bytes([0xB0 | ch, 100, 0])},
        {"tick": tick, "raw": bytes([0xB0 | ch, 6, max(1, min(48, semitones))])},
        {"tick": tick, "raw": bytes([0xB0 | ch, 38, 0])},
    ]


def _trim_silence_pcm16(samples: np.ndarray, threshold_ratio: float = 0.015, tail_samples: int = 512) -> np.ndarray:
    if len(samples) == 0:
        return samples
    max_val = int(np.max(np.abs(samples)))
    if max_val <= 12:
        return samples[:min(len(samples), 1024)]
    thresh = max(8, int(max_val * threshold_ratio))
    nz = np.where(np.abs(samples) > thresh)[0]
    if len(nz) == 0:
        return samples[:min(len(samples), 1024)]
    end = min(len(samples), int(nz[-1]) + tail_samples)
    start = max(0, int(nz[0]))
    # Zero-crossing snap at end
    seg = samples[start:end]
    if len(seg) > 32:
        tail = seg[-64:]
        crossings = np.where(np.diff(np.signbit(tail)))[0]
        if len(crossings):
            cut = len(seg) - 64 + int(crossings[-1]) + 1
            seg = seg[:max(16, cut)]
    return seg


def _finalize_pcm16(
    arr: np.ndarray,
    sample_rate: int,
    trim_silence: bool = False,
    hard_dur_sec: float | None = None,
    fade_out_from_sec: float | None = None,
    quantize_gba_8bit: bool = False,
    fade_in_sec: float | None = None,
) -> np.ndarray:
    """Shared PCM16 trim / fade-in / hard-duration fade-out / GBA 8-bit quantization pipeline."""
    if trim_silence and len(arr):
        max_val = int(np.max(np.abs(arr)))
        if max_val > 12:
            nz = np.where(np.abs(arr) > max(8, int(max_val * 0.015)))[0]
            if len(nz):
                arr = arr[max(0, int(nz[0])):]

    if fade_in_sec is not None and fade_in_sec > 0 and len(arr) > 1:
        fi_n = max(1, min(len(arr), int(round(float(fade_in_sec) * sample_rate))))
        env_in = np.linspace(0.0, 1.0, fi_n, dtype=np.float32)
        arr[:fi_n] = np.round(arr[:fi_n].astype(np.float32) * env_in).astype(np.int16)

    if hard_dur_sec is not None and hard_dur_sec > 0:
        max_n = max(16, int(round(float(hard_dur_sec) * sample_rate)))
        if fade_out_from_sec is not None:
            arr = arr[:max_n]
            f0 = max(0, min(len(arr) - 1, int(round(float(fade_out_from_sec) * sample_rate))))
            if len(arr) > f0 + 1:
                env = np.linspace(1.0, 0.0, len(arr) - f0, dtype=np.float32)
                arr[f0:] = np.round(arr[f0:].astype(np.float32) * env).astype(np.int16)
        elif len(arr) > max_n:
            arr = arr[:max_n]
            fo = min(len(arr) // 3, max(8, int(round(0.02 * sample_rate))))
            if len(arr) > fo > 1:
                env = np.linspace(1.0, 0.0, fo, dtype=np.float32)
                arr[-fo:] = np.round(arr[-fo:].astype(np.float32) * env).astype(np.int16)

    if trim_silence:
        arr = _trim_silence_pcm16(arr, tail_samples=int(sample_rate * 0.04))

    if quantize_gba_8bit and len(arr):
        arr = (arr // 256).astype(np.int16) * 256
    return arr


def render_midi_to_wav(
    sf2_path: str | Path,
    midi_bytes: bytes,
    out_wav_path: str | Path,
    sample_rate: int = 16384,
    gain: float = 1.5,
    trim_silence: bool = False,
    slice_start_sec: float | None = None,
    slice_dur_sec: float | None = None,
    quantize_gba_8bit: bool = False,
    fade_out_from_sec: float | None = None,
    hard_dur_sec: float | None = None,
    fade_in_sec: float | None = None,
) -> Path:
    """
    Render MIDI bytes through fluidsynth + ffmpeg to mono 16-bit WAV at sample_rate.
    Optionally extracts [slice_start_sec, slice_start_sec + slice_dur_sec] and/or
    applies GBA 8-bit quantization preview.
    """
    if not Path(FLUIDSYNTH_BIN).exists():
        raise RuntimeError(f"fluidsynth not found at {FLUIDSYNTH_BIN}")
    if not Path(FFMPEG_BIN).exists():
        raise RuntimeError(f"ffmpeg not found at {FFMPEG_BIN}")

    out_wav = Path(out_wav_path)
    out_wav.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        mid_f = td_p / "render.mid"
        raw_f = td_p / "fluid.wav"
        conv_f = td_p / "conv.wav"
        mid_f.write_bytes(midi_bytes)

        subprocess.run(
            [FLUIDSYNTH_BIN, "-n", "-i", "-g", str(gain), "-r", "44100", "-F", str(raw_f), str(sf2_path), str(mid_f)],
            capture_output=True,
            text=True,
            check=True,
        )

        cmd = [FFMPEG_BIN, "-y"]
        if slice_start_sec is not None:
            cmd += ["-ss", f"{max(0.0, float(slice_start_sec)):.6f}"]
        cmd += ["-i", str(raw_f)]
        if slice_dur_sec is not None:
            cmd += ["-t", f"{max(0.01, float(slice_dur_sec)):.6f}"]
        cmd += ["-ac", "1", "-ar", str(sample_rate), "-sample_fmt", "s16", str(conv_f)]
        subprocess.run(cmd, capture_output=True, text=True, check=True)

        with wave.open(str(conv_f), "rb") as w:
            frames = w.readframes(w.getnframes())
        arr = np.frombuffer(frames, dtype=np.int16).copy()
        arr = _finalize_pcm16(
            arr,
            sample_rate=sample_rate,
            trim_silence=trim_silence,
            hard_dur_sec=hard_dur_sec,
            fade_out_from_sec=fade_out_from_sec,
            fade_in_sec=fade_in_sec,
            quantize_gba_8bit=quantize_gba_8bit,
        )

        with wave.open(str(out_wav), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(sample_rate)
            w.writeframes(arr.tobytes())

    return out_wav


def render_sf2_single_note(
    sf2_path: str | Path,
    bank: int,
    preset: int,
    midi_note: int,
    cache_dir: str | Path,
    duration_sec: float = 1.2,
    velocity: int = 110,
    sample_rate: int = 44100,
    trim_silence: bool = True,
    quantize_8bit: bool = False,
    bend_segs: list[dict] | None = None,
    fade_out_from_sec: float | None = None,
    fade_in_sec: float | None = None,
) -> Path:
    """
    Render a single note (optionally with pitch/volume bend segments or smooth fade-in/fade-out) from SoundFont with caching.
    bend_segs: [{ t0: sec, t1: sec, fromSemi, toSemi, fromMul, toMul }]
    """
    sig_obj = f"{sf2_path}|{bank}|{preset}|{midi_note}|{duration_sec:.3f}|{velocity}|{sample_rate}|{int(trim_silence)}|{int(quantize_8bit)}|{bend_segs or ''}|{fade_out_from_sec or ''}|{fade_in_sec or ''}|v3"
    h = hashlib.sha1(sig_obj.encode("utf-8")).hexdigest()[:16]
    out_wav = Path(cache_dir) / f"sf2_{bank}_{preset}_{midi_note}_{sample_rate}_{h}.wav"
    if out_wav.exists():
        return out_wav

    ppq = 480
    bpm = 120.0
    ticks_per_sec = (bpm / 60.0) * ppq
    ch = 9 if bank >= 128 else 0
    evs = _midi_program_evs(ch, bank, preset, 0) + _midi_rpn_pitch_range(ch, 24, 0)
    evs.append({"tick": 0, "raw": bytes([0x90 | ch, midi_note & 0x7F, max(1, min(127, int(velocity)))])})

    if bend_segs:
        step_sec = 0.015  # 66 Hz smooth bend envelope in MIDI
        dur_s = max(0.05, float(duration_sec))
        t = 0.0
        while t <= dur_s + 1e-6:
            tk = int(round(t * ticks_per_sec))
            semi = 0.0
            vmul = 1.0
            for seg in bend_segs:
                if t >= seg["t1"]:
                    semi = seg["toSemi"]
                    vmul = seg["toMul"]
                elif t >= seg["t0"]:
                    frac = (t - seg["t0"]) / max(0.001, seg["t1"] - seg["t0"])
                    semi = seg["fromSemi"] + (seg["toSemi"] - seg["fromSemi"]) * frac
                    vmul = seg["fromMul"] + (seg["toMul"] - seg["fromMul"]) * frac
                    break
            pb = int(round(8192 + (semi / 24.0) * 8191))
            pb = max(0, min(16383, pb))
            evs.append({"tick": tk, "raw": bytes([0xE0 | ch, pb & 0x7F, (pb >> 7) & 0x7F])})
            cc7 = max(1, min(127, int(round(100 * vmul))))
            evs.append({"tick": tk, "raw": bytes([0xB0 | ch, 11, cc7])})
            t += step_sec

    off_tick = max(120, int(round(duration_sec * ticks_per_sec)))
    evs.append({"tick": off_tick, "raw": bytes([0x80 | ch, midi_note & 0x7F, 0])})
    midi_bytes = build_midi_bytes(bpm, evs, ppq=ppq)

    return render_midi_to_wav(
        sf2_path=sf2_path,
        midi_bytes=midi_bytes,
        out_wav_path=out_wav,
        sample_rate=sample_rate,
        gain=1.5,
        trim_silence=trim_silence,
        quantize_gba_8bit=quantize_8bit,
        fade_out_from_sec=fade_out_from_sec,
        fade_in_sec=fade_in_sec,
        hard_dur_sec=duration_sec,
    )


def convert_custom_sample_to_wav(src_bytes: bytes, orig_ext: str, out_wav: Path, target_sr: int = 44100) -> Path:
    """Decode any uploaded audio file through ffmpeg into mono s16 WAV."""
    if not Path(FFMPEG_BIN).exists():
        raise RuntimeError(f"ffmpeg not found at {FFMPEG_BIN}")
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    ext = orig_ext if orig_ext.startswith(".") else f".{orig_ext or 'wav'}"
    with tempfile.TemporaryDirectory() as td:
        tmp_in = Path(td) / f"upload{ext}"
        tmp_in.write_bytes(src_bytes)
        subprocess.run(
            [FFMPEG_BIN, "-y", "-i", str(tmp_in), "-ac", "1", "-ar", str(target_sr), "-sample_fmt", "s16", str(out_wav)],
            capture_output=True, text=True, check=True,
        )
    return out_wav


def _read_wav_pcm16_shifted(wav_path: str | Path, target_sr: int, root_note: int = 60, midi_note: int | None = None) -> np.ndarray:
    """Load custom WAV via ffmpeg resampled cleanly (with optional pitch shift from root_note -> midi_note)."""
    if not Path(FFMPEG_BIN).exists():
        raise RuntimeError(f"ffmpeg not found at {FFMPEG_BIN}")
    wp = Path(wav_path)
    with wave.open(str(wp), "rb") as w:
        src_sr = w.getframerate() or 44100
    rate = 1.0
    if midi_note is not None and midi_note != root_note:
        rate = 2.0 ** ((int(midi_note) - int(root_note)) / 12.0)
    with tempfile.TemporaryDirectory() as td:
        out_f = Path(td) / "shifted.wav"
        af = f"asetrate={src_sr * rate:.6f},aresample={int(target_sr)}" if abs(rate - 1.0) > 1e-4 else f"aresample={int(target_sr)}"
        subprocess.run(
            [FFMPEG_BIN, "-y", "-i", str(wp), "-ac", "1", "-af", af, "-sample_fmt", "s16", str(out_f)],
            capture_output=True, text=True, check=True,
        )
        with wave.open(str(out_f), "rb") as w:
            return np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).copy()


def _pcm16_to_wav_bytes(arr: np.ndarray, sr: int) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(int(sr))
        w.writeframes(arr.astype(np.int16).tobytes())
    return buf.getvalue()


def extract_custom_sample_wav(
    wav_path: str | Path,
    target_sr: int = 16384,
    root_note: int = 60,
    midi_note: int | None = None,
) -> tuple[bytes, dict]:
    """Return (wav_bytes, info_dict) for an uploaded custom WAV at target_sr."""
    wp = Path(wav_path)
    arr = _read_wav_pcm16_shifted(wp, target_sr=target_sr, root_note=root_note, midi_note=midi_note)
    n_smp = len(arr)
    le = (n_smp // 4) * 4
    return _pcm16_to_wav_bytes(arr, target_sr), {
        "name": wp.stem,
        "sampleRate": int(target_sr),
        "lengthSamples": int(n_smp),
        "origPitch": int(midi_note) if midi_note is not None else int(root_note),
        "loopStart": 0,
        "loopEnd": int(le),
    }


def shift_wav_file_pcm16(
    wav_path: str | Path,
    target_sr: int = 16384,
    root_note: int = 60,
    midi_note: int = 60,
) -> tuple[bytes, dict]:
    """Pitch-shift an arbitrary mono/stereo WAV file from root_note to midi_note at target_sr."""
    return extract_custom_sample_wav(wav_path, target_sr=target_sr, root_note=root_note, midi_note=midi_note)


def render_custom_sample_note(
    wav_path: str | Path,
    root_note: int,
    midi_note: int,
    cache_dir: str | Path,
    duration_sec: float = 1.2,
    velocity: int = 110,
    sample_rate: int = 44100,
    trim_silence: bool = False,
    quantize_8bit: bool = False,
    bend_segs: list[dict] | None = None,
    fade_out_from_sec: float | None = None,
    fade_in_sec: float | None = None,
) -> Path:
    """Render one pitch-shifted/shaped note from an uploaded custom WAV with caching."""
    wp = Path(wav_path)
    mt = int(wp.stat().st_mtime) if wp.exists() else 0
    sig_obj = f"custom|{wp}|{mt}|{root_note}|{midi_note}|{duration_sec:.3f}|{velocity}|{sample_rate}|{int(trim_silence)}|{int(quantize_8bit)}|{bend_segs or ''}|{fade_out_from_sec or ''}|{fade_in_sec or ''}|v1"
    h = hashlib.sha1(sig_obj.encode("utf-8")).hexdigest()[:16]
    out_wav = Path(cache_dir) / f"cust_{midi_note}_{sample_rate}_{h}.wav"
    if out_wav.exists():
        return out_wav

    arr = _read_wav_pcm16_shifted(wp, target_sr=sample_rate, root_note=root_note, midi_note=midi_note)
    vel_mul = max(0.05, min(1.2, float(velocity) / 110.0))
    if abs(vel_mul - 1.0) > 0.02 and len(arr):
        arr = np.clip(np.round(arr.astype(np.float32) * vel_mul), -32768.0, 32767.0).astype(np.int16)

    if bend_segs and len(arr):
        # Apply time-varying pitch/volume bend curve in mono PCM
        t_arr = np.arange(len(arr), dtype=np.float32) / float(sample_rate)
        gains = np.ones(len(arr), dtype=np.float32)
        src_pos = np.zeros(len(arr), dtype=np.float32)
        dt_acc = 0.0
        for i in range(len(arr)):
            ti = float(t_arr[i])
            semi = 0.0
            vmul = 1.0
            for seg in bend_segs:
                if ti >= seg["t1"]:
                    semi = float(seg.get("toSemi", 0.0))
                    vmul = float(seg.get("toMul", 1.0))
                elif ti >= seg["t0"]:
                    frac = (ti - seg["t0"]) / max(0.001, seg["t1"] - seg["t0"])
                    semi = float(seg.get("fromSemi", 0.0)) + (float(seg.get("toSemi", 0.0)) - float(seg.get("fromSemi", 0.0))) * frac
                    vmul = float(seg.get("fromMul", 1.0)) + (float(seg.get("toMul", 1.0)) - float(seg.get("fromMul", 1.0))) * frac
                    break
            dt_acc += 2.0 ** (semi / 12.0)
            src_pos[i] = dt_acc - 1.0
            gains[i] = vmul
        idx = np.clip(src_pos, 0.0, max(0, len(arr) - 1))
        warped = np.interp(idx, np.arange(len(arr), dtype=np.float32), arr.astype(np.float32)) * gains
        arr = np.clip(np.round(warped), -32768.0, 32767.0).astype(np.int16)

    arr = _finalize_pcm16(
        arr,
        sample_rate=sample_rate,
        trim_silence=trim_silence,
        hard_dur_sec=duration_sec,
        fade_out_from_sec=fade_out_from_sec,
        fade_in_sec=fade_in_sec,
        quantize_gba_8bit=quantize_8bit,
    )
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    out_wav.write_bytes(_pcm16_to_wav_bytes(arr, sample_rate))
    return out_wav
