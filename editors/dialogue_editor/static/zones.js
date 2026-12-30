// ============================================================ Вкладка «Зоны и NPC»
// Разметка зон карты, 4 интервалов суток, фоновых маршрутов, фоновых NPC (ambient_npcs.cpp)
// и миссионных NPC (mission_objects.h).

const ZN_SLOTS = [
  { bit: 1, name: 'Утро',  short: 'У', color: '#f3c96b' },
  { bit: 2, name: 'День',  short: 'Д', color: '#78d478' },
  { bit: 4, name: 'Вечер', short: 'В', color: '#f08b5a' },
  { bit: 8, name: 'Ночь',  short: 'Н', color: '#6b9ef5' },
];

const ZN = {
  state: null,
  model: null,
  ref: null,
  origJson: '',
  hash: null,
  busy: false,

  level: 5,              // по умолчанию map-town
  missionId: -1,         // выбранная миссия (-1 = выкл)
  timeFilter: 'all',     // 'all' | '0' | '1' | '2' | '3'
  tool: 'select',        // 'select' | 'drawRect' | 'placeNpc' | 'placeMisNpc' | 'routePt'

  selZoneIdx: -1,        // индекс в ZN.model.zones
  selNpcIdx: -1,         // индекс в ZN.model.npcs
  selMisNpc: -1,         // индекс в ZN.model.missionNpcs[String(ZN.missionId)]
  selPresetKey: null,
  presetSearch: '',
  presetFilter: 'all',   // 'all' | 'profile' | 'noprofile' | 'walk'

  sets: {},              // локальный кеш декодированных тайлсетов
  maps: {},              // локальный кеш декодированных TMX карт
  mapImg: null,
  mapKey: null,
  sprites: {},           // key -> HTMLImageElement
  mv: null,              // { tmx, W, H, s, ox, oy }
  ro: null,
  pan: null,
  drag: null,            // { kind: 'npc'|'misNpc'|'rectMove'|'rectResize'|'newRect', ... }
  ctrlDown: false,
  hoverPx: null,
  _boundKeys: false,
};

function znClone(x) { return JSON.parse(JSON.stringify(x)); }
function znDirty() { return !!ZN.model && JSON.stringify(ZN.model) !== ZN.origJson; }

function znMinToTime(m) {
  if (m < 0) return '';
  const mm = ((m % 1440) + 1440) % 1440;
  return String(Math.floor(mm / 60)).padStart(2, '0') + ':' + String(mm % 60).padStart(2, '0');
}

function znTimeToMin(str) {
  if (!str || !str.includes(':')) return -1;
  const [hh, mm] = str.split(':').map(n => parseInt(n, 10));
  if (Number.isNaN(hh) || Number.isNaN(mm)) return -1;
  return Math.max(0, Math.min(23, hh)) * 60 + Math.max(0, Math.min(59, mm));
}

function znSpriteUrl(cid, gf, lc, sub) {
  return `/api/zones/sprite.png?cid=${cid}&gf=${gf}&lc=${lc}&sub=${sub}`;
}

function znGetSprite(cid, gf, lc, sub) {
  const k = `${cid}:${gf}:${lc}:${sub}`;
  let im = ZN.sprites[k];
  if (!im) {
    im = new Image();
    im._loaded = false;
    im.onload = () => { im._loaded = true; znPaint(); };
    im.onerror = () => { im._failed = true; };
    im.src = znSpriteUrl(cid, gf, lc, sub);
    ZN.sprites[k] = im;
  }
  return im;
}

function znPresetForNpc(n) {
  if (!ZN.ref) return null;
  return ZN.ref.presets.find(p => p.charID === n.charID && p.gfxFrom === n.gfxFrom && p.legsColor === n.legsColor && p.subtype === n.subtype && p.num === n.num)
    || ZN.ref.presets.find(p => p.charID === n.charID) || null;
}

function znNpcLabel(n) {
  const p = znPresetForNpc(n);
  return p ? p.label : `NPC #${n.charID}`;
}

function znRoutePointsFor(n) {
  if (!n || n.route < 0 || !ZN.model || !ZN.ref) return [];
  if (n.ambientRoute) {
    const pts = (ZN.model.routes[n.route] && ZN.model.routes[n.route].points) || [];
    return pts.map((p, i) => ({ x: p.x, y: p.y, wp: i }));
  }
  const pts = (ZN.ref.legacyRoutes[n.route] && ZN.ref.legacyRoutes[n.route].points) || [];
  return pts.map((p, i) => ({ x: p.x, y: p.y, wp: (p.wp !== undefined ? p.wp : i) }));
}

function znNpcStartPt(n) {
  if (n && n.state === 3 && n.route >= 0) {
    const pts = znRoutePointsFor(n);
    if (pts.length) {
      const wp = Math.max(0, Number(n.startWp) || 0);
      const found = pts.find(p => p.wp === wp) || pts[0];
      if (found && found.x >= 0 && found.y >= 0) return found;
    }
  }
  return null;
}

function znNpcStartPx(n) {
  const pt = znNpcStartPt(n);
  if (pt) return { x: pt.x * 8, y: pt.y * 8 };
  return { x: n.x, y: n.y };
}

function znApplyNpcStartWp(n, wp) {
  const pts = znRoutePointsFor(n);
  const found = pts.find(p => p.wp === wp) || pts[0];
  n.startWp = found ? found.wp : 0;
  if (found && found.x >= 0 && found.y >= 0) {
    n.x = found.x * 8;
    n.y = found.y * 8;
  }
}

function znSnap8(v) {
  return Math.round(v / 8) * 8;
}

function znMisList(mid = ZN.missionId) {
  if (!ZN.model || !ZN.model.missionNpcs || mid < 0) return [];
  return ZN.model.missionNpcs[String(mid)] || [];
}

function znMProp(npc, k, defVal = '') {
  const p = npc && npc.props ? npc.props.find(x => x.k === k) : null;
  return p ? p.v : defVal;
}

function znMInt(npc, k, defVal = 0) {
  const raw = znMProp(npc, k, '');
  if (raw === '') return defVal;
  const v = parseInt(raw, 10);
  return Number.isNaN(v) ? defVal : v;
}

function znMSet(npc, k, val) {
  if (!npc.props) npc.props = [];
  const s = String(val);
  const p = npc.props.find(x => x.k === k);
  if (p) p.v = s; else npc.props.push({ k, v: s });
}

function znMDel(npc, k) {
  if (!npc || !npc.props) return;
  npc.props = npc.props.filter(x => x.k !== k);
}

function znLevelDims(lvl) {
  const lv = ZN.ref && ZN.ref.levels ? ZN.ref.levels.find(l => l.level === lvl) : null;
  return lv ? { w: lv.w || 0, h: lv.h || 0 } : { w: 0, h: 0 };
}

function znMisNpcInfo(npc) {
  const level = znMInt(npc, 'level', -1);
  const x = znMInt(npc, 'x', 0);
  const y = znMInt(npc, 'y', 0);
  const charID = znMInt(npc, 'charID', 0);
  const gfxFrom = znMInt(npc, 'gfxFrom', -1);
  const legsColor = znMInt(npc, 'legsColor', 0);
  const subtype = znMInt(npc, 'subtype', 0);
  const num = Math.max(1, znMInt(npc, 'num', 1));
  const state = znMInt(npc, 'state', 0);
  const turn = znMInt(npc, 'turn', 0) ? 1 : 0;
  const dims = znLevelDims(level);
  const inBounds = dims.w > 0 && dims.h > 0 ? (x >= 0 && x < dims.w && y >= 0 && y < dims.h) : true;
  const visible = (legsColor !== 1) && inBounds;
  const nmObj = znMProp(npc, 'NAME', '').trim();
  const preset = ZN.ref ? (ZN.ref.presets.find(p => p.charID === charID && p.gfxFrom === gfxFrom && p.legsColor === legsColor && p.subtype === subtype) || ZN.ref.presets.find(p => p.charID === charID)) : null;
  const pName = (preset && charID > 0) ? preset.label.split(' (')[0] : '';
  const name = nmObj || pName || `NPC #${charID}`;
  return { level, x, y, charID, gfxFrom, legsColor, subtype, num, state, turn, visible, inBounds, name };
}

function znRectTileBounds(r) {
  const x0 = Math.min(r.x0, r.x1), x1 = Math.max(r.x0, r.x1);
  const y0 = Math.min(r.y0, r.y1), y1 = Math.max(r.y0, r.y1);
  const tx0 = Math.floor(x0 / 8);
  const ty0 = Math.floor(y0 / 8);
  const tx1 = Math.max(tx0 + 1, Math.ceil(x1 / 8));
  const ty1 = Math.max(ty0 + 1, Math.ceil(y1 / 8));
  return { tx0, ty0, tx1, ty1 };
}

function znTileInZone(z, tx, ty) {
  return (z.rects || []).some(r => {
    const b = znRectTileBounds(r);
    return tx >= b.tx0 && tx < b.tx1 && ty >= b.ty0 && ty < b.ty1;
  });
}

function znPointInZone(z, px, py) {
  return znTileInZone(z, Math.floor(px / 8), Math.floor(py / 8));
}

// Занятость зон и charID на текущем уровне по выбранной миссии (для предпросмотра).
function znMissionOccupancy() {
  const occupiedZones = new Set();
  const misNpcs = [];
  if (!ZN.ref || ZN.missionId < 0) return { occupiedZones, misNpcs };
  const levelZones = ZN.model.zones.map((z, idx) => ({ z, idx })).filter(x => x.z.level === ZN.level);

  const editList = znMisList(ZN.missionId);
  editList.forEach((raw, misIdx) => {
    const info = znMisNpcInfo(raw);
    if (info.level !== ZN.level || !info.visible) return;
    misNpcs.push({ ...info, misIdx, raw, readOnly: false });
    for (const { z, idx } of levelZones) {
      if (znPointInZone(z, info.x, info.y)) occupiedZones.add(idx);
    }
  });

  // Скейтеры (type == "skater") только для отображения занятости на карте 21
  const mis = ZN.ref.missions.find(m => m.id === ZN.missionId);
  if (mis) {
    for (const m of mis.npcs) {
      if (!m.isSkater || m.level !== ZN.level || !m.visible) continue;
      misNpcs.push({ ...m, misIdx: -1, raw: null, readOnly: true });
      for (const { z, idx } of levelZones) {
        if (znPointInZone(z, m.x, m.y)) occupiedZones.add(idx);
      }
    }
  }
  return { occupiedZones, misNpcs };
}

