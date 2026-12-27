"""Вкладка «Свет»: project/src/gfx/light_profiles.cpp и таблицы улицы/леса/библиотеки в src/gfx/time_weather_manager.cpp.

Модель:
  {"profiles": [{"id": "room", "title": "...", "cloudSunCut": 70, "cloudDesat": 35,
                 "keys": [{"min": 0, "r": 28, "g": 13, "b": 4, "amt": 34, "sun": 0, "sky": 0, "note": "ночь"}]}],
   "levels":   [{"level": 4, "profile": "room", "note": "школа"}],   # profile None -> без окон
   "street":   {"atm": [...13], "atmCloudy": [...13], "stormAtm": [...13], "stormAtmCloudy": [...13]},
   "witch":    {"gradMax": 46, "atm": [...13], "sh": [...13], "hi": [...13]},
   "library":  [{"wr": 12, "wg": 31, "wb": 29, "ws": 5, "shR": 4, "shG": 15, "shB": 16,
                 "hiR": 18, "hiG": 31, "hiB": 30, "gradMax": 50, "note": "..."}, ...]}

light_profiles.cpp генерируется целиком; в time_weather_manager.cpp обновляются только
конкретные массивы/константы (остальной код не трогается).
"""
import re

KEY_FIELDS = ('min', 'r', 'g', 'b', 'amt', 'sun', 'sky')
LIMITS = {'min': (0, 1440), 'r': (0, 31), 'g': (0, 31), 'b': (0, 31),
          'amt': (0, 100), 'sun': (0, 100), 'sky': (0, 100),
          'cloudSunCut': (0, 100), 'cloudDesat': (0, 100)}
TW_LIMITS = {'rgb': (-31, 63), 'rgb5': (0, 31), 's': (1, 100), 'c': (-31, 100), 'gradMax': (0, 128)}
ID_RE = re.compile(r'^[a-z_][a-z0-9_]*$')
MAX_KEYS = 24

STREET_TABLES = ('atm', 'atmCloudy', 'stormAtm', 'stormAtmCloudy')
WITCH_TABLES = (('atm', 'witchAtm'), ('sh', 'witchSh'), ('hi', 'witchHi'))
LIB_FIELDS = ('wr', 'wg', 'wb', 'ws', 'shR', 'shG', 'shB', 'hiR', 'hiG', 'hiB', 'gradMax')

HEAD = """// light_profiles.cpp — свет в помещениях и транспорте по времени суток.
// Файл ведёт редактор диалогов (вкладка «Свет»): он перезаписывает его целиком.
// Править руками можно, но держите формат — редактор читает его обратно.
// Что значат поля — light_profiles.h.
#include "light_profiles.h"
"""


def _num(s):
    return int(s.strip())


def _table_re(name):
    return re.compile(r'(static\s+const\s+int\s+' + re.escape(name) + r'\s*\[\s*13\s*\]\s*\[\s*5\s*\]\s*=\s*\{\n)(.*?)(\n[ \t]*\};)', re.S)


LIB_RE = re.compile(r'(static\s+const\s+LibPollenTint\s+libPollen\s*\[\s*2\s*\]\s*=\s*\{\n)(.*?)(\n[ \t]*\};)', re.S)
WITCH_GRAD_RE = re.compile(r'(static\s+const\s+int\s+witchGradMax\s*=\s*)(-?\d+)(\s*;[^\n]*)')


def _parse_13x5(text, name):
    m = _table_re(name).search(text)
    if not m:
        return None
    rows = []
    for line in m.group(2).split('\n'):
        k = re.match(r'\s*\{([^}]*)\}\s*,?\s*(?://\s?(.*))?$', line)
        if not k:
            continue
        vals = [_num(x) for x in k.group(1).split(',')]
        if len(vals) != 5:
            continue
        rows.append({"r": vals[0], "g": vals[1], "b": vals[2], "s": vals[3], "c": vals[4],
                     "note": (k.group(2) or '').strip()})
    return rows if len(rows) == 13 else None


