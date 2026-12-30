"""Парсер, генератор и справочники для вкладки «Зоны и NPC».

Работает с файлами:
  - project/src/missions/ambient_npcs.cpp (расписания, зоны, фоновые маршруты, фоновые NPC)
  - project/src/missions/mission_objects.h (каталог пресетов NPC + миссионные NPC по миссиям)
  - project/src/missions/mission_order.cpp (названия и порядок миссий)
  - project/src/missions/routes.cpp (существующие маршруты allRoutes[])
  - project/src/npc/npc_sheet_meta.cpp (листы персонажей chr_spr_* и ходьба)
  - project/src/social/persons.cpp и groups.cpp (имена и наличие соц. профиля)
"""
import os
import re
import xml.etree.ElementTree as ET

import dlgcore
import grcore
import mocore

LEVEL_DEFS = [
    {"level": 0,  "code": "map-01",         "title": "00 — Пригород (улица)",     "tmx": "map-01.tmx"},
    {"level": 1,  "code": "map-02",         "title": "01 — Дорога (02)",          "tmx": "map-02.tmx"},
    {"level": 2,  "code": "map-03",         "title": "02 — Уровень 03",           "tmx": "map-03.tmx"},
    {"level": 3,  "code": "map-04",         "title": "03 — Уровень 04",           "tmx": "map-04.tmx"},
    {"level": 4,  "code": "map-05",         "title": "04 — Школа",                "tmx": "map-05.tmx"},
    {"level": 5,  "code": "map-town",       "title": "05 — Город (площадь)",      "tmx": "map-town.tmx"},
    {"level": 7,  "code": "map-home",       "title": "07 — Дом (комната Вики)",   "tmx": "map-home.tmx"},
    {"level": 8,  "code": "map-livingroom", "title": "08 — Дом (гостиная)",       "tmx": "map-livingroom.tmx"},
    {"level": 9,  "code": "map-demo",       "title": "09 — Демо",                 "tmx": "map-demo.tmx"},
    {"level": 10, "code": "map-abandon",    "title": "10 — Заброшка",             "tmx": "map-abandon.tmx"},
    {"level": 14, "code": "map-parking",    "title": "14 — Парковка (листовки)",  "tmx": "map-parking.tmx"},
    {"level": 15, "code": "map-class",      "title": "15 — Класс",                "tmx": "map-class.tmx"},
    {"level": 16, "code": "map-town-fun",   "title": "16 — Квартал развлечений",  "tmx": "map-town-fun.tmx"},
    {"level": 17, "code": "map-101",        "title": "17 — Клуб 101",             "tmx": "map-101.tmx"},
    {"level": 18, "code": "map-donuts",     "title": "18 — Кафе Doughnut Brew",   "tmx": "map-donuts.tmx"},
    {"level": 19, "code": "map-bugor",      "title": "19 — Бугор",                "tmx": "map-bugor.tmx"},
    {"level": 21, "code": "map-downhill",   "title": "21 — Downhill",             "tmx": "map-downhill.tmx"},
    {"level": 22, "code": "map-forest",     "title": "22 — Лес",                  "tmx": "map-forest.tmx"},
    {"level": 23, "code": "map-library",    "title": "23 — Библиотека",           "tmx": "map-library.tmx"},
]

DEFAULT_WINDOWS = [
    {"fromMin": 360,  "tillMin": 720},
    {"fromMin": 720,  "tillMin": 1080},
    {"fromMin": 1080, "tillMin": 1320},
    {"fromMin": 1320, "tillMin": 360},
]


def _read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def _c_unescape(s):
    return s.replace('\\"', '"').replace('\\\\', '\\')


def _c_escape(s):
    return str(s).replace('\\', '\\\\').replace('"', '\\"')


def _strip_comments(text):
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    return re.sub(r"//[^\n]*", "", text)


def _between(text, tag):
    m = re.search(
        r"// --- AMBIENT %s START ---\r?\n(.*?)\r?\n// --- AMBIENT %s END ---" % (tag, tag),
        text, re.S,
    )
    if not m:
        raise ValueError("В ambient_npcs.cpp не найден блок %s" % tag)
    return m.group(1)