function znNpcConflict(n, occ) {
  if (!n || n.keepAlways || !occ) return null;
  const pt = znNpcStartPx(n);
  for (const zi of occ.occupiedZones) {
    if (znPointInZone(ZN.model.zones[zi], pt.x, pt.y)) {
      return `Не заспаунится: зона «${ZN.model.zones[zi].name}» занята миссионным NPC`;
    }
  }
  return null;
}

function znVisibleNpcs() {
  if (!ZN.model) return [];
  const maskBit = ZN.timeFilter === 'all' ? 0x0F : (1 << parseInt(ZN.timeFilter, 10));
  return ZN.model.npcs.map((n, idx) => ({ n, idx }))
    .filter(({ n }) => n.level === ZN.level && ((n.timeMask & maskBit) !== 0 || n.timeMask === 0 && ZN.timeFilter === 'all'));
}

// ------------------------------------------------------------ загрузка / сохранение
async function openZones() {
  const root = $('#zones'); root.hidden = false;
  if (!ZN._boundKeys) {
    ZN._boundKeys = true;
    addEventListener('keydown', e => {
      if (TABS.cur !== 'zones') return;
      if (ZN.ctrlDown !== !!e.ctrlKey) {
        ZN.ctrlDown = !!e.ctrlKey;
        znPaint();
      }
      if ((e.ctrlKey || e.metaKey) && e.code === 'KeyS') { e.preventDefault(); znSave(); }
      if (e.key === 'Escape' && ZN.tool !== 'select') { ZN.tool = 'select'; znRender(); }
    });
    addEventListener('keyup', e => {
      if (TABS.cur !== 'zones') return;
      if (ZN.ctrlDown !== !!e.ctrlKey) {
        ZN.ctrlDown = !!e.ctrlKey;
        znPaint();
      }
    });
  }
  if (!ZN.state) {
    root.innerHTML = '';
    root.append(h('div', { class: 'empty' }, h('div', { class: 'empty-title' }, 'Загрузка зон и пресетов…')));
    await znReload();
  } else {
    znRender();
    znDrawMap();
  }
}

function closeZones() {
  $('#zones').hidden = true;
}

async function znReload() {
  try {
    const st = await api('/api/zones/state');
    if (st.error) throw new Error(st.error);
    ZN.state = st;
    ZN.ref = st.ref;
    ZN.model = znClone(st.model);
    ZN.origJson = JSON.stringify(ZN.model);
    ZN.hash = st.hash;
    if (!ZN.ref.levels.some(l => l.level === ZN.level) && ZN.ref.levels.length) {
      ZN.level = ZN.ref.levels[0].level;
    }
    if (!ZN.selPresetKey && ZN.ref.presets.length) ZN.selPresetKey = ZN.ref.presets[0].key;
    znEnsureValidSelection();
    znRender();
    await znDrawMap();
  } catch (e) {
    const root = $('#zones'); root.innerHTML = '';
    root.append(h('div', { class: 'empty' }, h('div', { class: 'empty-title' }, 'Ошибка загрузки «Зоны и NPC»'),
      h('div', { class: 'empty-sub' }, e.message)));
  }
}

async function znSave(force) {
  if (!ZN.model || ZN.busy) return;
  ZN.busy = true; znUpdateSaveBtn();
  try {
    const res = await api('/api/zones/save', { model: ZN.model, hash: ZN.hash, force: !!force });
    ZN.state = res;
    ZN.ref = res.ref;
    ZN.model = znClone(res.model);
    ZN.origJson = JSON.stringify(ZN.model);
    ZN.hash = res.hash;
    znEnsureValidSelection();
    toast(res.changed ? 'Изменения сохранены' : 'Изменений нет', 'ok');
    znRender();
    znPaint();
  } catch (e) {
    if (String(e.message).includes('409') || String(e.message).includes('диске')) {
      if (confirm(e.message + '\nПерезаписать принудительно?')) return znSave(true);
    }
    toast('Ошибка сохранения: ' + e.message, 'err');
  } finally {
    ZN.busy = false; znUpdateSaveBtn();
  }
}

function znEnsureValidSelection() {
  if (!ZN.model) return;
  if (ZN.selZoneIdx >= 0 && (!ZN.model.zones[ZN.selZoneIdx] || ZN.model.zones[ZN.selZoneIdx].level !== ZN.level)) {
    ZN.selZoneIdx = ZN.model.zones.findIndex(z => z.level === ZN.level);
  }
  if (ZN.selNpcIdx >= 0 && (!ZN.model.npcs[ZN.selNpcIdx] || ZN.model.npcs[ZN.selNpcIdx].level !== ZN.level)) {
    ZN.selNpcIdx = -1;
  }
  const mList = znMisList();
  if (ZN.selMisNpc >= 0 && (!mList[ZN.selMisNpc] || znMInt(mList[ZN.selMisNpc], 'level', -1) !== ZN.level)) {
    ZN.selMisNpc = -1;
  }
}

// ------------------------------------------------------------ тайлсет и карта (standalone кеш)
async function znGetTileset(bmp) {
  if (!bmp) return null;
  if (!ZN.sets[bmp]) {
    const info = (ZN.state.tilesets || []).find(t => t.bmp === bmp) || {};
    const j = await api(`/api/tiles/tileset?bmp=${encodeURIComponent(bmp)}&unless=${info.unless ? 1 : 0}`);
    const raw = Uint8Array.from(atob(j.tiles), c => c.charCodeAt(0));
    const pal = new Uint32Array(256);
    j.pal.forEach(([r, g, b], k) => { pal[k] = 0xFF000000 | (b << 16) | (g << 8) | r; });
    j.raw = raw; j.pal32 = pal;
    ZN.sets[bmp] = j;
  }
  return ZN.sets[bmp];
}

async function znGetMap(tmx) {
  if (!tmx) return null;
  if (!ZN.maps[tmx]) ZN.maps[tmx] = await api(`/api/tiles/map?tmx=${encodeURIComponent(tmx)}`);
  return ZN.maps[tmx];
}

function znCurrentLevelMeta() {
  if (!ZN.ref) return null;
  const lv = ZN.ref.levels.find(l => l.level === ZN.level);
  if (!lv) return null;
  const mInfo = (ZN.state.maps || []).find(m => m.tmx === lv.tmx);
  return { ...lv, bmp: mInfo ? mInfo.tileset : null };
}

async function znDrawMap() {
  const meta = znCurrentLevelMeta();
  const cv = $('#znMap');
  if (!meta || !meta.tmx || !meta.bmp || !cv) { ZN.mapImg = null; znPaint(); return; }
  const key = `${meta.tmx}|${meta.bmp}`;
  if (ZN.mapKey === key && ZN.mapImg) { znBindCanvas(); znPaint(); return; }
  try {
    const [ts, map] = await Promise.all([znGetTileset(meta.bmp), znGetMap(meta.tmx)]);
    if (!ts || !map) return;
    const layers = map.layers.filter(l => !l.walls);
    if (!layers.length) return;
    const mw = Math.max(...layers.map(l => l.w)), mh = Math.max(...layers.map(l => l.h));
    const W = mw * 8, H = mh * 8;
    const off = document.createElement('canvas'); off.width = W; off.height = H;
    const g = off.getContext('2d'), img = g.createImageData(W, H), px = new Uint32Array(img.data.buffer);
    px.fill(ts.pal32[0]);
    layers.forEach((Ly, li) => {
      for (let y = 0; y < Ly.h; y++) for (let x = 0; x < Ly.w; x++) {
        const r = Ly.data[y * Ly.w + x];
        if (li > 0 && r === 0) continue;
        const e = ts.opt[r]; if (e === undefined) continue;
        const oi = e & 1023, orient = e >> 10;
        if (oi >= ts.optCount) continue;
        tlTilePixels(ts, oi, px, W, x * 8, y * 8, orient, li > 0);
      }
    });
    g.putImageData(img, 0, 0);
    const isNew = !ZN.mv || ZN.mv.tmx !== meta.tmx || ZN.mv.W !== W || ZN.mv.H !== H;
    ZN.mapImg = off; ZN.mapKey = key;
    if (isNew) ZN.mv = { tmx: meta.tmx, W, H, s: 1, ox: 0, oy: 0 };
    znBindCanvas();
    if (isNew) znFit(); else znPaint();
  } catch (e) {
    toast('Карта: ' + e.message, 'err');
  }
}

function znFitScale() {
  const wrap = $('#znMapWrap'), mv = ZN.mv;
  if (!wrap || !mv || !wrap.clientWidth || !wrap.clientHeight) return 1;
  return Math.min(wrap.clientWidth / mv.W, wrap.clientHeight / mv.H);
}

function znFit() {
  const wrap = $('#znMapWrap'), mv = ZN.mv;
  if (!wrap || !mv) return;
  const s = Math.min(8, Math.max(0.05, znFitScale()));
  mv.s = s;
  mv.ox = (wrap.clientWidth - mv.W * s) / 2;
  mv.oy = (wrap.clientHeight - mv.H * s) / 2;
  znPaint();
}

function znFocusRect(x0, y0, x1, y1) {
  const wrap = $('#znMapWrap'), mv = ZN.mv;
  if (!wrap || !mv) return;
  const pad = 80;
  const bw = Math.max(120, Math.abs(x1 - x0) + pad * 2), bh = Math.max(120, Math.abs(y1 - y0) + pad * 2);
  const s = Math.min(4, Math.max(znFitScale(), Math.min(wrap.clientWidth / bw, wrap.clientHeight / bh)));
  mv.s = s;
  mv.ox = wrap.clientWidth / 2 - ((x0 + x1) / 2) * s;
  mv.oy = wrap.clientHeight / 2 - ((y0 + y1) / 2) * s;
  znPaint();
}

// ------------------------------------------------------------ отрисовка канваса
function znScreenToWorld(mx, my) {
  const mv = ZN.mv;
  return [Math.round((mx - mv.ox) / mv.s), Math.round((my - mv.oy) / mv.s)];
}