def _parse_tw(tw_text):
    if not tw_text:
        return {}
    street = {}
    for name in STREET_TABLES:
        rows = _parse_13x5(tw_text, name)
        if rows is not None:
            street[name] = rows
    witch = {}
    gm = WITCH_GRAD_RE.search(tw_text)
    if gm:
        witch["gradMax"] = int(gm.group(2))
    for key, cname in WITCH_TABLES:
        rows = _parse_13x5(tw_text, cname)
        if rows is not None:
            witch[key] = rows
    library = []
    lm = LIB_RE.search(tw_text)
    if lm:
        for line in lm.group(2).split('\n'):
            k = re.match(r'\s*\{([^}]*)\}\s*,?\s*(?://\s?(.*))?$', line)
            if not k:
                continue
            vals = [_num(x) for x in k.group(1).split(',')]
            if len(vals) != len(LIB_FIELDS):
                continue
            item = dict(zip(LIB_FIELDS, vals))
            item['note'] = (k.group(2) or '').strip()
            library.append(item)
    out = {}
    if len(street) == len(STREET_TABLES):
        out["street"] = street
    if "gradMax" in witch and all(k in witch for k, _ in WITCH_TABLES):
        out["witch"] = witch
    if len(library) == 2:
        out["library"] = library
    return out


def parse(text, tw_text=None):
    profiles = []
    for m in re.finditer(r'// ---- profile (\w+): ([^\n]*)\n'
                         r'// cloudSunCut (\d+) cloudDesat (\d+)\n'
                         r'static const LightKey lk_\w+\[\] = \{\n(.*?)\n\};', text, re.S):
        keys = []
        for line in m.group(5).split('\n'):
            k = re.match(r'\s*\{([^}]*)\},?\s*(?://\s?(.*))?$', line)
            if not k:
                continue
            vals = [_num(x) for x in k.group(1).split(',')]
            if len(vals) != len(KEY_FIELDS):
                continue
            key = dict(zip(KEY_FIELDS, vals))
            key['note'] = (k.group(2) or '').strip()
            keys.append(key)
        profiles.append({"id": m.group(1), "title": m.group(2).strip(),
                         "cloudSunCut": int(m.group(3)), "cloudDesat": int(m.group(4)), "keys": keys})
    ids = [p["id"] for p in profiles]
    levels = []
    lm = re.search(r'const LightLevel lightLevels\[\] = \{\n(.*?)\n\};', text, re.S)
    for line in (lm.group(1).split('\n') if lm else []):
        k = re.match(r'\s*\{\s*(-?\d+)\s*,\s*(-?\d+)\s*\},?\s*(?://\s?(.*))?$', line)
        if k:
            pi = int(k.group(2))
            levels.append({"level": int(k.group(1)), "profile": ids[pi] if 0 <= pi < len(ids) else None,
                           "note": (k.group(3) or '').strip()})
    model = {"profiles": profiles, "levels": levels}
    model.update(_parse_tw(tw_text))
    return model


def _chk(errs, label, val, lim_key):
    lo, hi = TW_LIMITS[lim_key]
    if not isinstance(val, int) or isinstance(val, bool) or not lo <= val <= hi:
        errs.append('%s=%r вне %d..%d' % (label, val, lo, hi))