def _replace_block(text, tag, body):
    pat = r"(// --- AMBIENT %s START ---\r?\n).*?(\r?\n// --- AMBIENT %s END ---)" % (tag, tag)
    if not re.search(pat, text, re.S):
        raise ValueError("В ambient_npcs.cpp не найден блок %s" % tag)
    return re.sub(pat, lambda m: m.group(1) + body + m.group(2), text, count=1, flags=re.S)


def map_dims(project):
    """Размеры TMX-карт в пикселях {level: (W, H)}."""
    res_dir = os.path.join(project, "resources")
    dims = {}
    for ld in LEVEL_DEFS:
        p = os.path.join(res_dir, ld["tmx"])
        if os.path.isfile(p):
            try:
                root = ET.parse(p).getroot()
                dims[ld["level"]] = (int(root.attrib["width"]) * 8, int(root.attrib["height"]) * 8)
            except (ET.ParseError, KeyError, ValueError):
                pass
    return dims


# ------------------------------------------------------------------ парсинг ambient_npcs.cpp

def parse(cpp_text, mo_text=None):
    """Разобрать ambient_npcs.cpp (и опционально mission_objects.h) в модель редактора."""
    sched_txt = _strip_comments(_between(cpp_text, "SCHEDULES"))
    schedules = []
    for m in re.finditer(r"\{\s*\{((?:\s*\{[^}]+\}\s*,?\s*){4})\}\s*\}", sched_txt):
        wins = []
        for f, t in re.findall(r"\{\s*(-?\d+)\s*,\s*(-?\d+)\s*\}", m.group(1)):
            wins.append({"fromMin": int(f), "tillMin": int(t)})
        schedules.append(wins)
    while len(schedules) < 24:
        schedules.append([dict(w) for w in DEFAULT_WINDOWS])

    zone_txt = _strip_comments(_between(cpp_text, "ZONES"))
    rect_m = re.search(r"ambientZoneRects\[\]\s*=\s*\{(.*?)\};", zone_txt, re.S)
    rects = []
    if rect_m:
        for a, b, c, d in re.findall(r"\{\s*(-?\d+)\s*,\s*(-?\d+)\s*,\s*(-?\d+)\s*,\s*(-?\d+)\s*\}", rect_m.group(1)):
            rects.append({"x0": int(a), "y0": int(b), "x1": int(c), "y1": int(d)})
    zones = []
    zdesc_m = re.search(r"ambientZones\[\]\s*=\s*\{(.*?)\};", zone_txt, re.S)
    if zdesc_m:
        for idx, (nm, lvl, off, cnt) in enumerate(re.findall(
                r'\{\s*"((?:[^"\\]|\\.)*)"\s*,\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*\}', zdesc_m.group(1))):
            off_i, cnt_i = int(off), int(cnt)
            zones.append({
                "id": idx,
                "name": _c_unescape(nm),
                "level": int(lvl),
                "rects": [dict(rects[k]) for k in range(off_i, min(len(rects), off_i + cnt_i))],
            })

    rt_raw = _between(cpp_text, "ROUTES")
    rt_arrays = {}
    for rm in re.finditer(r"(?://\s*routeName:\s*([^\r\n]*)\r?\n)?const\s+Route\s+(ambRoute_\w+)\[\]\s*=\s*\{(.*?)\};", rt_raw, re.S):
        rname = (rm.group(1) or "").strip()
        pts = [{"x": int(px), "y": int(py)}
               for px, py in re.findall(r"\{\s*(-?\d+)\s*,\s*(-?\d+)\s*\}", _strip_comments(rm.group(3)))]
        rt_arrays[rm.group(2)] = {"name": rname or rm.group(2), "points": pts}
    routes = []
    ptrs_m = re.search(r"ambientRoutes\[\]\s*=\s*\{(.*?)\};", _strip_comments(rt_raw), re.S)
    cnt_m = re.search(r"ambientRouteCount\s*=\s*(\d+)\s*;", _strip_comments(rt_raw))
    rt_count = int(cnt_m.group(1)) if cnt_m else 0
    if ptrs_m and rt_count > 0:
        names = [n.strip() for n in ptrs_m.group(1).split(",") if n.strip() and n.strip() != "nullptr"]
        for an in names[:rt_count]:
            arr = rt_arrays.get(an, {"name": an, "points": []})
            routes.append({"name": arr["name"], "points": arr["points"]})

    npc_txt = _strip_comments(_between(cpp_text, "NPCS"))
    ncnt_m = re.search(r"ambientNpcCount\s*=\s*(\d+)\s*;", npc_txt)
    npc_count = int(ncnt_m.group(1)) if ncnt_m else 0
    narr_m = re.search(r"ambientNpcsData\[\]\s*=\s*\{(.*?)\};", npc_txt, re.S)
    npcs = []
    if narr_m and npc_count > 0:
        entries = re.findall(r"\{([^{}]+)\}", narr_m.group(1))
        for ent in entries[:npc_count]:
            p = [v.strip() for v in ent.split(",")]
            if len(p) < 17:
                continue
            npcs.append({
                "level": int(p[0]),
                "x": int(p[1]),
                "y": int(p[2]),
                "turn": int(p[3]),
                "charID": int(p[4]),
                "gfxFrom": int(p[5]),
                "legsColor": int(p[6]),
                "subtype": int(p[7]),
                "num": int(p[8]),
                "state": int(p[9]),
                "dial": int(p[10]),
                "route": int(p[11]),
                "ambientRoute": int(p[12]),
                "portTo": int(p[13]),
                "speed": int(p[14]),
                "timeMask": int(p[15], 0),
                "keepAlways": p[16].lower() in ("true", "1"),
                "startWp": int(p[17]) if len(p) >= 18 else 0,
                "aboveFront": (p[18].lower() in ("true", "1")) if len(p) >= 19 else False,
            })

    res = {"schedules": schedules, "zones": zones, "routes": routes, "npcs": npcs}
    if mo_text is not None:
        res["missionNpcs"] = parse_mission_npcs(mo_text)
    return res