function znPaint() {
  const cv = $('#znMap'), wrap = $('#znMapWrap'), mv = ZN.mv;
  if (!cv || !wrap || !mv || !ZN.model) return;
  const dpr = window.devicePixelRatio || 1, cw = wrap.clientWidth, ch = wrap.clientHeight;
  if (!cw || !ch) return;
  if (cv.width !== Math.round(cw * dpr) || cv.height !== Math.round(ch * dpr)) {
    cv.width = Math.round(cw * dpr); cv.height = Math.round(ch * dpr);
    cv.style.width = cw + 'px'; cv.style.height = ch + 'px';
  }
  const g = cv.getContext('2d');
  g.setTransform(dpr, 0, 0, dpr, 0, 0);
  g.fillStyle = '#090b0f'; g.fillRect(0, 0, cw, ch);
  g.imageSmoothingEnabled = false;
  if (ZN.mapImg) g.drawImage(ZN.mapImg, mv.ox, mv.oy, mv.W * mv.s, mv.H * mv.s);
  const showNpcGrid = ZN.ctrlDown && ((ZN.tool === 'placeNpc' || ZN.tool === 'placeMisNpc')
    || (ZN.drag && (ZN.drag.kind === 'npc' || ZN.drag.kind === 'misNpc')));
  if (mv.s >= 2 || (mv.s >= 1 && (ZN.tool === 'drawRect' || showNpcGrid || (ZN.drag && (ZN.drag.kind === 'rectMove' || ZN.drag.kind === 'rectResize' || ZN.drag.kind === 'newRect'))))) {
    const vx0 = Math.max(0, Math.floor((-mv.ox / mv.s) / 8) * 8);
    const vy0 = Math.max(0, Math.floor((-mv.oy / mv.s) / 8) * 8);
    const vx1 = Math.min(mv.W, Math.ceil(((cw - mv.ox) / mv.s) / 8) * 8);
    const vy1 = Math.min(mv.H, Math.ceil(((ch - mv.oy) / mv.s) / 8) * 8);
    g.save();
    g.strokeStyle = 'rgba(255, 255, 255, 0.09)';
    g.lineWidth = 1;
    g.beginPath();
    for (let x = vx0; x <= vx1; x += 8) {
      const sx = Math.round(mv.ox + x * mv.s) + 0.5;
      g.moveTo(sx, mv.oy + vy0 * mv.s);
      g.lineTo(sx, mv.oy + vy1 * mv.s);
    }
    for (let y = vy0; y <= vy1; y += 8) {
      const sy = Math.round(mv.oy + y * mv.s) + 0.5;
      g.moveTo(mv.ox + vx0 * mv.s, sy);
      g.lineTo(mv.ox + vx1 * mv.s, sy);
    }
    g.stroke();
    g.restore();
  }
  g.strokeStyle = '#333a46'; g.lineWidth = 1; g.strokeRect(mv.ox - 0.5, mv.oy - 0.5, mv.W * mv.s + 1, mv.H * mv.s + 1);

  const occ = znMissionOccupancy();

  // 1. Зоны уровня
  ZN.model.zones.forEach((z, zi) => {
    if (z.level !== ZN.level) return;
    const isSel = zi === ZN.selZoneIdx;
    const isOcc = occ.occupiedZones.has(zi);
    z.rects.forEach((r, ri) => {
      const x0 = Math.min(r.x0, r.x1), y0 = Math.min(r.y0, r.y1);
      const x1 = Math.max(r.x0, r.x1), y1 = Math.max(r.y0, r.y1);
      const sx = mv.ox + x0 * mv.s, sy = mv.oy + y0 * mv.s;
      const sw = (x1 - x0) * mv.s, sh = (y1 - y0) * mv.s;
      g.fillStyle = isOcc ? 'rgba(255, 110, 64, 0.24)' : (isSel ? 'rgba(80, 210, 255, 0.24)' : 'rgba(60, 185, 165, 0.16)');
      g.fillRect(sx, sy, sw, sh);
      g.save();
      g.setLineDash(isOcc ? [6, 3] : (isSel ? [] : [4, 3]));
      g.strokeStyle = isOcc ? '#ff7b4a' : (isSel ? '#68dcff' : '#3cb9a5');
      g.lineWidth = isSel ? 2.5 : 1.5;
      g.strokeRect(sx, sy, sw, sh);
      g.restore();
      if (ri === 0 && (sw > 24 || isSel || isOcc)) {
        const lbl = z.name + (isOcc ? ' ⚠ занята' : '');
        g.font = 'bold 11px system-ui, sans-serif';
        g.lineWidth = 3; g.strokeStyle = '#000'; g.strokeText(lbl, sx + 4, sy + 13);
        g.fillStyle = isOcc ? '#ffb090' : (isSel ? '#a6ecff' : '#c6f6eb');
        g.fillText(lbl, sx + 4, sy + 13);
      }
      if (isSel) {
        g.fillStyle = '#fff'; g.strokeStyle = '#000'; g.lineWidth = 1;
        g.fillRect(sx + sw - 5, sy + sh - 5, 9, 9);
        g.strokeRect(sx + sw - 5, sy + sh - 5, 9, 9);
      }
    });
  });

  // Предпросмотр нового рисуемого прямоугольника зоны
  if (ZN.drag && ZN.drag.kind === 'newRect') {
    const d = ZN.drag;
    const x0 = Math.min(d.x0, d.x1), y0 = Math.min(d.y0, d.y1);
    const x1 = Math.max(d.x0, d.x1), y1 = Math.max(d.y0, d.y1);
    g.save();
    g.fillStyle = 'rgba(104, 220, 255, 0.25)';
    g.strokeStyle = '#fff'; g.setLineDash([4, 3]); g.lineWidth = 2;
    g.fillRect(mv.ox + x0 * mv.s, mv.oy + y0 * mv.s, (x1 - x0) * mv.s, (y1 - y0) * mv.s);
    g.strokeRect(mv.ox + x0 * mv.s, mv.oy + y0 * mv.s, (x1 - x0) * mv.s, (y1 - y0) * mv.s);
    g.restore();
  }

  // 2. Маршрут выбранного фонового NPC (если state === 3)
  const selNpc = (ZN.selNpcIdx >= 0 && ZN.model.npcs[ZN.selNpcIdx] && ZN.model.npcs[ZN.selNpcIdx].level === ZN.level)
    ? ZN.model.npcs[ZN.selNpcIdx] : null;
  if (selNpc && selNpc.state === 3 && selNpc.route >= 0) {
    const pts = znRoutePointsFor(selNpc);
    const startWp = Number(selNpc.startWp) || 0;
    const startIdx = Math.max(0, pts.findIndex(p => p.wp === startWp));
    if (pts.length) {
      g.save();
      g.strokeStyle = selNpc.ambientRoute ? '#ffd44d' : '#b894ff';
      g.lineWidth = 2; g.setLineDash([5, 4]);
      g.beginPath();
      pts.forEach((p, i) => {
        const px = mv.ox + (p.x * 8 + 8) * mv.s, py = mv.oy + (p.y * 8) * mv.s;
        if (i === 0) g.moveTo(px, py); else g.lineTo(px, py);
      });
      if (pts.length > 2) {
        g.lineTo(mv.ox + (pts[0].x * 8 + 8) * mv.s, mv.oy + (pts[0].y * 8) * mv.s);
      }
      g.stroke();
      g.setLineDash([]);
      pts.forEach((p, i) => {
        const isStart = i === startIdx;
        const px = mv.ox + (p.x * 8 + 8) * mv.s, py = mv.oy + (p.y * 8) * mv.s;
        g.beginPath(); g.arc(px, py, isStart ? 6 : 4.5, 0, Math.PI * 2);
        g.fillStyle = isStart ? '#38d97c' : '#ffd44d';
        g.fill(); g.strokeStyle = '#000'; g.lineWidth = 1.5; g.stroke();
        g.font = 'bold 10px monospace'; g.fillStyle = '#000'; g.fillText(String(p.wp), px + 7, py + 3);
        g.fillStyle = '#fff'; g.fillText(String(p.wp), px + 6, py + 2);
      });
      g.restore();
    }
  }

  // 3. Миссионные NPC предпросмотра и редактирования
  const misDrawList = [...occ.misNpcs];
  const selMisRaw = (ZN.missionId >= 0 && ZN.selMisNpc >= 0) ? znMisList()[ZN.selMisNpc] : null;
  if (selMisRaw) {
    const info = znMisNpcInfo(selMisRaw);
    if (info.level === ZN.level && !info.visible) {
      misDrawList.push({ ...info, misIdx: ZN.selMisNpc, raw: selMisRaw, readOnly: false });
    }
  }
  for (const m of misDrawList) {
    const sx = mv.ox + m.x * mv.s, sy = mv.oy + m.y * mv.s;
    const w = Math.max(8, 16 * mv.s), hh = Math.max(16, 32 * mv.s);
    const isSelMis = !m.readOnly && m.misIdx === ZN.selMisNpc;
    const im = m.legsColor === 1 ? null : znGetSprite(m.charID, m.gfxFrom, m.legsColor, m.subtype);
    g.save();
    g.globalAlpha = isSelMis ? 1 : 0.88;
    if (im && im._loaded) {
      if (m.turn !== 0) {
        g.translate(sx + w, sy - hh); g.scale(-1, 1);
        g.drawImage(im, 0, 0, w, hh);
      } else {
        g.drawImage(im, sx, sy - hh, w, hh);
      }
    } else {
      g.fillStyle = m.legsColor === 1 ? 'rgba(255, 157, 46, 0.28)' : '#ff9d2e';
      g.fillRect(sx, sy - hh, w, hh);
    }
    g.globalAlpha = 1;
    if (m.legsColor === 1) g.setLineDash([4, 3]);
    g.strokeStyle = isSelMis ? '#ffffff' : '#ff9d2e';
    g.lineWidth = isSelMis ? 2.5 : 2;
    g.strokeRect(sx - 1, sy - hh - 1, w + 2, hh + 2);
    g.setLineDash([]);
    // точка старта (по которой считается занятость зоны)
    g.fillStyle = '#ff4a3d'; g.beginPath(); g.arc(sx, sy, 4, 0, Math.PI * 2); g.fill();
    g.strokeStyle = '#000'; g.lineWidth = 1; g.stroke();
    g.font = (isSelMis ? 'bold ' : '') + '10px system-ui, sans-serif';
    g.lineWidth = 3; g.strokeStyle = '#000'; g.strokeText('★ ' + m.name, sx, sy - hh - 4);
    g.fillStyle = isSelMis ? '#ffffff' : '#ffd296'; g.fillText('★ ' + m.name, sx, sy - hh - 4);
    g.restore();
  }

  // 4. Фоновые NPC (отфильтрованные по времени суток)
  const vis = znVisibleNpcs();
  for (const { n, idx } of vis) {
    const pt = znNpcStartPx(n);
    const sx = mv.ox + pt.x * mv.s, sy = mv.oy + pt.y * mv.s;
    const w = Math.max(8, 16 * mv.s), hh = Math.max(16, 32 * mv.s);
    const isSel = idx === ZN.selNpcIdx;
    const conflict = znNpcConflict(n, occ);
    const im = znGetSprite(n.charID, n.gfxFrom, n.legsColor, n.subtype);

    g.save();
    if (im && im._loaded) {
      if (n.turn !== 0) {
        g.translate(sx + w, sy - hh); g.scale(-1, 1);
        g.drawImage(im, 0, 0, w, hh);
      } else {
        g.drawImage(im, sx, sy - hh, w, hh);
      }
    } else {
      g.fillStyle = '#52c4ff';
      g.fillRect(sx, sy - hh, w, hh);
    }
    g.restore();

    g.save();
    g.strokeStyle = isSel ? '#ffffff' : (conflict ? '#ff5449' : (n.keepAlways ? '#72f09a' : '#4ec9ff'));
    g.lineWidth = isSel ? 2.5 : 1.5;
    g.strokeRect(sx - 1, sy - hh - 1, w + 2, hh + 2);

    const lbl = znNpcLabel(n) + (n.keepAlways ? ' 📌' : '') + (conflict ? ' ⚠' : '');
    g.font = 'bold 10.5px system-ui, sans-serif';
    g.lineWidth = 3; g.strokeStyle = '#000'; g.strokeText(lbl, sx, sy - hh - 4);
    g.fillStyle = isSel ? '#fff' : (conflict ? '#ff9990' : '#bceaff');
    g.fillText(lbl, sx, sy - hh - 4);
    g.restore();
  }

  const zlbl = $('#znZoom'); if (zlbl) zlbl.textContent = `${Math.round(mv.s * 100)}%`;
}