def validate(model):
    errs = []
    ids = [p.get('id') for p in model.get('profiles', [])]
    if not ids:
        errs.append('нужен хотя бы один профиль')
    if len(set(ids)) != len(ids):
        errs.append('id профилей повторяются')
    for p in model.get('profiles', []):
        pid = p.get('id') or '?'
        if not ID_RE.match(p.get('id') or ''):
            errs.append('%s: id — латиница/цифры/_ с маленькой буквы' % pid)
        for f in ('cloudSunCut', 'cloudDesat'):
            lo, hi = LIMITS[f]
            if not lo <= int(p.get(f, -1)) <= hi:
                errs.append('%s: %s вне %d..%d' % (pid, f, lo, hi))
        keys = p.get('keys') or []
        if not 2 <= len(keys) <= MAX_KEYS:
            errs.append('%s: точек должно быть 2..%d' % (pid, MAX_KEYS))
            continue
        if keys[0]['min'] != 0 or keys[-1]['min'] != 1440:
            errs.append('%s: первая точка — 00:00, последняя — 24:00' % pid)
        for a, b in zip(keys, keys[1:]):
            if b['min'] < a['min']:
                errs.append('%s: точки не по порядку времени' % pid)
                break
        for k in keys:
            for f in KEY_FIELDS:
                lo, hi = LIMITS[f]
                if not lo <= int(k.get(f, -1)) <= hi:
                    errs.append('%s: %s=%s вне %d..%d' % (pid, f, k.get(f), lo, hi))
    seen = set()
    for lv in model.get('levels', []):
        n = lv.get('level')
        if not isinstance(n, int) or not 0 <= n <= 127:
            errs.append('уровень %r: номер 0..127' % n)
        if n in seen:
            errs.append('уровень %s указан дважды' % n)
        seen.add(n)
        if lv.get('profile') is not None and lv['profile'] not in ids:
            errs.append('уровень %s: нет профиля %s' % (n, lv['profile']))

    street = model.get('street')
    if street is not None:
        for name in STREET_TABLES:
            rows = street.get(name) or []
            if len(rows) != 13:
                errs.append('улица %s: нужно 13 строк (0..24 ч)' % name)
                continue
            for idx, row in enumerate(rows):
                pfx = '%s[%02d:00]' % (name, idx * 2)
                for ch in ('r', 'g', 'b'):
                    _chk(errs, pfx + '.' + ch, row.get(ch), 'rgb')
                _chk(errs, pfx + '.s', row.get('s'), 's')
                _chk(errs, pfx + '.c', row.get('c'), 'c')

    witch = model.get('witch')
    if witch is not None:
        _chk(errs, 'лес.gradMax', witch.get('gradMax'), 'gradMax')
        for key, cname in WITCH_TABLES:
            rows = witch.get(key) or []
            if len(rows) != 13:
                errs.append('лес %s: нужно 13 строк (0..24 ч)' % cname)
                continue
            for idx, row in enumerate(rows):
                pfx = 'лес %s[%02d:00]' % (cname, idx * 2)
                for ch in ('r', 'g', 'b'):
                    _chk(errs, pfx + '.' + ch, row.get(ch), 'rgb5')
                if key == 'atm':
                    _chk(errs, pfx + '.s', row.get('s'), 's')

    library = model.get('library')
    if library is not None:
        if len(library) != 2:
            errs.append('библиотека: нужно 2 режима')
        for idx, item in enumerate(library):
            pfx = 'библиотека[%d]' % idx
            for ch in ('wr', 'wg', 'wb', 'shR', 'shG', 'shB', 'hiR', 'hiG', 'hiB'):
                _chk(errs, pfx + '.' + ch, item.get(ch), 'rgb5')
            _chk(errs, pfx + '.ws', item.get('ws'), 's')
            _chk(errs, pfx + '.gradMax', item.get('gradMax'), 'gradMax')

    return errs


def _comment(s):
    s = (s or '').replace('\n', ' ').replace('*/', '').strip()
    return ('   // ' + s) if s else ''


def generate(model):
    out = [HEAD]
    ids = [p['id'] for p in model['profiles']]
    for p in model['profiles']:
        out.append('// ---- profile %s: %s' % (p['id'], (p.get('title') or '').replace('\n', ' ').strip()))
        out.append('// cloudSunCut %d cloudDesat %d' % (int(p['cloudSunCut']), int(p['cloudDesat'])))
        out.append('static const LightKey lk_%s[] = {' % p['id'])
        out.append('\t//  мин    R   G   B  сила солн небо')
        for k in p['keys']:
            vals = ' %4d, %3d, %3d, %3d, %3d, %3d, %3d ' % tuple(int(k[f]) for f in KEY_FIELDS)
            note = (k.get('note') or '').strip()
            out.append('\t{%s},%s' % (vals, _comment(note)))
        out.append('};')
        out.append('')
    out.append('const LightProfile lightProfiles[] = {')
    for p in model['profiles']:
        out.append('\t{ lk_%s, %d, %d, %d },%s' % (p['id'], len(p['keys']), int(p['cloudSunCut']), int(p['cloudDesat']),
                                                _comment(p.get('title'))))
    out.append('};')
    out.append('const int lightProfileCount = %d;' % len(ids))
    out.append('')
    out.append('// Уровень -> профиль (индекс в lightProfiles; -1 — без окон: родная палитра).')
    out.append('// Уровней, которых здесь нет, свет не касается — это улица.')
    out.append('const LightLevel lightLevels[] = {')
    for lv in sorted(model['levels'], key=lambda x: x['level']):
        pi = ids.index(lv['profile']) if lv.get('profile') in ids else -1
        out.append('\t{ %2d, %2d },%s' % (lv['level'], pi, _comment(lv.get('note'))))
    out.append('};')
    out.append('const int lightLevelCount = %d;' % len(model['levels']))
    return '\n'.join(out) + '\n'