def _scan_mo_tokens(body):
    """Лексер строковых литералов и разделителей nullptr/0 с позициями в теле массива obj_XX."""
    tokens = []
    n = len(body)
    i = 0
    while i < n:
        c = body[i]
        if c in " \t\r\n,":
            i += 1
            continue
        if c == "/" and i + 1 < n and body[i + 1] == "/":
            nl = body.find("\n", i + 2)
            i = n if nl < 0 else nl + 1
            continue
        if c == "/" and i + 1 < n and body[i + 1] == "*":
            end = body.find("*/", i + 2)
            i = n if end < 0 else end + 2
            continue
        if c == '"':
            j = i + 1
            chars = []
            while j < n:
                ch = body[j]
                if ch == "\\" and j + 1 < n:
                    chars.append(body[j + 1])
                    j += 2
                elif ch == '"':
                    j += 1
                    break
                else:
                    chars.append(ch)
                    j += 1
            tokens.append(("str", "".join(chars), i, j))
            i = j
            continue
        if (body.startswith("nullptr", i)
                and (i == 0 or not (body[i - 1].isalnum() or body[i - 1] == "_"))
                and (i + 7 >= n or not (body[i + 7].isalnum() or body[i + 7] == "_"))):
            tokens.append(("sep", "nullptr", i, i + 7))
            i += 7
            continue
        if (c == "0"
                and (i == 0 or not (body[i - 1].isalnum() or body[i - 1] == "_"))
                and (i + 1 >= n or not (body[i + 1].isalnum() or body[i + 1] == "_"))):
            tokens.append(("sep", "0", i, i + 1))
            i += 1
            continue
        i += 1
    return tokens