// ------------------------------------------------------------ мышь на канвасе
function znHitTest(mx, my) {
  const mv = ZN.mv; if (!mv) return null;
  const occ = znMissionOccupancy();
  const editMis = occ.misNpcs.filter(m => !m.readOnly);
  const hitBox = (px, py) => {
    const sx = mv.ox + px * mv.s, sy = mv.oy + py * mv.s;
    const w = Math.max(10, 16 * mv.s), hh = Math.max(18, 32 * mv.s);
    return mx >= sx - 4 && mx <= sx + w + 4 && my >= sy - hh - 4 && my <= sy + 4;
  };
  // 1a. Сначала уже выбранный миссионный NPC (чтобы удобно перетаскивать поверх фоновых)
  if (ZN.selMisNpc >= 0) {
    const selRaw = znMisList()[ZN.selMisNpc];
    if (selRaw) {
      const info = znMisNpcInfo(selRaw);
      if (info.level === ZN.level && hitBox(info.x, info.y)) {
        return { kind: 'misNpc', misIdx: ZN.selMisNpc };
      }
    }
  }
  // 1b. Фоновые NPC (сначала выбранный)
  const vis = znVisibleNpcs().sort((a, b) => (b.idx === ZN.selNpcIdx) - (a.idx === ZN.selNpcIdx));
  for (const { n, idx } of vis) {
    const pt = znNpcStartPx(n);
    if (hitBox(pt.x, pt.y)) {
      return { kind: 'npc', npcIdx: idx };
    }
  }
  // 1c. Остальные миссионные NPC выбранной миссии
  for (const m of editMis) {
    if (hitBox(m.x, m.y)) {
      return { kind: 'misNpc', misIdx: m.misIdx };
    }
  }
  // 2. Угол изменения размера выбранной зоны
  if (ZN.selZoneIdx >= 0 && ZN.model.zones[ZN.selZoneIdx] && ZN.model.zones[ZN.selZoneIdx].level === ZN.level) {
    const z = ZN.model.zones[ZN.selZoneIdx];
    for (let ri = 0; ri < z.rects.length; ri++) {
      const r = z.rects[ri];
      const ex = mv.ox + Math.max(r.x0, r.x1) * mv.s, ey = mv.oy + Math.max(r.y0, r.y1) * mv.s;
      if (Math.abs(mx - ex) <= 7 && Math.abs(my - ey) <= 7) {
        return { kind: 'rectResize', zoneIdx: ZN.selZoneIdx, rectIdx: ri };
      }
    }
  }
  // 3. Зоны
  const cand = ZN.model.zones.map((z, zi) => ({ z, zi })).filter(x => x.z.level === ZN.level)
    .sort((a, b) => (b.zi === ZN.selZoneIdx) - (a.zi === ZN.selZoneIdx));
  for (const { z, zi } of cand) {
    for (let ri = 0; ri < z.rects.length; ri++) {
      const r = z.rects[ri];
      const sx0 = mv.ox + Math.min(r.x0, r.x1) * mv.s, sy0 = mv.oy + Math.min(r.y0, r.y1) * mv.s;
      const sx1 = mv.ox + Math.max(r.x0, r.x1) * mv.s, sy1 = mv.oy + Math.max(r.y0, r.y1) * mv.s;
      if (mx >= sx0 && mx <= sx1 && my >= sy0 && my <= sy1) {
        return { kind: 'rectMove', zoneIdx: zi, rectIdx: ri };
      }
    }
  }
  return null;
}

function znPlacePresetAt(wx, wy, snap = false) {
  const preset = ZN.ref.presets.find(p => p.key === ZN.selPresetKey) || ZN.ref.presets[0];
  if (!preset) { toast('Пресет NPC не выбран', 'err'); return; }
  const px = snap ? znSnap8(wx) : wx;
  const py = snap ? znSnap8(wy) : wy;
  const mask = ZN.timeFilter === 'all' ? 0x0F : (1 << parseInt(ZN.timeFilter, 10));
  const npc = {
    level: ZN.level,
    x: px, y: py,
    turn: 1,
    charID: preset.charID,
    gfxFrom: preset.gfxFrom,
    legsColor: preset.legsColor,
    subtype: preset.subtype,
    num: preset.num,
    state: 0,
    dial: -1,
    route: -1,
    ambientRoute: 0,
    portTo: 0,
    startWp: 0,
    speed: 10,
    timeMask: mask,
    keepAlways: false,
    aboveFront: false,
  };
  ZN.model.npcs.push(npc);
  ZN.selNpcIdx = ZN.model.npcs.length - 1;
  ZN.selMisNpc = -1;
  ZN.tool = 'select';
  znRender(); znPaint();
}

function znPlaceMissionNpcAt(wx, wy, snap = false) {
  if (ZN.missionId < 0) { toast('Сначала выберите миссию вверху', 'err'); return; }
  const preset = ZN.ref.presets.find(p => p.key === ZN.selPresetKey) || ZN.ref.presets[0];
  if (!preset) { toast('Пресет NPC не выбран', 'err'); return; }
  const px = snap ? znSnap8(wx) : wx;
  const py = snap ? znSnap8(wy) : wy;
  const rawName = (preset.label || '').split(' (')[0].trim() || `NPC_${preset.charID}`;
  const props = [
    { k: 'type', v: 'spawner' },
    { k: 'name', v: 'spawner' },
    { k: 'x', v: String(px) },
    { k: 'y', v: String(py) },
    { k: 'width', v: '16' },
    { k: 'height', v: '-32' },
    { k: 'NAME', v: rawName },
    { k: 'charID', v: String(preset.charID) },
    { k: 'dial', v: '-1' },
    { k: 'gfxFrom', v: String(preset.gfxFrom) },
    { k: 'legsColor', v: String(preset.legsColor) },
    { k: 'level', v: String(ZN.level) },
    { k: 'num', v: String(preset.num || 8) },
    { k: 'setglobal', v: '0' },
    { k: 'spawnType', v: 'npc' },
    { k: 'state', v: '0' },
    { k: 'turn', v: '1' },
  ];
  if (preset.subtype) props.push({ k: 'subtype', v: String(preset.subtype) });
  if (!ZN.model.missionNpcs) ZN.model.missionNpcs = {};
  const key = String(ZN.missionId);
  if (!ZN.model.missionNpcs[key]) ZN.model.missionNpcs[key] = [];
  ZN.model.missionNpcs[key].push({ objIdx: null, props });
  ZN.selMisNpc = ZN.model.missionNpcs[key].length - 1;
  ZN.selNpcIdx = -1;
  ZN.tool = 'select';
  znRender(); znPaint();
}