def _row_eq(a, b, fields):
    return len(a) == len(b) and all(
        all(int(x.get(f, 0)) == int(y.get(f, 0)) for f in fields) and (x.get('note') or '') == (y.get('note') or '')
        for x, y in zip(a, b))


def _replace_13x5(text, name, rows):
    rx = _table_re(name)
    m = rx.search(text)
    if not m:
        raise ValueError('time_weather_manager.cpp: не найдена таблица %s' % name)
    indent = re.match(r'^([ \t]*)', m.group(2)).group(1) or '\t'
    lines = []
    for idx, r in enumerate(rows):
        comma = ',' if idx < len(rows) - 1 else ''
        vals = '%3d, %3d, %3d, %2d, %3d' % (int(r['r']), int(r['g']), int(r['b']), int(r['s']), int(r['c']))
        note = (r.get('note') or '').replace('\n', ' ').replace('*/', '').strip()
        lines.append('%s{%s}%s%s' % (indent, vals, comma, (' // ' + note) if note else ''))
    body = '\n'.join(lines)
    return rx.sub(lambda mm: mm.group(1) + body + mm.group(3), text, count=1)


def generate_tw(old_tw_text, model):
    text = old_tw_text
    cur = _parse_tw(old_tw_text)

    street = model.get('street')
    if street and cur.get('street'):
        for name in STREET_TABLES:
            if not _row_eq(street[name], cur['street'][name], ('r', 'g', 'b', 's', 'c')):
                text = _replace_13x5(text, name, street[name])

    witch = model.get('witch')
    if witch and cur.get('witch'):
        if int(witch['gradMax']) != int(cur['witch']['gradMax']):
            if not WITCH_GRAD_RE.search(text):
                raise ValueError('time_weather_manager.cpp: не найден witchGradMax')
            text = WITCH_GRAD_RE.sub(lambda m: m.group(1) + str(int(witch['gradMax'])) + m.group(3), text, count=1)
        for key, cname in WITCH_TABLES:
            if not _row_eq(witch[key], cur['witch'][key], ('r', 'g', 'b', 's', 'c')):
                text = _replace_13x5(text, cname, witch[key])

    library = model.get('library')
    if library and cur.get('library') and not _row_eq(library, cur['library'], LIB_FIELDS):
        lm = LIB_RE.search(text)
        if not lm:
            raise ValueError('time_weather_manager.cpp: не найдена таблица libPollen')
        indent = re.match(r'^([ \t]*)', lm.group(2)).group(1) or '\t'
        lines = []
        for item in library:
            vals = ' %2d, %2d, %2d, %2d,  %2d, %2d, %2d,  %2d, %2d, %2d, %2d ' % tuple(int(item[f]) for f in LIB_FIELDS)
            note = (item.get('note') or '').replace('\n', ' ').replace('*/', '').strip()
            lines.append('%s{%s},%s' % (indent, vals, _comment(note)))
        text = LIB_RE.sub(lambda m: m.group(1) + '\n'.join(lines) + m.group(3), text, count=1)

    return text


def generate_all(model, old_tw_text):
    return generate(model), generate_tw(old_tw_text, model)


def parse_sky(tw_src):
    """skyB / skyCloudy (25x4, BGR555) из time_weather_manager.cpp — для «неба в окнах» в превью."""
    out = {}
    for key, name in (('clear', 'skyB'), ('cloudy', 'skyCloudy')):
        m = re.search(r'\b%s\s*\[\s*25\s*\]\s*\[\s*4\s*\]\s*=\s*\{(.*?)\};' % name, tw_src, re.S)
        if not m:
            continue
        vals = [int(x, 16) for x in re.findall(r'0x[0-9A-Fa-f]+', re.sub(r'//[^\n]*', '', m.group(1)))]
        if len(vals) == 100:
            out[key] = [vals[i * 4:i * 4 + 4] for i in range(25)]
    return out