def _parse_mission_objects_spans(mo_text):
    """Разобрать массивы obj_XX[] из mission_objects.h с точными спанами для безпотерьного патчинга."""
    out = []
    for m in re.finditer(r"const\s+char\s*\*\s*const\s+obj_(\d+)\s*\[\s*\]\s*=\s*\{(.*?)\};", mo_text, re.S):
        mid = int(m.group(1))
        body = m.group(2)
        tokens = _scan_mo_tokens(body)
        cur = []
        objs = []
        term_pos = len(body)
        term_indent = ""
        for kind, val, ts, te in tokens:
            if kind == "sep":
                if cur:
                    t0_s = cur[0][2]
                    ls = body.rfind("\n", 0, t0_s) + 1
                    prefix = body[ls:t0_s]
                    if prefix == "" or prefix.isspace():
                        obj_start = ls
                        indent = prefix
                    else:
                        obj_start = t0_s
                        indent = ""
                    end = te
                    while end < len(body) and body[end] in " \t":
                        end += 1
                    if end < len(body) and body[end] == ",":
                        end += 1
                    else:
                        end = te
                    del_end = end
                    if obj_start == ls:
                        tail = body[end:]
                        m_nl = re.match(r"[ \t]*\r?\n", tail)
                        if m_nl:
                            del_end = end + m_nl.end()
                    pairs = [(cur[k][1], cur[k + 1][1]) for k in range(0, len(cur) - 1, 2)]
                    kv = {}
                    for k, v in pairs:
                        kv.setdefault(k, v)
                    st = kv.get("spawnType") or kv.get("type") or ""
                    objs.append({
                        "objIdx": len(objs),
                        "start": obj_start,
                        "end": end,
                        "del_end": del_end,
                        "indent": indent,
                        "pairs": pairs,
                        "is_npc": (st == "npc"),
                    })
                    cur = []
                else:
                    tls = body.rfind("\n", 0, ts) + 1
                    tpfx = body[tls:ts]
                    if tpfx == "" or tpfx.isspace():
                        term_pos = tls
                        term_indent = tpfx
                    else:
                        term_pos = ts
                        term_indent = ""
            else:
                if val == "END":
                    break
                cur.append((kind, val, ts, te))
        out.append({
            "mid": mid,
            "body_start": m.start(2),
            "body_end": m.end(2),
            "body": body,
            "objects": objs,
            "term_pos": term_pos,
            "term_indent": term_indent,
        })
    return out


def parse_mission_npcs(mo_text):
    """Извлечь редактируемых миссионных NPC {mid_str: [{objIdx, props}]} из mission_objects.h."""
    out = {}
    for arr in _parse_mission_objects_spans(mo_text):
        npcs = []
        for o in arr["objects"]:
            if o["is_npc"]:
                npcs.append({
                    "objIdx": o["objIdx"],
                    "props": [{"k": k, "v": v} for k, v in o["pairs"]],
                })
        out[str(arr["mid"])] = npcs
    return out


def _format_mo_npc(props, indent=""):
    lines = ['%s"%s", "%s",' % (indent, _c_escape(p.get("k", "")), _c_escape(p.get("v", ""))) for p in props]
    lines.append("%snullptr," % indent)
    return "\n".join(lines)


def generate_mission_objects(mo_text, data):
    """Пропатчить mission_objects.h по missionNpcs, не трогая не-NPC объекты и неизменённых NPC."""
    mission_npcs = (data or {}).get("missionNpcs")
    if mission_npcs is None:
        return mo_text
    spans = _parse_mission_objects_spans(mo_text)
    if not spans:
        return mo_text

    out_chunks = []
    mo_cursor = 0
    for arr in spans:
        out_chunks.append(mo_text[mo_cursor:arr["body_start"]])
        mo_cursor = arr["body_end"]
        body = arr["body"]
        new_list = mission_npcs.get(str(arr["mid"]))
        if new_list is None:
            new_list = mission_npcs.get(arr["mid"])
        if new_list is None:
            out_chunks.append(body)
            continue

        by_idx = {}
        added = []
        for item in new_list:
            oi = item.get("objIdx")
            if oi is not None and int(oi) >= 0:
                by_idx[int(oi)] = item
            else:
                added.append(item)

        parts = []
        cursor = 0
        for o in arr["objects"]:
            if o["start"] > cursor:
                parts.append(body[cursor:o["start"]])
                cursor = o["start"]
            if not o["is_npc"]:
                parts.append(body[cursor:o["end"]])
                cursor = o["end"]
            elif o["objIdx"] not in by_idx:
                cursor = o["del_end"]
            else:
                props = by_idx[o["objIdx"]].get("props") or []
                new_pairs = [(str(p.get("k", "")), str(p.get("v", ""))) for p in props]
                if new_pairs == o["pairs"]:
                    parts.append(body[cursor:o["end"]])
                else:
                    parts.append(_format_mo_npc(props, o["indent"]))
                cursor = o["end"]

        term_pos = max(cursor, arr["term_pos"])
        if term_pos > cursor:
            parts.append(body[cursor:term_pos])
            cursor = term_pos

        if added:
            tail_so_far = parts[-1] if parts else ""
            if tail_so_far and not tail_so_far.endswith("\n"):
                parts.append("\n")
            for item in added:
                parts.append(_format_mo_npc(item.get("props") or [], arr["term_indent"]) + "\n")

        parts.append(body[cursor:])
        out_chunks.append("".join(parts))

    out_chunks.append(mo_text[mo_cursor:])
    return "".join(out_chunks)