function znBindCanvas() {
  const cv = $('#znMap'), wrap = $('#znMapWrap');
  if (!cv || cv._bound) return;
  cv._bound = true;
  if (ZN.ro) ZN.ro.disconnect();
  ZN.ro = new ResizeObserver(() => znPaint());
  ZN.ro.observe(wrap);

  cv.addEventListener('wheel', e => {
    e.preventDefault();
    const r = cv.getBoundingClientRect(), mx = e.clientX - r.left, my = e.clientY - r.top, mv = ZN.mv;
    const k = Math.exp(-e.deltaY * 0.0015), ns = Math.min(12, Math.max(znFitScale() * 0.5, mv.s * k));
    mv.ox = mx - (mx - mv.ox) * ns / mv.s; mv.oy = my - (my - mv.oy) * ns / mv.s; mv.s = ns;
    znPaint();
  }, { passive: false });

  cv.addEventListener('contextmenu', e => {
    if (ZN.tool === 'routePt') {
      e.preventDefault();
      const n = ZN.model.npcs[ZN.selNpcIdx];
      if (!n || !n.ambientRoute || n.route < 0) return;
      const rt = ZN.model.routes[n.route];
      if (rt && rt.points.length) {
        rt.points.pop();
        n.portTo = rt.points.length;
        if ((n.startWp || 0) >= rt.points.length) {
          znApplyNpcStartWp(n, Math.max(0, rt.points.length - 1));
        }
        znRender(); znPaint();
      }
    }
  });

  cv.addEventListener('mousedown', e => {
    if (e.button !== 0 && e.button !== 1) return;
    e.preventDefault();
    const rc = cv.getBoundingClientRect(), mx = e.clientX - rc.left, my = e.clientY - rc.top;
    const [wx, wy] = znScreenToWorld(mx, my);

    ZN.ctrlDown = !!e.ctrlKey;
    if (e.button === 0 && ZN.tool === 'placeNpc') {
      znPlacePresetAt(wx, wy, e.ctrlKey);
      return;
    }

    if (e.button === 0 && ZN.tool === 'placeMisNpc') {
      znPlaceMissionNpcAt(wx, wy, e.ctrlKey);
      return;
    }

    if (e.button === 0 && ZN.tool === 'drawRect') {
      const sx = Math.round(wx / 8) * 8, sy = Math.round(wy / 8) * 8;
      ZN.drag = { kind: 'newRect', x0: sx, y0: sy, x1: sx + 8, y1: sy + 8 };
      znPaint();
      return;
    }

    if (e.button === 0 && ZN.tool === 'routePt') {
      const n = ZN.model.npcs[ZN.selNpcIdx];
      if (!n || n.state !== 3 || !n.ambientRoute || n.route < 0) {
        toast('Выберите ходячего NPC с фоновым маршрутом', 'err');
        return;
      }
      const rt = ZN.model.routes[n.route];
      const cx = Math.max(0, Math.floor(wx / 8)), cy = Math.max(0, Math.floor(wy / 8));
      rt.points.push({ x: cx, y: cy });
      if (rt.points.length === 1) { n.startWp = 0; n.x = cx * 8; n.y = cy * 8; }
      n.portTo = rt.points.length;
      znRender(); znPaint();
      return;
    }

    if (e.button === 0) {
      const hit = znHitTest(mx, my);
      if (hit) {
        if (hit.kind === 'npc') {
          ZN.selNpcIdx = hit.npcIdx;
          ZN.selMisNpc = -1;
          const n = ZN.model.npcs[hit.npcIdx];
          ZN.drag = { kind: 'npc', idx: hit.npcIdx, mx: e.clientX, my: e.clientY, sx: n.x, sy: n.y, moved: false };
          znRender(); znPaint();
          return;
        }
        if (hit.kind === 'misNpc') {
          ZN.selMisNpc = hit.misIdx;
          ZN.selNpcIdx = -1;
          const raw = znMisList()[hit.misIdx];
          ZN.drag = { kind: 'misNpc', idx: hit.misIdx, mx: e.clientX, my: e.clientY, sx: znMInt(raw, 'x', 0), sy: znMInt(raw, 'y', 0), moved: false };
          znRender(); znPaint();
          return;
        }
        if (hit.kind === 'rectResize' || hit.kind === 'rectMove') {
          ZN.selZoneIdx = hit.zoneIdx;
          const r = ZN.model.zones[hit.zoneIdx].rects[hit.rectIdx];
          const b = znRectTileBounds(r);
          const orig = { x0: b.tx0 * 8, y0: b.ty0 * 8, x1: b.tx1 * 8, y1: b.ty1 * 8 };
          ZN.drag = { kind: hit.kind, zoneIdx: hit.zoneIdx, rectIdx: hit.rectIdx, mx: e.clientX, my: e.clientY, orig, moved: false };
          znRender(); znPaint();
          return;
        }
      }
    }

    ZN.pan = { x: e.clientX, y: e.clientY, ox: ZN.mv.ox, oy: ZN.mv.oy, moved: false };
    cv.style.cursor = 'grabbing';
  });

  if (!ZN._winBound) {
    ZN._winBound = true;
    addEventListener('mousemove', e => {
      if (TABS.cur !== 'zones') return;
      const cv2 = $('#znMap'), mv = ZN.mv; if (!cv2 || !mv) return;
      ZN.ctrlDown = !!e.ctrlKey;
      if (ZN.drag) {
        const d = ZN.drag;
        if (d.kind === 'newRect') {
          const rc = cv2.getBoundingClientRect();
          const [wx, wy] = znScreenToWorld(e.clientX - rc.left, e.clientY - rc.top);
          d.x1 = Math.round(wx / 8) * 8; d.y1 = Math.round(wy / 8) * 8;
          znPaint(); return;
        }
        const dx = Math.round((e.clientX - d.mx) / mv.s), dy = Math.round((e.clientY - d.my) / mv.s);
        if (Math.abs(e.clientX - d.mx) + Math.abs(e.clientY - d.my) > 3) d.moved = true;
        if (d.kind === 'npc') {
          const n = ZN.model.npcs[d.idx];
          if (n) {
            n.x = e.ctrlKey ? znSnap8(d.sx + dx) : (d.sx + dx);
            n.y = e.ctrlKey ? znSnap8(d.sy + dy) : (d.sy + dy);
            znPaint();
          }
        } else if (d.kind === 'misNpc') {
          const raw = znMisList()[d.idx];
          if (raw) {
            znMSet(raw, 'x', e.ctrlKey ? znSnap8(d.sx + dx) : (d.sx + dx));
            znMSet(raw, 'y', e.ctrlKey ? znSnap8(d.sy + dy) : (d.sy + dy));
            znPaint();
          }
        } else if (d.kind === 'rectMove') {
          const r = ZN.model.zones[d.zoneIdx].rects[d.rectIdx];
          const sdx = znSnap8(dx), sdy = znSnap8(dy);
          r.x0 = d.orig.x0 + sdx; r.x1 = d.orig.x1 + sdx;
          r.y0 = d.orig.y0 + sdy; r.y1 = d.orig.y1 + sdy;
          znPaint();
        } else if (d.kind === 'rectResize') {
          const r = ZN.model.zones[d.zoneIdx].rects[d.rectIdx];
          r.x0 = d.orig.x0; r.y0 = d.orig.y0;
          r.x1 = Math.max(d.orig.x0 + 8, znSnap8(d.orig.x1 + dx));
          r.y1 = Math.max(d.orig.y0 + 8, znSnap8(d.orig.y1 + dy));
          znPaint();
        }
        return;
      }
      if (ZN.pan) {
        if (Math.abs(e.clientX - ZN.pan.x) + Math.abs(e.clientY - ZN.pan.y) > 3) ZN.pan.moved = true;
        mv.ox = ZN.pan.ox + e.clientX - ZN.pan.x; mv.oy = ZN.pan.oy + e.clientY - ZN.pan.y;
        znPaint(); return;
      }
      if (e.target === cv2) {
        const rc = cv2.getBoundingClientRect();
        const [wx, wy] = znScreenToWorld(e.clientX - rc.left, e.clientY - rc.top);
        const hv = $('#znMapHover');
        const snapTag = e.ctrlKey ? ` · [сетка 8×8: (${znSnap8(wx)}, ${znSnap8(wy)})]` : ' · Ctrl — привязка NPC к сетке';
        if (hv) hv.textContent = `px: (${wx}, ${wy}) · клетка: (${Math.floor(wx / 8)}, ${Math.floor(wy / 8)})${snapTag}`;
      }
    });

    addEventListener('mouseup', () => {
      if (TABS.cur !== 'zones') return;
      if (ZN.drag) {
        const d = ZN.drag; ZN.drag = null;
        if (d.kind === 'newRect') {
          const x0 = Math.min(d.x0, d.x1), y0 = Math.min(d.y0, d.y1);
          const x1 = Math.max(d.x0, d.x1), y1 = Math.max(d.y0, d.y1);
          if (x1 - x0 >= 8 && y1 - y0 >= 8) {
            if (ZN.selZoneIdx < 0 || !ZN.model.zones[ZN.selZoneIdx] || ZN.model.zones[ZN.selZoneIdx].level !== ZN.level) {
              const cnt = ZN.model.zones.filter(z => z.level === ZN.level).length + 1;
              ZN.model.zones.push({ id: ZN.model.zones.length, name: `Зона ${cnt}`, level: ZN.level, rects: [{ x0, y0, x1, y1 }] });
              ZN.selZoneIdx = ZN.model.zones.length - 1;
            } else {
              ZN.model.zones[ZN.selZoneIdx].rects.push({ x0, y0, x1, y1 });
            }
            ZN.tool = 'select';
            znRender(); znPaint();
          }
          return;
        }
        if (d.moved) znRender();
      }
      if (ZN.pan) {
        ZN.pan = null;
        const cv2 = $('#znMap'); if (cv2) cv2.style.cursor = '';
      }
    });
  }
}

// ------------------------------------------------------------ UI рендер
function znUpdateSaveBtn() {
  const b = $('#znSaveBtn');
  if (!b) return;
  const dirty = znDirty();
  b.disabled = !dirty || ZN.busy;
  b.classList.toggle('dirty', dirty);
}

function znCreateAmbientRoute(npc) {
  const sx = Math.max(0, Math.floor(npc.x / 8)), sy = Math.max(0, Math.floor(npc.y / 8));
  const idx = ZN.model.routes.length;
  ZN.model.routes.push({ name: `Фоновый маршрут ${idx + 1}`, points: [{ x: sx, y: sy }] });
  npc.ambientRoute = 1;
  npc.route = idx;
  npc.startWp = 0;
  npc.portTo = 1;
  ZN.tool = 'routePt';
  znRender(); znPaint();
}

function znRenderHead() {
  const dirty = znDirty();
  const lvlSel = h('select', {
    onchange: async e => {
      ZN.level = parseInt(e.target.value, 10);
      ZN.tool = 'select';
      znEnsureValidSelection();
      znRender();
      await znDrawMap();
    }
  }, ZN.ref.levels.map(l => h('option', { value: l.level, selected: l.level === ZN.level }, l.title)));

  const misSel = h('select', {
    onchange: e => {
      ZN.missionId = parseInt(e.target.value, 10);
      ZN.selMisNpc = -1;
      if (ZN.missionId < 0 && ZN.tool === 'placeMisNpc') ZN.tool = 'select';
      znRender(); znPaint();
    }
  },
    h('option', { value: -1, selected: ZN.missionId === -1 }, '— миссия не выбрана —'),
    ZN.ref.missions.map(m => {
      const mEdit = znMisList(m.id);
      const cnt = mEdit.filter(it => { const inf = znMisNpcInfo(it); return inf.level === ZN.level && inf.visible; }).length
        + m.npcs.filter(n => n.isSkater && n.level === ZN.level && n.visible).length;
      const prefix = (typeof m.orderPos === 'number' && m.orderPos >= 0) ? `${m.orderPos + 1}. ` : '[?] ';
      const label = prefix + m.title;
      return h('option', { value: m.id, selected: m.id === ZN.missionId },
        cnt ? `${label} (${cnt} NPC на уровне)` : label);
    }));

  const filterBtns = [
    ['all', 'Показать все'], ['0', 'Утро'], ['1', 'День'], ['2', 'Вечер'], ['3', 'Ночь'],
  ].map(([k, lbl]) => h('button', {
    class: 'chip' + (ZN.timeFilter === k ? ' on' : ''),
    onclick: () => { ZN.timeFilter = k; znRender(); znPaint(); },
  }, lbl));

  const toolBtns = [
    ['select', '🖱 Выбор', 'Выбирать/двигать зоны, фоновых и миссионных NPC (Ctrl — сетка 8×8)'],
    ['drawRect', '▭ Новая область', 'Нарисовать прямоугольник для выбранной (или новой) зоны'],
    ['placeNpc', '🧑 Фон. NPC', 'Поставить выбранный пресет фонового NPC (Ctrl — сетка 8×8)'],
    ['placeMisNpc', '★ В миссию', 'Добавить выбранный пресет в выбранную миссию (Ctrl — сетка 8×8)'],
    ['routePt', '〰 Точки маршрута', 'Клик — добавить точку фонового маршрута, ПКМ — удалить последнюю'],
  ].map(([id, lbl, title]) => h('button', {
    class: 'chip' + (ZN.tool === id ? ' on' : ''),
    title,
    disabled: id === 'placeMisNpc' && ZN.missionId < 0,
    onclick: () => { ZN.tool = id; znRender(); znPaint(); },
  }, lbl));

  return h('div', { class: 'zn-head' },
    h('label', null, 'Уровень ', lvlSel),
    h('label', null, 'Миссия ', misSel),
    h('div', { class: 'zn-seg' }, filterBtns),
    h('div', { class: 'zn-seg' }, toolBtns),
    h('div', { class: 'spacer' }),
    h('button', { class: 'btn small', onclick: znFit, title: 'Поместить карту целиком' }, '⤢ Целиком'),
    h('button', { class: 'btn', onclick: znReload, title: 'Перечитать ambient_npcs.cpp и mission_objects.h с диска' }, '⟳ С диска'),
    h('button', { id: 'znSaveBtn', class: 'btn primary' + (dirty ? ' dirty' : ''), disabled: !dirty || ZN.busy, onclick: () => znSave(false) }, 'Сохранить'));
}

function znRenderLeftPanel(occ) {
  const sched = ZN.model.schedules[ZN.level] || [];
  const schedBox = h('section', { class: 'zn-card' },
    h('div', { class: 'zn-card-h' }, h('b', null, 'Расписание суток (для карты)')),
    h('div', { class: 'zn-sched' }, ZN_SLOTS.map((sl, si) => {
      const w = sched[si] || { fromMin: 360, tillMin: 720 };
      return h('div', { class: 'zn-sched-row' },
        h('span', { class: 'zn-dot', style: `background:${sl.color}` }),
        h('span', { class: 'zn-sname' }, sl.name),
        h('input', { type: 'time', value: znMinToTime(w.fromMin), onchange: e => { w.fromMin = znTimeToMin(e.target.value); znUpdateSaveBtn(); } }),
        h('span', null, '—'),
        h('input', { type: 'time', value: znMinToTime(w.tillMin), onchange: e => { w.tillMin = znTimeToMin(e.target.value); znUpdateSaveBtn(); } }));
    })));

  // Зоны уровня
  const lvlZones = ZN.model.zones.map((z, zi) => ({ z, zi })).filter(x => x.z.level === ZN.level);
  const selZ = (ZN.selZoneIdx >= 0 && ZN.model.zones[ZN.selZoneIdx] && ZN.model.zones[ZN.selZoneIdx].level === ZN.level)
    ? ZN.model.zones[ZN.selZoneIdx] : null;
  const zonesBox = h('section', { class: 'zn-card' },
    h('div', { class: 'zn-card-h' },
      h('b', null, `Зоны уровня (${lvlZones.length})`),
      h('button', {
        class: 'btn small',
        onclick: () => {
          ZN.model.zones.push({ id: ZN.model.zones.length, name: `Зона ${lvlZones.length + 1}`, level: ZN.level, rects: [] });
          ZN.selZoneIdx = ZN.model.zones.length - 1;
          ZN.tool = 'drawRect';
          znRender();
        }
      }, '+ Зона')),
    h('div', { class: 'zn-list' }, lvlZones.length ? lvlZones.map(({ z, zi }) => {
      const isOcc = occ.occupiedZones.has(zi);
      return h('div', {
        class: 'zn-item' + (zi === ZN.selZoneIdx ? ' on' : '') + (isOcc ? ' warn' : ''),
        onclick: () => {
          ZN.selZoneIdx = zi;
          if (z.rects.length) {
            const r = z.rects[0];
            znFocusRect(r.x0, r.y0, r.x1, r.y1);
          }
          znRender();
        }
      },
        h('span', { class: 'zn-iname' }, z.name),
        isOcc ? h('span', { class: 'zn-pill warn', title: 'В этой зоне стоит NPC выбранной миссии' }, 'занята') : null,
        h('span', { class: 'zn-pill' }, `${z.rects.length}п`));
    }) : h('div', { class: 'zn-hint' }, 'Зон пока нет — нажмите «+ Зона» и обведите область на карте')),
    selZ ? h('div', { class: 'zn-sub' },
      h('input', {
        type: 'text', value: selZ.name, placeholder: 'Название зоны',
        oninput: e => { selZ.name = e.target.value; znUpdateSaveBtn(); znPaint(); }
      }),
      h('div', { class: 'zn-row' },
        h('button', { class: 'btn small', onclick: () => { ZN.tool = 'drawRect'; znRender(); } }, '+ Прямоугольник'),
        h('button', {
          class: 'btn small danger',
          onclick: () => {
            ZN.model.zones.splice(ZN.selZoneIdx, 1);
            ZN.selZoneIdx = -1;
            znEnsureValidSelection(); znRender(); znPaint();
          }
        }, '🗑 Удалить зону')),
      h('div', { class: 'zn-rects' }, selZ.rects.map((r, ri) => {
        const b = znRectTileBounds(r);
        return h('div', { class: 'zn-rect-row' },
          h('span', null, `[${ri}] (${b.tx0}, ${b.ty0})—(${b.tx1}, ${b.ty1}) т. · ${r.x0},${r.y0}—${r.x1},${r.y1} px`),
          h('button', {
            class: 'btn small ghost',
            onclick: () => { selZ.rects.splice(ri, 1); znRender(); znPaint(); }
          }, '✕'));
      }))) : null);

  // Список миссионных NPC выбранной миссии на текущем уровне + инспектор
  let misBox = null;
  if (ZN.missionId >= 0) {
    const misLevelNpcs = znMisList().map((raw, misIdx) => ({ raw, misIdx, info: znMisNpcInfo(raw) }))
      .filter(x => x.info.level === ZN.level);
    misBox = h('section', { class: 'zn-card' },
      h('div', { class: 'zn-card-h' },
        h('b', null, `NPC миссии (${misLevelNpcs.length})`),
        h('button', { class: 'btn small', onclick: () => { ZN.tool = 'placeMisNpc'; znRender(); znPaint(); } }, '+ В миссию')),
      h('div', { class: 'zn-list' }, misLevelNpcs.length ? misLevelNpcs.map(({ raw, misIdx, info }) => {
        const dial = znMProp(raw, 'dial', '');
        const route = znMProp(raw, 'route', '');
        return h('div', {
          class: 'zn-item mis' + (misIdx === ZN.selMisNpc ? ' on' : ''),
          onclick: () => {
            ZN.selMisNpc = misIdx;
            ZN.selNpcIdx = -1;
            znFocusRect(info.x - 40, info.y - 40, info.x + 40, info.y + 40);
            znRender();
          }
        },
          info.legsColor === 1
            ? h('span', { class: 'zn-pill', title: 'Невидимый триггер (legsColor=1)' }, '[]')
            : h('img', { class: 'zn-mini-spr', src: znSpriteUrl(info.charID, info.gfxFrom, info.legsColor, info.subtype) }),
          h('span', { class: 'zn-iname' }, '★ ' + info.name),
          !info.visible ? h('span', { class: 'zn-pill warn', title: info.legsColor === 1 ? 'legsColor=1 (невидимый)' : 'За пределами карты' }, info.legsColor === 1 ? 'триггер' : 'вне карты') : null,
          h('span', { class: 'zn-pill' }, `st=${info.state}`),
          dial !== '' && dial !== '-1' ? h('span', { class: 'zn-pill' }, `d=${dial}`) : null,
          route !== '' && route !== '0' && route !== '-1' ? h('span', { class: 'zn-pill' }, `rt=${route}`) : null);
      }) : h('div', { class: 'zn-hint' }, 'В этой миссии нет NPC на выбранном уровне')),
      znRenderMissionNpcInspector());
  }

  // Список фоновых NPC + инспектор выбранного NPC
  const vis = znVisibleNpcs();
  const npcsBox = h('section', { class: 'zn-card' },
    h('div', { class: 'zn-card-h' },
      h('b', null, `Фоновые NPC (${vis.length})`),
      h('button', { class: 'btn small', onclick: () => { ZN.tool = 'placeNpc'; znRender(); znPaint(); } }, '+ Поставить на карту')),
    h('div', { class: 'zn-list' }, vis.length ? vis.map(({ n, idx }) => {
      const conflict = znNpcConflict(n, occ);
      const modeNames = ['отрисовка', 'интеракции', 'диалог (загл.)', 'ходьба'];
      return h('div', {
        class: 'zn-item' + (idx === ZN.selNpcIdx ? ' on' : '') + (conflict ? ' warn' : ''),
        onclick: () => {
          ZN.selNpcIdx = idx;
          ZN.selMisNpc = -1;
          const pt = znNpcStartPx(n);
          znFocusRect(pt.x - 40, pt.y - 40, pt.x + 40, pt.y + 40);
          znRender();
        }
      },
        h('img', { class: 'zn-mini-spr', src: znSpriteUrl(n.charID, n.gfxFrom, n.legsColor, n.subtype) }),
        h('span', { class: 'zn-iname' }, znNpcLabel(n)),
        n.keepAlways ? h('span', { title: 'Не удалять' }, '📌') : null,
        conflict ? h('span', { class: 'zn-pill warn', title: conflict }, '⚠') : null,
        h('span', { class: 'zn-pill' }, modeNames[n.state] || `st=${n.state}`),
        h('span', { class: 'zn-slots' }, ZN_SLOTS.filter(s => n.timeMask & s.bit).map(s => s.short).join('') || '—'));
    }) : h('div', { class: 'zn-hint' }, 'Нет фоновых NPC под выбранный фильтр времени суток')),
    znRenderNpcInspector(occ));

  return h('aside', { class: 'zn-left' }, schedBox, zonesBox, misBox, npcsBox);
}