# ------------------------------------------------------------------ генерация ambient_npcs.cpp

def generate(cpp_text, data):
    """Сформировать новый текст ambient_npcs.cpp с сохранением внешней обвязки файла."""
    schedules = data.get("schedules") or []
    zones = data.get("zones") or []
    routes = data.get("routes") or []
    npcs = data.get("npcs") or []

    # 1. Расписания (24 уровня × 4 окна)
    by_lvl_name = {ld["level"]: ld["code"] for ld in LEVEL_DEFS}
    s_lines = [
        "// По 4 окна на каждый уровень [0..23]: Утро, День, Вечер, Ночь (минуты от полуночи).",
        "const AmbientLevelSchedule ambientSchedules[ 24 ] = {",
    ]
    for lvl in range(24):
        wins = schedules[lvl] if lvl < len(schedules) else DEFAULT_WINDOWS
        wparts = []
        for si in range(4):
            w = wins[si] if si < len(wins) else DEFAULT_WINDOWS[si]
            fm = int(w.get("fromMin", -1))
            tm = int(w.get("tillMin", -1))
            wparts.append("{ %4d, %4d }" % (fm, tm))
        lbl = by_lvl_name.get(lvl, "unused-%02d" % lvl)
        s_lines.append("\t/* %2d %-14s */ { { %s } }," % (lvl, lbl, ", ".join(wparts)))
    s_lines.append("};")

    # 2. Зоны и прямоугольники
    rect_rows = []
    zone_rows = []
    for z in zones:
        name = _c_escape((z.get("name") or "Зона").strip() or "Зона")
        lvl = max(0, min(23, int(z.get("level", 0))))
        rlist = z.get("rects") or []
        off = len(rect_rows)
        for r in rlist:
            raw_x0, raw_x1 = sorted((int(r["x0"]), int(r["x1"])))
            raw_y0, raw_y1 = sorted((int(r["y0"]), int(r["y1"])))
            x0 = (raw_x0 // 8) * 8
            y0 = (raw_y0 // 8) * 8
            x1 = max(x0 + 8, ((raw_x1 + 7) // 8) * 8)
            y1 = max(y0 + 8, ((raw_y1 + 7) // 8) * 8)
            rect_rows.append((x0, y0, x1, y1, lvl, name))
        zone_rows.append((name, lvl, off, len(rlist)))

    z_lines = ["const AmbientZoneRect ambientZoneRects[] = {"]
    if rect_rows:
        for idx, (x0, y0, x1, y1, lvl, zname) in enumerate(rect_rows):
            z_lines.append("\t{ %4d, %4d, %4d, %4d }, // [%d] lvl %d: %s" % (x0, y0, x1, y1, idx, lvl, zname))
    else:
        z_lines.append("\t{ 0, 0, 0, 0 }")
    z_lines.append("};")
    z_lines.append("")
    z_lines.append("const AmbientZoneDesc ambientZones[] = {")
    if zone_rows:
        for name, lvl, off, cnt in zone_rows:
            z_lines.append('\t{ "%s", %d, %d, %d },' % (name, lvl, off, cnt))
        z_lines.append("};")
        z_lines.append("")
        z_lines.append("const int ambientZoneCount = (int)( sizeof( ambientZones ) / sizeof( ambientZones[ 0 ] ) );")
    else:
        z_lines.append('\t{ "", 255, 0, 0 }')
        z_lines.append("};")
        z_lines.append("")
        z_lines.append("const int ambientZoneCount = 0;")

    # 3. Фоновые маршруты (отдельный массив ambientRoutes[])
    r_lines = []
    if routes:
        for idx, rt in enumerate(routes):
            rname = (rt.get("name") or ("Маршрут %d" % idx)).replace("\n", " ").replace("\r", " ")
            pts = rt.get("points") or [{"x": 0, "y": 0}]
            r_lines.append("// routeName: %s" % rname)
            r_lines.append("const Route ambRoute_%d[] = {" % idx)
            for pt in pts:
                r_lines.append("\t{ %4d, %4d }," % (int(pt["x"]), int(pt["y"])))
            r_lines.append("};")
        r_lines.append("const Route * const ambientRoutes[] = {")
        for idx in range(len(routes)):
            r_lines.append("\tambRoute_%d," % idx)
        r_lines.append("};")
        r_lines.append("const int ambientRouteCounts[] = { %s };" % ", ".join(str(max(1, len(rt.get("points") or []))) for rt in routes))
        r_lines.append("const int ambientRouteCount = %d;" % len(routes))
    else:
        r_lines += [
            "const Route * const ambientRoutes[] = {",
            "\tnullptr",
            "};",
            "const int ambientRouteCounts[] = {",
            "\t0",
            "};",
            "const int ambientRouteCount = 0;",
        ]

    # 4. Фоновые NPC
    n_lines = ["const AmbientNpcDesc ambientNpcsData[] = {"]
    if npcs:
        for d in npcs:
            n_lines.append(
                "\t{ %2d, %4d, %4d, %d, %3d, %3d, %4d, %2d, %2d, %d, %2d, %3d, %d, %2d, %2d, 0x%02X, %s, %2d, %s }," % (
                    max(0, min(23, int(d.get("level", 0)))),
                    int(d.get("x", 0)),
                    int(d.get("y", 0)),
                    1 if int(d.get("turn", 0)) else 0,
                    int(d.get("charID", 0)),
                    int(d.get("gfxFrom", -1)),
                    int(d.get("legsColor", 0)),
                    int(d.get("subtype", 0)),
                    max(1, int(d.get("num", 1))),
                    int(d.get("state", 0)),
                    int(d.get("dial", -1)),
                    int(d.get("route", -1)),
                    1 if d.get("ambientRoute") else 0,
                    int(d.get("portTo", 0)),
                    max(1, int(d.get("speed", 10))),
                    int(d.get("timeMask", 0)) & 0x0F,
                    "true" if d.get("keepAlways") else "false",
                    max(0, int(d.get("startWp", 0))),
                    "true" if d.get("aboveFront") else "false",
                )
            )
    else:
        n_lines.append("\t{ 255, 0, 0, 0, 0, 0, 0, 0, 0, 0, -1, -1, 0, 0, 10, 0, false, 0, false }")
    n_lines.append("};")
    n_lines.append("const int ambientNpcCount = %d;" % len(npcs))

    out = _replace_block(cpp_text, "SCHEDULES", "\n".join(s_lines))
    out = _replace_block(out, "ZONES", "\n".join(z_lines))
    out = _replace_block(out, "ROUTES", "\n".join(r_lines))
    out = _replace_block(out, "NPCS", "\n".join(n_lines))
    return out


# ------------------------------------------------------------------ справочники проекта

def _parse_person_names(project):
    p = os.path.join(project, "src", "social", "persons.cpp")
    if not os.path.isfile(p):
        return []
    return dlgcore.parse_characters(_read(p))


def _parse_sheet_meta_ids(project):
    p = os.path.join(project, "src", "npc", "npc_sheet_meta.cpp")
    if not os.path.isfile(p):
        return set()
    txt = _strip_comments(_read(p))
    m = re.search(r"npcSheetMetaList\[\]\s*=\s*\{(.*?)\};", txt, re.S)
    if not m:
        return set()
    return {int(cid) for cid in re.findall(r"\{\s*(\d+)\s*,", m.group(1))}


def _parse_mission_objects(project):
    p = os.path.join(project, "src", "missions", "mission_objects.h")
    txt = _strip_comments(_read(p))
    arrs = re.findall(r"const\s+char\s*\*\s*const\s+obj_(\d+)\s*\[\s*\]\s*=\s*\{(.*?)\};", txt, re.S)
    out = []
    for m_str, body in arrs:
        mid = int(m_str)
        tokens = re.findall(r'"([^"]*)"|\b(nullptr|0)\b', body)
        cur = []
        objs = []
        for s, sep in tokens:
            if sep in ("nullptr", "0"):
                if cur:
                    kv = {cur[i]: cur[i + 1] for i in range(0, len(cur) - 1, 2)}
                    objs.append(kv)
                    cur = []
            else:
                if s == "END":
                    break
                cur.append(s)
        out.append((mid, objs))
    return out


def load_reference(project):
    """Загрузить пресеты NPC, миссии, их NPC на уровнях и маршруты allRoutes[]."""
    dims = map_dims(project)
    names = _parse_person_names(project)
    sheet_meta_ids = _parse_sheet_meta_ids(project)

    # Группы для проверки наличия соц. профиля (G_NONE => без профиля)
    grp_members = []
    gh = os.path.join(project, "src", "social", "groups.h")
    gc = os.path.join(project, "src", "social", "groups.cpp")
    if os.path.isfile(gh) and os.path.isfile(gc):
        grp_members = grcore.parse(_read(gh), _read(gc)).get("members") or []

    def has_profile(cid):
        if cid <= 0 or cid >= len(names):
            return False
        if cid < len(grp_members) and int(grp_members[cid]) == 0:
            return False
        return True

    # Порядок и названия миссий (src/missions/mission_order.cpp)
    mo_txt = _read(os.path.join(project, "src", "missions", "mission_order.cpp"))
    mo_entries = mocore.parse(mo_txt).get("order", []) if hasattr(mocore, "parse") else []
    m_titles = {}
    for entry in mo_entries:
        note = (entry.get("note") or "").strip()
        if note:
            m_titles.setdefault(int(entry["id"]), note)

    presets_map = {}
    missions = {}
    for mid, objs in _parse_mission_objects(project):
        m_npcs = []
        for kv in objs:
            st = kv.get("spawnType") or kv.get("type") or ""
            if st not in ("npc", "skater"):
                continue
            lvl = int(float(kv.get("level", -1)))
            x = int(float(kv.get("x", 0)))
            y = int(float(kv.get("y", 0)))
            cid = int(float(kv.get("charID", 0)))
            gf = int(float(kv.get("gfxFrom", -1)))
            lc = int(float(kv.get("legsColor", 0)))
            sub = int(float(kv.get("subtype", 0)))
            num = max(1, int(float(kv.get("num", 1))))
            state = int(float(kv.get("state", 0)))
            turn = 1 if int(float(kv.get("turn", 0))) else 0
            nm_obj = (kv.get("NAME") or "").strip()

            mw, mh = dims.get(lvl, (99999, 99999))
            visible = (lc != 1) and (0 <= x < mw) and (0 <= y < mh)
            if lvl >= 0:
                p_name = names[cid] if 0 < cid < len(names) else (nm_obj or ("NPC #%d" % cid))
                m_npcs.append({
                    "level": lvl, "x": x, "y": y, "charID": cid,
                    "gfxFrom": gf, "legsColor": lc, "subtype": sub, "num": num,
                    "state": state, "turn": turn, "visible": visible, "name": p_name,
                    "isSkater": (st == "skater"),
                })

            if lc == 1:
                continue
            pk = (cid, gf, lc, sub, num)
            entry = presets_map.setdefault(pk, {
                "key": "%d:%d:%d:%d:%d" % pk,
                "charID": cid, "gfxFrom": gf, "legsColor": lc, "subtype": sub, "num": num,
                "states": set(), "objNames": set(), "count": 0,
            })
            entry["states"].add(state)
            if nm_obj and nm_obj.lower() not in ("spawner", "doorroom"):
                entry["objNames"].add(nm_obj)
            entry["count"] += 1

        missions[mid] = {"id": mid, "title": "Миссия %02d" % mid, "npcs": m_npcs}

    # Добавляем заголовки миссий из dialogue comments в dialogues.cpp, если есть,
    # иначе берём комментарий из mission_order.cpp
    dlg_p = os.path.join(project, "src", "missions", "dialogues.cpp")
    if os.path.isfile(dlg_p):
        for mm in re.finditer(r"const\s+Dialogues\*\s+d(\d+)\[.*?//\s*(.*)", _read(dlg_p)):
            mid = int(mm.group(1))
            if mid in missions and mm.group(2).strip():
                missions[mid]["title"] = "%02d — %s" % (mid, mm.group(2).strip())
    for mid, note in m_titles.items():
        if mid in missions and missions[mid]["title"] == "Миссия %02d" % mid:
            missions[mid]["title"] = "%02d — %s" % (mid, note)

    # Гарантируем базовый пресет для персонажей из npcSheetMetaList, даже если их комбинация (gfxFrom=cid, lc=0) ещё не встречалась
    for cid in sorted(sheet_meta_ids):
        pk = (cid, cid, 0, 0, 8)
        if not any(k[0] == cid and k[1] in (cid, 0) and k[2] == 0 for k in presets_map):
            presets_map[pk] = {
                "key": "%d:%d:%d:%d:%d" % pk,
                "charID": cid, "gfxFrom": cid, "legsColor": 0, "subtype": 0, "num": 8,
                "states": {0, 3}, "objNames": set(), "count": 0,
            }

    presets = []
    for pk, e in sorted(presets_map.items(), key=lambda it: (it[0][0] == 0, it[0][0], it[0][1], it[0][2], it[0][3])):
        cid, gf, lc, sub, num = pk
        person_name = names[cid] if 0 < cid < len(names) else ""
        alias = ", ".join(sorted(e["objNames"])[:2])
        if person_name and alias and alias != person_name:
            label = "%s (%s)" % (person_name, alias)
        elif person_name:
            label = person_name
        elif alias:
            label = alias
        else:
            label = "NPC cid=%d" % cid
        can_walk = (3 in e["states"]) or (cid in sheet_meta_ids and lc == 0)
        prof = has_profile(cid)
        presets.append({
            "key": e["key"],
            "label": label,
            "charID": cid,
            "gfxFrom": gf,
            "legsColor": lc,
            "subtype": sub,
            "num": num,
            "canWalk": can_walk,
            "hasProfile": prof,
            "walkNote": "" if can_walk else "Нет анимации ходьбы (статичная поза/общий лист)",
            "profileNote": "" if prof else "Нет соц. профиля (взаимодействия отключены)",
            "count": e["count"],
        })

    # Существующие маршруты allRoutes[] из routes.cpp
    legacy_routes = _parse_legacy_routes(project)

    levels = []
    for ld in LEVEL_DEFS:
        w, h = dims.get(ld["level"], (0, 0))
        levels.append(dict(ld, w=w, h=h))

    ordered_ids = []
    seen_mids = set()
    for pos, entry in enumerate(mo_entries):
        mid = entry["id"]
        if mid in missions and mid not in seen_mids:
            seen_mids.add(mid)
            missions[mid]["orderPos"] = len(ordered_ids)
            ordered_ids.append(mid)
    for k in sorted(missions):
        if k not in seen_mids:
            missions[k]["orderPos"] = -1
            ordered_ids.append(k)

    return {
        "levels": levels,
        "presets": presets,
        "missions": [missions[k] for k in ordered_ids],
        "legacyRoutes": legacy_routes,
    }


def _parse_legacy_routes(project):
    p = os.path.join(project, "src", "missions", "routes.cpp")
    if not os.path.isfile(p):
        return []
    txt = _read(p)
    arr_map = {}
    for m in re.finditer(r"const\s+Route\s+(route\w+)\s*\[\s*\]\s*=\s*\{\s*(?://\s*([^\r\n]*))?(.*?)\};", txt, re.S):
        comment = (m.group(2) or "").strip()
        pts = [{"x": int(px), "y": int(py)}
               for px, py in re.findall(r"\{\s*(-?\d+)\s*,\s*(-?\d+)\s*\}", _strip_comments(m.group(3)))]
        arr_map[m.group(1)] = {"comment": comment, "points": pts}
    all_m = re.search(r"allRoutes\s*\[\s*\d*\s*\]\s*=\s*\{(.*?)\};", _strip_comments(txt), re.S)
    if not all_m:
        return []
    out = []
    for idx, sym in enumerate(re.findall(r"\b(route\w+)\b", all_m.group(1))):
        info = arr_map.get(sym, {"comment": sym, "points": []})
        raw = info["points"]
        walk_pts = [{"x": pt["x"], "y": pt["y"], "wp": i}
                    for i, pt in enumerate(raw) if pt["x"] >= 0 and pt["y"] >= 0]
        out.append({
            "idx": idx,
            "symbol": sym,
            "name": "[%d] %s" % (idx, info["comment"] or sym),
            "points": walk_pts,
            "portTo": len(raw),
        })
    return out