function znRenderMissionNpcInspector() {
  const list = znMisList();
  const npc = (ZN.missionId >= 0 && ZN.selMisNpc >= 0) ? list[ZN.selMisNpc] : null;
  if (!npc) return null;
  const info = znMisNpcInfo(npc);
  if (info.level !== ZN.level) return null;

  const CORE_KEYS = new Set([
    'type', 'name', 'spawnType', 'width', 'height',
    'NAME', 'x', 'y', 'level', 'turn',
    'charID', 'gfxFrom', 'legsColor', 'subtype', 'num',
    'state', 'dial', 'route', 'speed', 'portTo', 'switch2dial', 'needGlobal', 'setglobal', 'goneAtGlobal',
    'aboveFront',
  ]);

  const numField = (lbl, key, defVal, opts = {}) => h('label', { class: 'zn-num' },
    h('span', null, lbl),
    h('input', {
      type: 'number',
      value: znMInt(npc, key, defVal),
      onchange: e => {
        const val = parseInt(e.target.value, 10);
        znMSet(npc, key, Number.isNaN(val) ? defVal : val);
        if (key === 'level' && val !== ZN.level) ZN.selMisNpc = -1;
        znRender(); znPaint();
        if (opts.retitle) znUpdateSaveBtn();
      }
    }));

  const extraProps = (npc.props || []).filter(p => !CORE_KEYS.has(p.k));

  return h('div', { class: 'zn-insp' },
    h('div', { class: 'zn-insp-h' },
      info.legsColor === 1
        ? h('div', { class: 'zn-mini-spr big', style: 'display:flex;align-items:center;justify-content:center;color:#ffb347;font-weight:bold' }, '[]')
        : h('img', { class: 'zn-mini-spr big', src: znSpriteUrl(info.charID, info.gfxFrom, info.legsColor, info.subtype) }),
      h('div', { style: 'min-width:0;flex:1' },
        h('div', null, h('b', null, '★ ' + info.name)),
        h('div', { class: 'zn-hint' }, npc.objIdx !== null && npc.objIdx !== undefined ? `объект #${npc.objIdx}` : 'новый объект миссии'))),
    h('label', { class: 'zn-fld' }, 'NAME (метка актёра)',
      h('input', {
        type: 'text',
        value: znMProp(npc, 'NAME', ''),
        placeholder: 'Имя объекта',
        oninput: e => { znMSet(npc, 'NAME', e.target.value); znUpdateSaveBtn(); znPaint(); }
      })),
    h('div', { class: 'zn-row' },
      numField('X (px)', 'x', 0),
      numField('Y (px)', 'y', 0),
      h('label', { class: 'zn-num' }, h('span', null, 'Поворот'),
        h('select', { onchange: e => { znMSet(npc, 'turn', e.target.value); znPaint(); znUpdateSaveBtn(); } },
          h('option', { value: '0', selected: info.turn === 0 }, '← Влево (0)'),
          h('option', { value: '1', selected: info.turn === 1 }, '→ Вправо (1)')))),
    h('label', { class: 'zn-fld' }, 'Уровень (level)',
      h('select', {
        onchange: e => {
          znMSet(npc, 'level', e.target.value);
          znEnsureValidSelection();
          znRender(); znPaint();
        }
      }, ZN.ref.levels.map(l => h('option', { value: String(l.level), selected: l.level === info.level }, l.title)))),
    h('div', { class: 'zn-row' },
      numField('charID', 'charID', 0),
      numField('gfxFrom', 'gfxFrom', -1),
      numField('legsColor', 'legsColor', 0),
      numField('subtype', 'subtype', 0),
      numField('num', 'num', 8)),
    h('div', { class: 'zn-row' },
      numField('state', 'state', 0),
      numField('dial', 'dial', -1),
      numField('route', 'route', 0),
      numField('speed', 'speed', 10),
      numField('portTo', 'portTo', 0)),
    h('div', { class: 'zn-row' },
      numField('switch2dial', 'switch2dial', -1),
      numField('needGlobal', 'needGlobal', -1),
      numField('setglobal', 'setglobal', 0),
      numField('goneAtGlobal', 'goneAtGlobal', -1)),
    h('label', { class: 'zn-chk', title: 'priority = 1: рисовать поверх переднего плана (BG1), но ниже UI (BG0)' },
      h('input', {
        type: 'checkbox', checked: znMInt(npc, 'aboveFront', 0) !== 0,
        onchange: e => {
          if (e.target.checked) znMSet(npc, 'aboveFront', '1');
          else znMDel(npc, 'aboveFront');
          znRender(); znPaint();
        }
      }), 'Поверх фронтграунда (aboveFront)'),
    h('div', { class: 'zn-sub' },
      h('div', { class: 'zn-card-h' },
        h('span', { class: 'zn-hint' }, `Доп. свойства (${extraProps.length})`),
        h('button', {
          class: 'btn small',
          onclick: () => {
            const k = prompt('Имя свойства (например: hikeSlot, followSlot, collision, solid, talkAtGlobal, talkDial, areAway):');
            if (!k || !k.trim()) return;
            znMSet(npc, k.trim(), '0');
            znRender();
          }
        }, '+ Свойство')),
      extraProps.length ? h('div', { class: 'zn-kv-list' }, extraProps.map(p => h('div', { class: 'zn-kv-row' },
        h('input', { type: 'text', value: p.k, onchange: e => { const nk = e.target.value.trim(); if (nk) { p.k = nk; znUpdateSaveBtn(); znRender(); } } }),
        h('input', { type: 'text', value: p.v, oninput: e => { p.v = e.target.value; znUpdateSaveBtn(); } }),
        h('button', { class: 'btn small ghost', title: 'Удалить свойство', onclick: () => { npc.props = npc.props.filter(x => x !== p); znRender(); znPaint(); } }, '✕')))) : null),
    h('div', { class: 'zn-row' },
      h('button', {
        class: 'btn small',
        onclick: () => {
          const p = ZN.ref.presets.find(x => x.key === ZN.selPresetKey);
          if (!p) return;
          znMSet(npc, 'charID', p.charID);
          znMSet(npc, 'gfxFrom', p.gfxFrom);
          znMSet(npc, 'legsColor', p.legsColor);
          znMSet(npc, 'subtype', p.subtype);
          znMSet(npc, 'num', p.num);
          znRender(); znPaint();
        }
      }, 'Заменить вид из каталога'),
      h('button', {
        class: 'btn small danger',
        onclick: () => {
          list.splice(ZN.selMisNpc, 1);
          ZN.selMisNpc = -1;
          znRender(); znPaint();
        }
      }, '🗑 Удалить')));
}

function znRenderNpcInspector(occ) {
  const n = (ZN.selNpcIdx >= 0 && ZN.model.npcs[ZN.selNpcIdx] && ZN.model.npcs[ZN.selNpcIdx].level === ZN.level)
    ? ZN.model.npcs[ZN.selNpcIdx] : null;
  if (!n) return null;
  const preset = znPresetForNpc(n);
  const canInteract = preset ? preset.hasProfile : (n.charID > 0 && n.charID < 39);
  const canWalk = preset ? preset.canWalk : false;
  const conflict = znNpcConflict(n, occ);

  const numIn = (lbl, val, onCh) => h('label', { class: 'zn-num' },
    h('span', null, lbl),
    h('input', { type: 'number', value: val, onchange: e => { onCh(parseInt(e.target.value, 10) || 0); znRender(); znPaint(); } }));

  return h('div', { class: 'zn-insp' },
    h('div', { class: 'zn-insp-h' },
      h('img', { class: 'zn-mini-spr big', src: znSpriteUrl(n.charID, n.gfxFrom, n.legsColor, n.subtype) }),
      h('div', null,
        h('div', null, h('b', null, znNpcLabel(n))),
        h('div', { class: 'zn-hint' }, `cid=${n.charID} · gfx=${n.gfxFrom} · lc=${n.legsColor} · sub=${n.subtype} · num=${n.num}`))),
    conflict ? h('div', { class: 'zn-warn-box' }, '⚠ ' + conflict) : null,
    h('div', { class: 'zn-row' },
      numIn('X (px)', n.x, v => { n.x = v; }),
      numIn('Y (px)', n.y, v => { n.y = v; }),
      h('label', { class: 'zn-num' }, h('span', null, 'Поворот'),
        h('select', { onchange: e => { n.turn = parseInt(e.target.value, 10); znPaint(); znUpdateSaveBtn(); } },
          h('option', { value: 0, selected: n.turn === 0 }, '← Влево'),
          h('option', { value: 1, selected: n.turn === 1 }, '→ Вправо')))),
    h('label', { class: 'zn-fld' }, 'Режим поведения',
      h('select', {
        onchange: e => {
          n.state = parseInt(e.target.value, 10);
          znRender(); znPaint();
        }
      },
        h('option', { value: 0, selected: n.state === 0 }, '0 — Просто отрисовка'),
        h('option', { value: 1, selected: n.state === 1, disabled: !canInteract },
          canInteract ? '1 — Взаимодействия' : '1 — Взаимодействия (недоступно: нет профиля)'),
        h('option', { value: 2, selected: n.state === 2 }, '2 — Диалог (заглушка на будущее)'),
        h('option', { value: 3, selected: n.state === 3, disabled: !canWalk },
          canWalk ? '3 — Ходьба по маршруту' : '3 — Ходьба (нет анимации ходьбы)'))),
    n.state === 2 ? h('div', { class: 'zn-note' },
      'Заглушка: диалоги для фоновых NPC пока не подключены и не будут вызывать миссионные диалоги. Детали — в docs/.') : null,
    n.state === 3 ? znRenderRouteEditor(n) : null,
    h('div', { class: 'zn-fld' }, h('span', null, 'Время появления на уровне:'),
      h('div', { class: 'zn-checks' }, ZN_SLOTS.map(s => h('label', { class: 'zn-chk' },
        h('input', {
          type: 'checkbox', checked: !!(n.timeMask & s.bit),
          onchange: e => { n.timeMask = e.target.checked ? (n.timeMask | s.bit) : (n.timeMask & ~s.bit); znRender(); znPaint(); }
        }), s.name)))),
    h('label', { class: 'zn-chk', title: 'Спаунится в своё время всегда, игнорируя занятость зоны' },
      h('input', {
        type: 'checkbox', checked: !!n.keepAlways,
        onchange: e => { n.keepAlways = e.target.checked; znRender(); znPaint(); }
      }), 'Не удалять (игнорировать занятость зоны)'),
    h('label', { class: 'zn-chk', title: 'priority = 1: рисовать поверх переднего плана (BG1), но ниже UI (BG0)' },
      h('input', {
        type: 'checkbox', checked: !!n.aboveFront,
        onchange: e => { n.aboveFront = e.target.checked; znRender(); znPaint(); }
      }), 'Поверх фронтграунда (aboveFront)'),
    h('div', { class: 'zn-row' },
      h('button', {
        class: 'btn small',
        onclick: () => {
          const p = ZN.ref.presets.find(x => x.key === ZN.selPresetKey);
          if (!p) return;
          n.charID = p.charID; n.gfxFrom = p.gfxFrom; n.legsColor = p.legsColor; n.subtype = p.subtype; n.num = p.num;
          if (n.state === 1 && !p.hasProfile) n.state = 0;
          if (n.state === 3 && !p.canWalk) n.state = 0;
          znRender(); znPaint();
        }
      }, 'Заменить на пресет из каталога'),
      h('button', {
        class: 'btn small danger',
        onclick: () => { ZN.model.npcs.splice(ZN.selNpcIdx, 1); ZN.selNpcIdx = -1; znRender(); znPaint(); }
      }, '🗑 Удалить')));
}

function znRenderRouteEditor(n) {
  const curVal = n.route >= 0 ? `${n.ambientRoute ? 'amb' : 'leg'}:${n.route}` : '';
  const opts = [
    h('option', { value: '' }, '— выберите маршрут —'),
    ...ZN.model.routes.map((r, i) => h('option', { value: `amb:${i}`, selected: curVal === `amb:${i}` }, `[Фон #${i}] ${r.name} (${r.points.length} тчк)`)),
    ...ZN.ref.legacyRoutes.map(r => h('option', { value: `leg:${r.idx}`, selected: curVal === `leg:${r.idx}` }, `[Общий] ${r.name}`)),
  ];
  const pts = n.route >= 0 ? znRoutePointsFor(n) : [];
  const curWp = Number(n.startWp) || 0;
  const ambRt = (n.ambientRoute && n.route >= 0) ? ZN.model.routes[n.route] : null;
  return h('div', { class: 'zn-sub' },
    h('div', { class: 'zn-row', style: 'flex-wrap:nowrap' },
      h('select', {
        style: 'flex:1;min-width:0',
        onchange: e => {
          const v = e.target.value;
          if (!v) { n.route = -1; n.portTo = 0; n.startWp = 0; znRender(); znPaint(); return; }
          const [kind, idStr] = v.split(':');
          const id = parseInt(idStr, 10);
          n.ambientRoute = kind === 'amb' ? 1 : 0;
          n.route = id;
          if (kind === 'amb') {
            const rt = ZN.model.routes[id];
            n.portTo = rt ? rt.points.length : 0;
          } else {
            const rt = ZN.ref.legacyRoutes[id];
            n.portTo = rt ? rt.portTo : 0;
          }
          const nextPts = znRoutePointsFor(n);
          znApplyNpcStartWp(n, nextPts.length ? nextPts[0].wp : 0);
          znRender(); znPaint();
        }
      }, opts),
      h('button', {
        class: 'btn small',
        title: 'Создать новый фоновый маршрут',
        onclick: () => znCreateAmbientRoute(n)
      }, '+')),
    pts.length ? h('label', { class: 'zn-fld' }, 'Первая точка персонажа',
      h('select', {
        onchange: e => {
          znApplyNpcStartWp(n, parseInt(e.target.value, 10) || 0);
          znRender(); znPaint();
        }
      }, pts.map(pt => h('option', {
        value: pt.wp,
        selected: pt.wp === curWp,
      }, `т.${pt.wp} — клетка (${pt.x}, ${pt.y})`)))) : null,
    h('label', { class: 'zn-num' }, h('span', null, 'Скорость'),
      h('input', { type: 'number', min: 1, max: 60, value: n.speed || 10, onchange: e => { n.speed = Math.max(1, parseInt(e.target.value, 10) || 10); znUpdateSaveBtn(); } })),
    ambRt ? h('div', null,
      h('div', { class: 'zn-row' },
        h('input', {
          type: 'text', value: ambRt.name, placeholder: 'Название маршрута',
          oninput: e => { ambRt.name = e.target.value; znUpdateSaveBtn(); }
        }),
        h('button', { class: 'btn small', onclick: () => { ZN.tool = 'routePt'; znRender(); } }, '〰 Точки на карте')),
      h('div', { class: 'zn-rects' }, ambRt.points.map((pt, pi) => h('div', { class: 'zn-rect-row' },
        h('span', null, `т.${pi}: (${pt.x}, ${pt.y})`),
        h('div', { class: 'zn-row' },
          h('button', {
            class: 'chip' + (pi === curWp ? ' on' : ''),
            title: 'Начинать ходьбу с этой точки',
            onclick: () => { znApplyNpcStartWp(n, pi); znRender(); znPaint(); }
          }, pi === curWp ? 'Старт ✓' : 'Старт'),
          h('button', {
            class: 'btn small ghost',
            onclick: () => {
              ambRt.points.splice(pi, 1);
              n.portTo = ambRt.points.length;
              let nextWp = curWp;
              if (pi < nextWp) nextWp--;
              if (nextWp >= ambRt.points.length) nextWp = Math.max(0, ambRt.points.length - 1);
              znApplyNpcStartWp(n, nextWp);
              znRender(); znPaint();
            }
          }, '✕')))))) : null);
}

function znRenderCatalog() {
  const q = ZN.presetSearch.trim().toLowerCase();
  const list = ZN.ref.presets.filter(p => {
    if (ZN.presetFilter === 'profile' && !p.hasProfile) return false;
    if (ZN.presetFilter === 'noprofile' && p.hasProfile) return false;
    if (ZN.presetFilter === 'walk' && !p.canWalk) return false;
    if (!q) return true;
    return p.label.toLowerCase().includes(q) || String(p.charID) === q || p.key.includes(q);
  });

  return h('aside', { class: 'zn-cat' },
    h('div', { class: 'zn-card-h' }, h('b', null, `Каталог пресетов (${list.length}/${ZN.ref.presets.length})`)),
    ZN.missionId >= 0 ? h('div', { class: 'zn-seg zn-seg-full' },
      h('button', {
        class: 'chip' + (ZN.tool !== 'placeMisNpc' ? ' on' : ''),
        onclick: () => { ZN.tool = 'placeNpc'; znRender(); znPaint(); },
      }, '🧑 Фоновый'),
      h('button', {
        class: 'chip' + (ZN.tool === 'placeMisNpc' ? ' on' : ''),
        onclick: () => { ZN.tool = 'placeMisNpc'; znRender(); znPaint(); },
      }, '★ В миссию')) : null,
    h('input', {
      type: 'search', placeholder: 'Поиск имени или charID…', value: ZN.presetSearch,
      oninput: e => { ZN.presetSearch = e.target.value; const s = e.target.selectionStart; znRender(); const inp = $('.zn-cat input'); if (inp) { inp.focus(); inp.setSelectionRange(s, s); } }
    }),
    h('div', { class: 'zn-seg' }, [
      ['all', 'Все'], ['profile', 'С профилем'], ['noprofile', 'Без профиля'], ['walk', 'Ходячие'],
    ].map(([k, lbl]) => h('button', {
      class: 'chip' + (ZN.presetFilter === k ? ' on' : ''),
      onclick: () => { ZN.presetFilter = k; znRender(); },
    }, lbl))),
    h('div', { class: 'zn-cat-grid' }, list.map(p => h('div', {
      class: 'zn-preset' + (p.key === ZN.selPresetKey ? ' on' : ''),
      title: `${p.label}\ncharID=${p.charID}, gfxFrom=${p.gfxFrom}, legsColor=${p.legsColor}, subtype=${p.subtype}, num=${p.num}\n${p.profileNote || 'Профиль есть'}\n${p.walkNote || 'Ходьба поддерживается'}`,
      onclick: () => { ZN.selPresetKey = p.key; ZN.tool = (ZN.tool === 'placeMisNpc' && ZN.missionId >= 0) ? 'placeMisNpc' : 'placeNpc'; znRender(); znPaint(); }
    },
      h('img', { src: znSpriteUrl(p.charID, p.gfxFrom, p.legsColor, p.subtype) }),
      h('div', { class: 'zn-p-meta' },
        h('div', { class: 'zn-p-name' }, p.label),
        h('div', { class: 'zn-p-badges' },
          h('span', { class: 'zn-pill' }, `#${p.charID}`),
          p.hasProfile ? h('span', { class: 'zn-pill ok', title: 'Доступны взаимодействия' }, '💬') : h('span', { class: 'zn-pill', title: 'Нет профиля' }, '🚫'),
          p.canWalk ? h('span', { class: 'zn-pill ok', title: 'Есть ходьба' }, '🚶') : null))))));
}

function znRender() {
  const root = $('#zones');
  if (!ZN.model || !ZN.ref) return;
  const prevCatGrid = root.querySelector('.zn-cat-grid');
  const prevCat = root.querySelector('.zn-cat');
  const prevLeft = root.querySelector('.zn-left');
  const scrollState = {
    catGrid: prevCatGrid ? prevCatGrid.scrollTop : 0,
    cat: prevCat ? prevCat.scrollTop : 0,
    left: prevLeft ? prevLeft.scrollTop : 0,
    lists: [...root.querySelectorAll('.zn-list')].map(el => el.scrollTop),
  };
  const occ = znMissionOccupancy();
  const mapPanel = h('div', { class: 'zn-center' },
    h('div', { class: 'zn-map-wrap', id: 'znMapWrap' }, h('canvas', { id: 'znMap' })),
    h('div', { class: 'zn-bar' },
      h('span', { id: 'znMapHover', class: 'zn-hint' }, 'Наведите на карту · колёсико — масштаб, перетаскивание — сдвиг'),
      h('div', { class: 'spacer' }),
      h('span', { id: 'znZoom', class: 'zn-hint' }, '100%')));
  root.innerHTML = '';
  root.append(h('div', { class: 'zn-wrap' },
    znRenderHead(),
    h('div', { class: 'zn-body' },
      znRenderLeftPanel(occ),
      mapPanel,
      znRenderCatalog())));
  const nextCatGrid = root.querySelector('.zn-cat-grid');
  const nextCat = root.querySelector('.zn-cat');
  const nextLeft = root.querySelector('.zn-left');
  if (nextCatGrid) nextCatGrid.scrollTop = scrollState.catGrid;
  if (nextCat) nextCat.scrollTop = scrollState.cat;
  if (nextLeft) nextLeft.scrollTop = scrollState.left;
  const nextLists = root.querySelectorAll('.zn-list');
  nextLists.forEach((el, i) => {
    if (i < scrollState.lists.length) el.scrollTop = scrollState.lists[i];
  });
  znBindCanvas();
  znPaint();
}
