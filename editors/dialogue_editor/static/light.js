// ============================================================ Вкладка «Свет»: помещения (light_profiles.cpp) и улица / лес / библиотека (time_weather_manager.cpp)
// Помещения: опорные точки по времени суток (цвет света, сила, доля солнца, доля неба) + реакция на облачность.
// Улица: 4 погодные таблицы (ясно/облачно × сухо/гроза) по 2 часа (00:00..24:00).
// Лес (ведьмы): розовый/фиолетовый свет в поселении ведьм по времени суток + градиентная карта (тени/светлые).
// Библиотека: светло-бирюзовая склянка и волшебный синий экстракт Яны (один цвет + градиентная карта).
// Превью перекрашивает настоящую карту теми же целочисленными формулами, что и игра (time_weather_manager.cpp).

const LI = dataTab({
  id: 'light', root: '#light', what: 'правки света', saved: 'Свет сохранён',
  render: () => liRender(),
  ingest: () => {
    const fixed = ['levels', ...(LI.m.street ? ['street'] : []), ...(LI.m.witch ? ['witch'] : []), ...(LI.m.library ? ['library'] : [])];
    if (!fixed.includes(LI.sub) && !LI.m.profiles.some(p => p.id === LI.sub)) {
      LI.sub = (LI.m.profiles[0] || {}).id || 'levels';
    }
  },
  prepare: m => {
    m.profiles.forEach(p => p.keys.sort((a, b) => a.min - b.min));
    if (m.street) Object.values(m.street).forEach(rows => liSyncMidnight(rows));
    if (m.witch) ['atm', 'sh', 'hi'].forEach(k => liSyncMidnight(m.witch[k]));
    return m;
  },
  touched: () => liPaint(),
}, {
  sub: store.get('li.sub', 'room'),
  min: store.get('li.min', 1200),
  cloud: 0,
  rain: 0,
  streetTab: store.get('li.streetTab', 'atm'),
  witchPct: 100,
  libMode: 1,
  libPct: 100,
  map: {}, img: null, imgKey: '', loading: '',
});

const LI_FIELDS = [
  ['amt', 'сила', 'Насколько подтянуть цвета к цвету света, %'],
  ['sun', 'солнце', 'Доля солнечного света (0 — лампы, 100 — солнце из окна): только его гасят тучи, %'],
  ['sky', 'небо', 'Подмес текущего цвета неба (окна транспорта), %'],
];
const LI_STREET_TABS = [
  ['atm', '☀ Ясно, сухо', 0, 0],
  ['atmCloudy', '☁ Облачно, сухо', 100, 0],
  ['stormAtm', '⛈ Гроза, ясно', 0, 300],
  ['stormAtmCloudy', '🌧 Гроза, облачно', 100, 300],
];

const liDiv = (a, b) => Math.trunc(a / b);                 // как «/» в C
const liLerp = (a, b, t) => a + liDiv((b - a) * t, 100);
const liClamp5 = v => Math.max(0, Math.min(31, v));
const liHHMM = m => `${String(Math.floor(m / 60)).padStart(2, '0')}:${String(m % 60).padStart(2, '0')}`;
const liParseHHMM = s => { const k = /^(\d{1,2}):?(\d{2})$/.exec(s.trim()); return k ? Math.min(1440, +k[1] * 60 + +k[2]) : null; };
const li5to8 = v => Math.round(liClamp5(v) * 255 / 31);
const liHex = (r, g, b) => '#' + [r, g, b].map(v => li5to8(v).toString(16).padStart(2, '0')).join('');
const liProfile = () => LI.m && LI.m.profiles.find(p => p.id === LI.sub);
const liRainName = r => r <= 0 ? 'сухо' : r < 150 ? 'грибной' : r < 250 ? 'дождь' : 'гроза';
const liDivPct = s => s > 0 ? Math.round(100 / s) + '%' : '';

function liSyncMidnight(rows) {
  if (!rows || rows.length !== 13) return;
  const a = rows[0], b = rows[12];
  ['r', 'g', 'b', 's', 'c'].forEach(k => { b[k] = a[k]; });
}

function liMode() {
  if (!LI.m) return null;
  if (LI.sub === 'street' && LI.m.street) return 'street';
  if (LI.sub === 'witch' && LI.m.witch) return 'witch';
  if (LI.sub === 'library' && LI.m.library) return 'library';
  return liProfile() ? 'profile' : null;
}

// ---- формула игры: помещения и небо
function liSky(min, cloud) {
  const sky = LI.st.sky || {};
  if (!sky.clear || !sky.cloudy) return [0, 0, 0];
  const hour = Math.floor(min / 60) % 24, t = liDiv((min % 60) * 100, 60);
  const ch = (tab, k) => { const c = tab[k][2]; return [c & 31, (c >> 5) & 31, (c >> 10) & 31]; };
  const a0 = ch(sky.clear, hour), a1 = ch(sky.clear, hour + 1), b0 = ch(sky.cloudy, hour), b1 = ch(sky.cloudy, hour + 1);
  return [0, 1, 2].map(i => liLerp(liLerp(a0[i], a1[i], t), liLerp(b0[i], b1[i], t), cloud));
}

function liLight(P, min, cloud) {
  const L = { r: 0, g: 0, b: 0, amt: 0, desat: 0, sr: 0, sg: 0, sb: 0, sky: 0 };
  const K = P.keys;
  if (K.length < 2) return L;
  const m = min % 1440;
  let k = 0;
  while (k + 2 < K.length && K[k + 1].min <= m) k++;
  const A = K[k], B = K[k + 1], span = B.min - A.min;
  const t = Math.min(100, span > 0 ? liDiv((m - A.min) * 100, span) : 0);
  L.r = liLerp(A.r, B.r, t); L.g = liLerp(A.g, B.g, t); L.b = liLerp(A.b, B.b, t);
  L.amt = liLerp(A.amt, B.amt, t); L.sky = liLerp(A.sky, B.sky, t);
  const sun = liLerp(A.sun, B.sun, t);
  const cloudSun = liDiv(cloud * sun, 100);
  L.amt -= liDiv(L.amt * cloudSun * P.cloudSunCut, 10000);
  L.desat = liDiv(cloudSun * P.cloudDesat, 100);
  if (L.amt < 0) L.amt = 0;
  if (L.sky) [L.sr, L.sg, L.sb] = liSky(m, cloud);
  return L;
}

function liColor(r, g, b, L) {   // 5-битные компоненты
  if (L.desat) {
    const l = (r * 5 + g * 9 + b * 2) >> 4;
    r += liDiv((l - r) * L.desat, 100); g += liDiv((l - g) * L.desat, 100); b += liDiv((l - b) * L.desat, 100);
  }
  r += liDiv((L.r - r) * L.amt, 100); g += liDiv((L.g - g) * L.amt, 100); b += liDiv((L.b - b) * L.amt, 100);
  if (L.sky) { r += liDiv((L.sr - r) * L.sky, 100); g += liDiv((L.sg - g) * L.sky, 100); b += liDiv((L.sb - b) * L.sky, 100); }
  return [liClamp5(r), liClamp5(g), liClamp5(b)];
}

// ---- формула игры: улица, лес (ведьмы), библиотека (пыльца)
function liAtmVal(tab, min) {
  const hour = Math.floor(min / 60) % 24;
  const aa = Math.floor(hour / 2);
  const frac = Math.trunc((min % 120) / 3);
  const A = tab[aa], B = tab[(aa + 1) % 13];
  const ip = k => Math.trunc(((B[k] - A[k]) * frac) / 40) + A[k];
  return { r: ip('r'), g: ip('g'), b: ip('b'), s: ip('s'), c: ip('c') };
}

function liWeatherAmbient(min, cloud, rain) {
  const st = LI.m.street;
  const p00 = liAtmVal(st.atm, min), p01 = liAtmVal(st.atmCloudy, min);
  const p10 = liAtmVal(st.stormAtm, min), p11 = liAtmVal(st.stormAtmCloudy, min);
  const out = {};
  for (const k of ['r', 'g', 'b', 's', 'c']) {
    const top = p00[k] + liDiv((p10[k] - p00[k]) * rain, 300);
    const bot = p01[k] + liDiv((p11[k] - p01[k]) * rain, 300);
    out[k] = top + liDiv((bot - top) * cloud, 100);
  }
  const skyCloudy = (LI.st.sky || {}).cloudy;
  if (skyCloudy && rain) {
    const hour = Math.min(23, Math.floor(min / 60));
    const c = skyCloudy[hour][2];
    const sr = c & 31, sg = (c >> 5) & 31, sb = (c >> 10) & 31;
    out.r += liDiv((sr - out.r) * rain, 666);
    out.g += liDiv((sg - out.g) * rain, 666);
    out.b += liDiv((sb - out.b) * rain, 666);
  }
  return out;
}

function liOutdoorState(mode, min, cloud, rain) {
  const A = liWeatherAmbient(min, cloud, rain);
  let gradMix = 0, sh = [0, 0, 0], hi = [0, 0, 0];
  if (mode === 'witch' && LI.m.witch && LI.witchPct > 0) {
    const w = LI.witchPct, W = liAtmVal(LI.m.witch.atm, min);
    A.r += liDiv((W.r - A.r) * w, 100);
    A.g += liDiv((W.g - A.g) * w, 100);
    A.b += liDiv((W.b - A.b) * w, 100);
    A.s += liDiv((W.s - A.s) * w, 100);
    if (A.s < 2) A.s = 2;
    const s = liAtmVal(LI.m.witch.sh, min), h2 = liAtmVal(LI.m.witch.hi, min);
    sh = [s.r, s.g, s.b]; hi = [h2.r, h2.g, h2.b];
    gradMix = liDiv(LI.m.witch.gradMax * w, 100);
  } else if (mode === 'library' && LI.m.library && LI.libPct > 0) {
    const w = LI.libPct, pt = LI.m.library[LI.libMode] || LI.m.library[0];
    A.r += liDiv((pt.wr - A.r) * w, 100);
    A.g += liDiv((pt.wg - A.g) * w, 100);
    A.b += liDiv((pt.wb - A.b) * w, 100);
    A.s += liDiv((pt.ws - A.s) * w, 100);
    if (A.s < 2) A.s = 2;
    sh = [pt.shR, pt.shG, pt.shB]; hi = [pt.hiR, pt.hiG, pt.hiB];
    gradMix = liDiv(pt.gradMax * w, 100);
  }
  const skyCloudy = (LI.st.sky || {}).cloudy;
  let skyAvg = [0, 0, 0];
  if (skyCloudy && rain > 0) {
    const hour = Math.min(23, Math.floor(min / 60));
    for (let k = 0; k < 4; k++) {
      const c = skyCloudy[hour][k];
      skyAvg[0] += c & 31; skyAvg[1] += (c >> 5) & 31; skyAvg[2] += (c >> 10) & 31;
    }
    skyAvg = skyAvg.map(v => Math.trunc(v / 4));
  }
  const factor = (259.0 * (A.c + 31.0)) / (31.0 * (259.0 - A.c));
  return { ...A, factor, rain, cloud, gradMix, sh, hi, skyAvg };
}

function liOutdoorColor(r, g, b, O) {
  const isLightOrig = liDiv(r + g + b, 3) >= 20;
  const wasGreen = !isLightOrig && (g - r >= 2) && (g * 4 > b * 5) && (r < 20);
  const s = O.s || 1;
  r += liDiv(O.r - r, s); g += liDiv(O.g - g, s); b += liDiv(O.b - b, s);
  const tr = v => liClamp5(Math.trunc(v));
  r = tr(O.factor * (r - 16) + 16);
  g = tr(O.factor * (g - 16) + 16);
  b = tr(O.factor * (b - 16) + 16);
  if (O.rain > 0) {
    const amt = liDiv(O.rain, 3);
    if (liDiv(r + g + b, 3) >= 20) {
      const tr2 = O.r + liDiv((O.skyAvg[0] - O.r) * O.cloud, 100);
      const tg2 = O.g + liDiv((O.skyAvg[1] - O.g) * O.cloud, 100);
      const tb2 = O.b + liDiv((O.skyAvg[2] - O.b) * O.cloud, 100);
      r += liDiv((tr2 - r) * amt, 200); g += liDiv((tg2 - g) * amt, 200); b += liDiv((tb2 - b) * amt, 200);
    } else if (wasGreen) {
      const greenness = Math.max(0, Math.min(16, g - liDiv(r + b, 2)));
      const amtG = liDiv(amt * greenness, 16);
      r += liDiv((3 - r) * amtG, 250);
      g -= liDiv(g * amtG, 400);
      g += liDiv((12 - g) * amtG, 500);
      b += liDiv((15 - b) * amtG, 250);
    }
    r = liClamp5(r); g = liClamp5(g); b = liClamp5(b);
  }
  if (O.gradMix > 0) {
    const lum = (r * 5 + g * 9 + b * 2) >> 4;
    const t32 = lum < 8 ? (lum << 2) : 32;
    const gr = O.sh[0] + (((O.hi[0] - O.sh[0]) * t32) >> 5);
    const gg = O.sh[1] + (((O.hi[1] - O.sh[1]) * t32) >> 5);
    const gb = O.sh[2] + (((O.hi[2] - O.sh[2]) * t32) >> 5);
    r += ((gr - r) * O.gradMix) >> 7;
    g += ((gg - g) * O.gradMix) >> 7;
    b += ((gb - b) * O.gradMix) >> 7;
    r = liClamp5(r); g = liClamp5(g); b = liClamp5(b);
  }
  return [r, g, b];
}

// ---- карта для превью: индексы палитры один раз, перекраска — подменой палитры
function liPickMap(preferred) {
  const valid = LI.st.maps.filter(m => m.tileset);
  for (const name of preferred) if (valid.some(m => m.tmx === name)) return name;
  return (valid[0] || {}).tmx || '';
}

function liMapKey() {
  const mode = liMode();
  return mode === 'profile' ? LI.sub : mode;
}

function liMapFor(mode) {
  const key = liMapKey();
  let def;
  if (mode === 'profile') {
    const P = liProfile();
    const lv = P && LI.m.levels.find(l => l.profile === P.id && LI.st.levelMaps[l.level]);
    def = liPickMap([lv ? 'map-' + LI.st.levelMaps[lv.level] + '.tmx' : (P && P.id === 'vehicle' ? 'menu-bus.tmx' : 'map-home.tmx')]);
  } else if (mode === 'witch') {
    def = liPickMap(['map-forest.tmx']);
  } else if (mode === 'library') {
    def = liPickMap(['map-library.tmx']);
  } else {
    def = liPickMap(['map-01.tmx', 'map-town.tmx', 'map-bugor.tmx']);
  }
  return LI.map[key] || store.get('li.map.' + key, def) || def;
}

async function liLoadImg(tmx) {
  const info = LI.st.maps.find(m => m.tmx === tmx);
  if (!info || !info.tileset) { LI.img = null; LI.imgKey = tmx; return; }
  if (LI.imgKey === tmx && LI.img) return;
  LI.loading = tmx;
  try {
    const ts = LI.st.tilesets.find(t => t.bmp === info.tileset) || {};
    const [j, map] = await Promise.all([
      api(`/api/tiles/tileset?bmp=${encodeURIComponent(info.tileset)}&unless=${ts.unless ? 1 : 0}`),
      api(`/api/tiles/map?tmx=${encodeURIComponent(tmx)}`)]);
    const raw = Uint8Array.from(atob(j.tiles), c => c.charCodeAt(0));
    const layers = map.layers.filter(l => !l.walls);
    const W = Math.max(...layers.map(l => l.w)) * 8, H = Math.max(...layers.map(l => l.h)) * 8;
    const idx = new Uint8Array(W * H);
    layers.forEach((Ly, li) => {
      for (let y = 0; y < Ly.h; y++) for (let x = 0; x < Ly.w; x++) {
        const r = Ly.data[y * Ly.w + x];
        if (li > 0 && r === 0) continue;
        const e = j.opt[r];
        if (e === undefined) continue;
        const oi = e & 1023, orient = e >> 10;
        if (oi >= j.optCount) continue;
        for (let yy = 0; yy < 8; yy++) {
          const sy = (orient & 2) ? 7 - yy : yy;
          for (let xx = 0; xx < 8; xx++) {
            const sx = (orient & 1) ? 7 - xx : xx;
            const c = raw[oi * 64 + sy * 8 + sx];
            if (li > 0 && c === 0) continue;
            idx[(y * 8 + yy) * W + x * 8 + xx] = c;
          }
        }
      }
    });
    LI.img = { W, H, idx, pal: j.pal.map(([r, g, b]) => [r >> 3, g >> 3, b >> 3]) };
    LI.ox = (W - 480) / 2; LI.oy = (H - 320) / 2;   // начинаем с середины карты
    LI.imgKey = tmx;
  } catch (e) {
    LI.img = null; LI.imgKey = tmx; toast('Превью: ' + e.message, 'err');
  } finally { LI.loading = ''; }
}

function liPaintStrip(mode) {
  const cv = $('#liStrip');
  if (!cv) return;
  const g = cv.getContext('2d');
  const P = mode === 'profile' ? liProfile() : null;
  for (let x = 0; x < 288; x++) {
    const m = x * 5;
    if (mode === 'profile' && P) {
      const [r, gg, b] = liColor(16, 16, 16, liLight(P, m, LI.cloud));
      g.fillStyle = liHex(r, gg, b); g.fillRect(x, 0, 1, 14);
    } else {
      const O = liOutdoorState(mode, m, LI.cloud, LI.rain);
      if (O.gradMix > 0) {
        const [r0, g0, b0] = liOutdoorColor(8, 8, 8, O);
        const [r1, g1, b1] = liOutdoorColor(24, 24, 24, O);
        g.fillStyle = liHex(r0, g0, b0); g.fillRect(x, 0, 1, 7);
        g.fillStyle = liHex(r1, g1, b1); g.fillRect(x, 7, 1, 7);
      } else {
        const [r, gg, b] = liOutdoorColor(16, 16, 16, O);
        g.fillStyle = liHex(r, gg, b); g.fillRect(x, 0, 1, 14);
      }
    }
  }
  g.fillStyle = '#fff'; g.fillRect(Math.floor(LI.min / 5), 0, 1, 14);
}

function liPaint() {
  const mode = liMode();
  const cv = $('#liCv');
  if (!mode || !cv) return;
  const P = mode === 'profile' ? liProfile() : null;
  const L = P ? liLight(P, LI.min, LI.cloud) : null;
  const O = !P ? liOutdoorState(mode, LI.min, LI.cloud, LI.rain) : null;

  liPaintStrip(mode);

  const sw = $('#liNow');
  if (sw) {
    sw.innerHTML = '';
    if (L) {
      sw.append(
        h('span', { class: 'li-sw', style: `background:${liHex(L.r, L.g, L.b)}`, title: 'цвет света' }), ` свет ${L.amt}%`,
        L.desat ? ` · −насыщ. ${L.desat}%` : '',
        L.sky ? h('span', null, ' · ', h('span', { class: 'li-sw', style: `background:${liHex(L.sr, L.sg, L.sb)}`, title: 'цвет неба' }), ` небо ${L.sky}%`) : '');
    } else if (O) {
      sw.append(
        h('span', { class: 'li-sw', style: `background:${liHex(O.r, O.g, O.b)}`, title: 'цвет атмосферы' }),
        ` дел. ${O.s} (~${liDivPct(O.s)}) · контр. ${O.c}`,
        O.gradMix > 0 ? h('span', null, ' · градиент ',
          h('span', { class: 'li-sw', style: `background:${liHex(O.sh[0], O.sh[1], O.sh[2])}`, title: 'тени' }),
          h('span', { class: 'li-sw', style: `background:${liHex(O.hi[0], O.hi[1], O.hi[2])}`, title: 'светлые' }),
          ` ${Math.round(O.gradMix * 100 / 128)}%`) : '');
    }
  }

  const I = LI.img;
  if (!I) { cv.width = 1; cv.height = 1; return; }
  const pal = new Uint32Array(256);
  I.pal.forEach(([r, g, b], k) => {
    const [R, G, B] = L ? liColor(r, g, b, L) : liOutdoorColor(r, g, b, O);
    pal[k] = 0xFF000000 | (li5to8(B) << 16) | (li5to8(G) << 8) | li5to8(R);
  });
  const vw = Math.min(I.W, 480), vh = Math.min(I.H, 320);
  const ox = Math.max(0, Math.min(I.W - vw, LI.ox | 0)), oy = Math.max(0, Math.min(I.H - vh, LI.oy | 0));
  cv.width = vw; cv.height = vh; cv.style.width = (vw * 2) + 'px'; cv.style.height = (vh * 2) + 'px';
  const g = cv.getContext('2d'), img = g.createImageData(vw, vh), px = new Uint32Array(img.data.buffer);
  for (let y = 0; y < vh; y++) { const row = (y + oy) * I.W + ox; for (let x = 0; x < vw; x++) px[y * vw + x] = pal[I.idx[row + x]]; }
  g.putImageData(img, 0, 0);
}

function liSetMin(m) { LI.min = Math.max(0, Math.min(1439, m)); store.set('li.min', LI.min); LI.render(); }

function liNum(obj, key, lo, hi, after) {
  return h('input', { class: 'gr-in num', type: 'number', min: lo, max: hi, value: obj[key],
    oninput: e => { const v = parseInt(e.target.value, 10); e.target.classList.toggle('bad', !(v >= lo && v <= hi)); if (v >= lo && v <= hi) { obj[key] = v; (after || LI.touch)(); } } });
}

// Общий блок [color picker, R, G, B] с двусторонней синхронизацией
function liRgbCells(obj, keys, lo, hi, tag, after) {
  const [kr, kg, kb] = keys;
  const pick = h('input', { type: 'color', class: 'li-color', 'data-rgb': tag, value: liHex(obj[kr], obj[kg], obj[kb]),
    title: 'Цвет (округляется до 5 бит GBA)',
    oninput: e => {
      const v = e.target.value;
      [obj[kr], obj[kg], obj[kb]] = [1, 3, 5].map(o => Math.round(parseInt(v.substr(o, 2), 16) * 31 / 255));
      $$(`.li-rgb[data-rgb="${tag}"]`).forEach((el, n) => { el.value = [obj[kr], obj[kg], obj[kb]][n]; el.classList.remove('bad'); });
      after ? after() : LI.touch();
    } });
  const nums = keys.map(k => {
    const el = liNum(obj, k, lo, hi, () => {
      const cp = $(`.li-color[data-rgb="${tag}"]`);
      if (cp) cp.value = liHex(obj[kr], obj[kg], obj[kb]);
      after ? after() : LI.touch();
    });
    el.classList.add('li-rgb'); el.dataset.rgb = tag;
    return el;
  });
  return [pick, ...nums];
}

// Общая панель превью справа для всех режимов (помещения, улица, лес, библиотека)
function liRenderPreview(mode, extraCtls, noteText) {
  const tmx = liMapFor(mode), key = liMapKey();
  const showRain = mode !== 'profile';
  const strip = h('canvas', { id: 'liStrip', class: 'li-strip', width: 288, height: 14,
    title: 'Сутки: как перекрашивается картинка. Клик — выбрать время.',
    onclick: e => { const r = e.target.getBoundingClientRect(); liSetMin(Math.round((e.clientX - r.left) / r.width * 288) * 5); } });
  return h('div', { class: 'li-prev' },
    h('div', { class: 'li-ctl' },
      h('label', null, 'время ', h('b', null, liHHMM(LI.min)), ' ',
        h('input', { type: 'range', min: 0, max: 1435, step: 5, value: LI.min,
          oninput: e => { LI.min = +e.target.value; store.set('li.min', LI.min); e.target.previousElementSibling.textContent = liHHMM(LI.min); liPaint(); },
          onchange: () => LI.render() })),
      h('label', null, 'облачность ', h('b', null, LI.cloud + '%'), ' ',
        h('input', { type: 'range', min: 0, max: 100, step: 5, value: LI.cloud,
          oninput: e => { LI.cloud = +e.target.value; e.target.previousElementSibling.textContent = LI.cloud + '%'; liPaint(); },
          onchange: () => LI.render() })),
      showRain ? h('label', null, 'дождь ', h('b', null, `${liRainName(LI.rain)} (${LI.rain})`), ' ',
        h('input', { type: 'range', min: 0, max: 300, step: 25, value: LI.rain,
          oninput: e => { LI.rain = +e.target.value; e.target.previousElementSibling.textContent = `${liRainName(LI.rain)} (${LI.rain})`; liPaint(); },
          onchange: () => LI.render() })) : null),
    extraCtls,
    strip,
    h('div', { class: 'li-ctl' },
      h('select', { class: 'gr-in', onchange: async e => { LI.map[key] = e.target.value; store.set('li.map.' + key, e.target.value); await liLoadImg(e.target.value); LI.render(); } },
        LI.st.maps.filter(m => m.tileset).map(m => h('option', { value: m.tmx, selected: m.tmx === tmx }, m.tmx))),
      h('span', { id: 'liNow', class: 'tl-hint' })),
    LI.loading ? h('div', { class: 'tl-hint' }, 'загружаю ' + LI.loading + '…') : null,
    h('canvas', { id: 'liCv', class: 'li-cv', title: 'Тянуть мышью — двигать карту',
      onmousedown: e => {
        const sx = e.clientX, sy = e.clientY, ox = LI.ox | 0, oy = LI.oy | 0, k = 1 / 2;   // canvas 2×
        const mv = ev => { LI.ox = ox - (ev.clientX - sx) * k; LI.oy = oy - (ev.clientY - sy) * k; liPaint(); };
        const up = () => { removeEventListener('mousemove', mv); removeEventListener('mouseup', up); };
        addEventListener('mousemove', mv); addEventListener('mouseup', up);
      } }),
    h('div', { class: 'tl-hint' }, noteText));
}

// ---- Помещения с окнами и транспорт
function liRenderProfile(P) {
  const lim = LI.st.limits;
  const keyRow = (k, i) => {
    const rgb = liRgbCells(k, ['r', 'g', 'b'], 0, 31, `p${i}`);
    return h('tr', { class: Math.abs(k.min - LI.min) < 1 ? 'on' : '' },
      h('td', null, h('input', { class: 'gr-in li-time', value: liHHMM(k.min), disabled: i === 0 || i === P.keys.length - 1,
        title: i === 0 || i === P.keys.length - 1 ? 'Первая точка — 00:00, последняя — 24:00' : 'ЧЧ:ММ',
        onchange: e => { const v = liParseHHMM(e.target.value); if (v == null) { e.target.classList.add('bad'); return; } k.min = v; P.keys.sort((a, b) => a.min - b.min); LI.render(); } })),
      h('td', null, h('button', { class: 'chip', title: 'Показать это время в превью', onclick: () => liSetMin(Math.min(1439, k.min)) }, '👁')),
      rgb.map(el => h('td', null, el)),
      LI_FIELDS.map(([f]) => h('td', null, liNum(k, f, lim[f][0], lim[f][1]))),
      h('td', null, h('input', { class: 'gr-in li-note', value: k.note || '', oninput: e => { k.note = e.target.value; LI.touch(); } })),
      h('td', null, i > 0 && i < P.keys.length - 1 ? h('button', { class: 'chip', title: 'Удалить точку', onclick: () => { P.keys.splice(i, 1); LI.render(); } }, '✕') : null));
  };
  const addKey = () => {
    const L = liLight(P, LI.min, 0);
    const k = { min: LI.min, r: L.r, g: L.g, b: L.b, amt: L.amt, sun: 100, sky: L.sky, note: '' };
    if (P.keys.some(x => x.min === k.min)) { toast('В это время уже есть точка', 'err'); return; }
    if (P.keys.length >= LI.st.maxKeys) { toast(`Не больше ${LI.st.maxKeys} точек`, 'err'); return; }
    P.keys.push(k); P.keys.sort((a, b) => a.min - b.min); LI.render();
  };
  const used = LI.m.levels.filter(l => l.profile === P.id).map(l => l.level + (l.note ? ` ${l.note}` : ''));
  return h('div', { class: 'li' },
    h('div', { class: 'li-head' },
      h('label', null, 'Название ', h('input', { class: 'gr-in', style: 'width:260px', value: P.title, oninput: e => { P.title = e.target.value; LI.touch(); } })),
      h('label', { title: 'Сколько процентов солнечного света (sun) съедает полная облачность' }, 'тучи гасят солнце, % ', liNum(P, 'cloudSunCut', 0, 100)),
      h('label', { title: 'Насколько полная облачность снимает насыщенность (на солнечной доле); тумана нет' }, 'тучи снимают насыщенность, % ', liNum(P, 'cloudDesat', 0, 100)),
      h('span', { class: 'tl-hint' }, used.length ? 'уровни: ' + used.join(', ') : 'ни один уровень не использует (вкладка «Уровни»)')),
    h('div', { class: 'li-cols' },
      h('div', null,
        h('table', { class: 'gr-phr li-keys' },
          h('tr', null, h('th', null, 'время'), h('th'), h('th', null, 'цвет'), h('th', null, 'R'), h('th', null, 'G'), h('th', null, 'B'),
            LI_FIELDS.map(([, t, tip]) => h('th', { title: tip }, t + ' %')), h('th', null, 'заметка'), h('th')),
          P.keys.map(keyRow)),
        h('div', { style: 'margin-top:6px;display:flex;gap:6px;align-items:center' },
          h('button', { class: 'btn', onclick: addKey }, `+ точка в ${liHHMM(LI.min)}`),
          h('span', { class: 'tl-hint' }, 'Между точками — линейно по минутам. Ячейка: −насыщенность → к цвету света (сила) → к цвету неба (небо).'))),
      liRenderPreview('profile', null, 'Превью — палитра тайлсета карты через формулу игры; спрайты красятся так же.')));
}

// ---- Улица: 4 таблицы погоды (time_weather_manager.cpp)
function liRenderStreet() {
  const lim = LI.st.twLimits;
  const rows = LI.m.street[LI.streetTab];
  const curSlot = Math.floor(LI.min / 120) * 2;
  const tabs = h('div', { class: 'li-subtabs' },
    LI_STREET_TABS.map(([id, label, c, r]) => h('button', {
      class: 'chip' + (LI.streetTab === id ? ' on' : ''),
      onclick: () => { LI.streetTab = id; store.set('li.streetTab', id); LI.render(); },
    }, label)),
    h('button', { class: 'btn small', title: 'Выставить ползунки облачности и дождя в превью под выбранную таблицу',
      onclick: () => { const t = LI_STREET_TABS.find(x => x[0] === LI.streetTab); LI.cloud = t[2]; LI.rain = t[3]; LI.render(); } }, '👁 эту погоду в превью'));

  const rowEl = (row, idx) => {
    const sync = idx === 0 ? () => { liSyncMidnight(rows); LI.touch(); } : null;
    const rgb = liRgbCells(row, ['r', 'g', 'b'], lim.rgb[0], lim.rgb[1], `st${idx}`, sync);
    const sEl = liNum(row, 's', lim.s[0], lim.s[1], () => {
      const hint = $(`#liSpct${idx}`); if (hint) hint.textContent = liDivPct(row.s);
      if (idx === 0) liSyncMidnight(rows);
      LI.touch();
    });
    const cEl = liNum(row, 'c', lim.c[0], lim.c[1], sync);
    return h('tr', { class: idx * 2 === curSlot ? 'on' : '' },
      h('td', { class: 'li-time' }, liHHMM(idx * 120)),
      h('td', null, h('button', { class: 'chip', title: 'Показать этот час в превью', onclick: () => liSetMin(idx * 120) }, '👁')),
      rgb.map(el => h('td', null, el)),
      h('td', null, sEl, h('span', { id: `liSpct${idx}`, class: 'tl-hint', style: 'margin-left:4px' }, liDivPct(row.s))),
      h('td', null, cEl),
      h('td', null, h('input', { class: 'gr-in li-note', value: row.note || '', oninput: e => { row.note = e.target.value; LI.touch(); } })));
  };

  return h('div', { class: 'li' },
    h('div', { class: 'li-head' }, tabs,
      h('span', { class: 'tl-hint' }, 'Сила — делитель в формуле (1 = 100%, 2 = 50%, 5 = 20%, 10 = 10%). 24:00 автоматически равно 00:00.')),
    h('div', { class: 'li-cols' },
      h('div', null,
        h('table', { class: 'gr-phr li-keys' },
          h('tr', null, h('th', null, 'час'), h('th'), h('th', null, 'цвет'), h('th', null, 'R'), h('th', null, 'G'), h('th', null, 'B'),
            h('th', { title: 'Делитель силы окраски: red += (R - red) / s. Меньше число — сильнее свет!' }, 'делитель s'),
            h('th', { title: 'Контраст (-31..100)' }, 'контраст'), h('th', null, 'заметка')),
          rows.slice(0, 12).map(rowEl))),
      liRenderPreview('street', null, 'Превью улицы: билинейная интерполяция по 4 таблицам + дождь (небо на светлых, мокрая листва).')));
}

// ---- Лес: розовый свет поселения ведьм (curLvl == 22)
function liRenderWitch() {
  const lim = LI.st.twLimits, W = LI.m.witch;
  const curSlot = Math.floor(LI.min / 120) * 2;
  const rowEl = idx => {
    const a = W.atm[idx], s = W.sh[idx], hi = W.hi[idx];
    const sync0 = idx === 0 ? () => { ['atm', 'sh', 'hi'].forEach(k => liSyncMidnight(W[k])); LI.touch(); } : null;
    const rgbA = liRgbCells(a, ['r', 'g', 'b'], lim.rgb5[0], lim.rgb5[1], `wa${idx}`, sync0);
    const rgbS = liRgbCells(s, ['r', 'g', 'b'], lim.rgb5[0], lim.rgb5[1], `ws${idx}`, sync0);
    const rgbH = liRgbCells(hi, ['r', 'g', 'b'], lim.rgb5[0], lim.rgb5[1], `wh${idx}`, sync0);
    return h('tr', { class: idx * 2 === curSlot ? 'on' : '' },
      h('td', { class: 'li-time' }, liHHMM(idx * 120)),
      h('td', null, h('button', { class: 'chip', title: 'Показать этот час в превью', onclick: () => liSetMin(idx * 120) }, '👁')),
      rgbA.map(el => h('td', null, el)),
      h('td', null, liNum(a, 's', lim.s[0], lim.s[1], sync0)),
      rgbS.map((el, j) => h('td', { class: j === 0 ? 'li-sep' : '' }, el)),
      rgbH.map((el, j) => h('td', { class: j === 0 ? 'li-sep' : '' }, el)),
      h('td', null, h('input', { class: 'gr-in li-note', style: 'width:130px', value: a.note || '', oninput: e => { a.note = e.target.value; LI.touch(); } })));
  };

  const extra = h('div', { class: 'li-ctl' },
    h('label', { title: 'Близость к поселению ведьм (0% — край леса, 100% — центр зоны)' },
      'поселение ведьм ', h('b', null, LI.witchPct + '%'), ' ',
      h('input', { type: 'range', min: 0, max: 100, step: 5, value: LI.witchPct,
        oninput: e => { LI.witchPct = +e.target.value; e.target.previousElementSibling.textContent = LI.witchPct + '%'; liPaint(); },
        onchange: () => LI.render() })));

  return h('div', { class: 'li' },
    h('div', { class: 'li-head' },
      h('label', { title: 'Максимальная сила градиентной карты в центре зоны (0..128, доля от 128)' },
        'сила градиента (0..128) ',
        liNum(W, 'gradMax', lim.gradMax[0], lim.gradMax[1], () => {
          const gp = $('#liWitchGpct'); if (gp) gp.textContent = `(~${Math.round(W.gradMax * 100 / 128)}%)`;
          LI.touch();
        }),
        h('span', { id: 'liWitchGpct', class: 'tl-hint', style: 'margin-left:6px' }, `(~${Math.round(W.gradMax * 100 / 128)}%)`)),
      h('span', { class: 'tl-hint' }, 'Уровень 22 (map-forest, область 204:112..335:267). Поверх уличного света подмешивается атмосфера ведьм и градиент (тёмные → тени, светлые → блики). 24:00 = 00:00.')),
    h('div', { class: 'li-cols' },
      h('div', null,
        h('table', { class: 'gr-phr li-keys compact' },
          h('tr', null,
            h('th', { rowspan: 2 }, 'час'), h('th', { rowspan: 2 }),
            h('th', { colspan: 5 }, 'Атмосфера (общий оттенок)'),
            h('th', { colspan: 4, class: 'li-sep' }, 'Тени (градиент)'),
            h('th', { colspan: 4, class: 'li-sep' }, 'Светлые (градиент)'),
            h('th', { rowspan: 2 }, 'заметка')),
          h('tr', null,
            ['цвет', 'R', 'G', 'B', 'дел. s'].map(t => h('th', null, t)),
            ['цвет', 'R', 'G', 'B'].map((t, j) => h('th', { class: j === 0 ? 'li-sep' : '' }, t)),
            ['цвет', 'R', 'G', 'B'].map((t, j) => h('th', { class: j === 0 ? 'li-sep' : '' }, t))),
          Array.from({ length: 12 }, (_, idx) => rowEl(idx)))),
      liRenderPreview('witch', extra, 'Полоса суток: сверху тёмные тона (тени), снизу светлые (блики).')));
}

// ---- Библиотека: склянка (бирюзовый) и экстракт Яны (волшебный синий)
function liRenderLibrary() {
  const lim = LI.st.twLimits;
  const titles = ['Склянка с пыльцой (бирюзовый)', 'Экстракт Яны (волшебный синий)'];
  const card = (item, idx) => {
    const rgbW = liRgbCells(item, ['wr', 'wg', 'wb'], lim.rgb5[0], lim.rgb5[1], `lw${idx}`);
    const rgbS = liRgbCells(item, ['shR', 'shG', 'shB'], lim.rgb5[0], lim.rgb5[1], `ls${idx}`);
    const rgbH = liRgbCells(item, ['hiR', 'hiG', 'hiB'], lim.rgb5[0], lim.rgb5[1], `lh${idx}`);
    return h('div', { class: 'li-card' + (LI.libMode === idx ? ' on' : '') },
      h('div', { class: 'li-card-h' },
        h('b', null, titles[idx] || `Режим ${idx + 1}`),
        h('button', { class: 'chip' + (LI.libMode === idx ? ' on' : ''),
          onclick: () => { LI.libMode = idx; LI.render(); } }, '👁 в превью')),
      h('table', { class: 'gr-phr li-keys' },
        h('tr', null, h('th', null, 'слой'), h('th', null, 'цвет'), h('th', null, 'R'), h('th', null, 'G'), h('th', null, 'B'), h('th', null, 'сила')),
        h('tr', null, h('td', null, 'Атмосфера'), rgbW.map(el => h('td', null, el)),
          h('td', null, liNum(item, 'ws', lim.s[0], lim.s[1]), h('span', { class: 'tl-hint', style: 'margin-left:4px' }, 'дел.'))),
        h('tr', null, h('td', null, 'Тени (градиент)'), rgbS.map(el => h('td', null, el)), h('td')),
        h('tr', null, h('td', null, 'Светлые (градиент)'), rgbH.map(el => h('td', null, el)), h('td'))),
      h('div', { class: 'li-ctl', style: 'margin-top:6px' },
        h('label', { title: 'Сила градиентной карты (0..128)' }, 'сила градиента (0..128) ',
          liNum(item, 'gradMax', lim.gradMax[0], lim.gradMax[1], () => {
            const gp = $(`#liLibGpct${idx}`); if (gp) gp.textContent = `(~${Math.round(item.gradMax * 100 / 128)}%)`;
            LI.touch();
          }),
          h('span', { id: `liLibGpct${idx}`, class: 'tl-hint', style: 'margin-left:4px' }, `(~${Math.round(item.gradMax * 100 / 128)}%)`)),
        h('label', null, 'заметка ', h('input', { class: 'gr-in li-note', value: item.note || '', oninput: e => { item.note = e.target.value; LI.touch(); } }))));
  };

  const extra = h('div', { class: 'li-ctl' },
    h('label', null, 'режим ',
      h('select', { class: 'gr-in', onchange: e => { LI.libMode = +e.target.value; LI.render(); } },
        titles.map((t, idx) => h('option', { value: idx, selected: LI.libMode === idx }, t)))),
    h('label', { title: 'Пульсация в катсцене от 72% до 100%' }, 'сила эффекта ', h('b', null, LI.libPct + '%'), ' ',
      h('input', { type: 'range', min: 0, max: 100, step: 2, value: LI.libPct,
        oninput: e => { LI.libPct = +e.target.value; e.target.previousElementSibling.textContent = LI.libPct + '%'; liPaint(); },
        onchange: () => LI.render() })));

  return h('div', { class: 'li' },
    h('div', { class: 'li-head' },
      h('span', { class: 'tl-hint' }, 'Уровень 23 (map-library): библиотека использует уличное освещение, а в катсцене поверх накладывается подсветка пыльцы (setLibraryPollenTint).')),
    h('div', { class: 'li-cols' },
      h('div', { style: 'display:flex;flex-direction:column;gap:12px' }, LI.m.library.map(card)),
      liRenderPreview('library', extra, 'Полоса суток: сверху тени, снизу светлые тона поверх уличного освещения выбранного часа.')));
}

function liRenderLevels() {
  const ids = LI.m.profiles.map(p => p.id);
  const rows = [...LI.m.levels].sort((a, b) => a.level - b.level).map(lv => h('tr', null,
    h('td', null, h('span', { class: 'gr-cid' }, lv.level)),
    h('td', { class: 'tl-hint' }, LI.st.levelMaps[lv.level] ? 'map-' + LI.st.levelMaps[lv.level] : ''),
    h('td', null, h('select', { class: 'gr-in', onchange: e => { lv.profile = e.target.value || null; LI.touch(); } },
      h('option', { value: '', selected: !lv.profile }, '— без окон (родная палитра)'),
      LI.m.profiles.map(p => h('option', { value: p.id, selected: lv.profile === p.id }, `${p.id}: ${p.title}`)))),
    h('td', null, h('input', { class: 'gr-in li-note', value: lv.note || '', oninput: e => { lv.note = e.target.value; LI.touch(); } })),
    h('td', null, h('button', { class: 'chip', title: 'Убрать: уровень станет улицей (погодные фильтры)', onclick: () => { LI.m.levels.splice(LI.m.levels.indexOf(lv), 1); LI.render(); } }, '✕'))));
  const add = h('input', { class: 'gr-in num', type: 'number', min: 0, max: 127, placeholder: '№' });
  return h('div', null,
    h('div', { class: 'tl-hint', style: 'margin-bottom:8px' }, 'Уровня нет в списке — это улица (погода, небо). «Без окон» — родная палитра без фильтров (клуб 101 и т.п.).'),
    h('table', { class: 'gr-phr' }, h('tr', null, ['уровень', 'карта', 'профиль', 'заметка', ''].map(t => h('th', null, t))), rows),
    h('div', { style: 'margin-top:8px;display:flex;gap:6px' }, add,
      h('button', { class: 'btn', onclick: () => {
        const n = parseInt(add.value, 10);
        if (!(n >= 0 && n <= 127)) { toast('Номер уровня 0..127', 'err'); return; }
        if (LI.m.levels.some(l => l.level === n)) { toast('Уровень уже в списке', 'err'); return; }
        LI.m.levels.push({ level: n, profile: ids[0] || null, note: '' }); LI.render();
      } }, '+ уровень')));
}

function liAddProfile() {
  const src = liProfile() || LI.m.profiles[0];
  let id = prompt('id нового профиля (латиница, цифры, _):', src ? src.id + '_2' : 'room');
  if (!id) return;
  id = id.trim();
  if (!/^[a-z_][a-z0-9_]*$/.test(id) || LI.m.profiles.some(p => p.id === id)) { toast('Плохой или занятый id', 'err'); return; }
  const p = src ? JSON.parse(JSON.stringify(src)) : { title: '', cloudSunCut: 70, cloudDesat: 35, keys: [
    { min: 0, r: 16, g: 16, b: 16, amt: 0, sun: 0, sky: 0, note: '' }, { min: 1440, r: 16, g: 16, b: 16, amt: 0, sun: 0, sky: 0, note: '' }] };
  p.id = id; p.title = (p.title || '') + ' (копия)';
  LI.m.profiles.push(p); LI.sub = id; store.set('li.sub', id); LI.render();
}

function liDelProfile(P) {
  const n = LI.m.levels.filter(l => l.profile === P.id).length;
  if (!confirm(`Удалить профиль «${P.id}»?` + (n ? ` ${n} уровн(я/ей) станут «без окон».` : ''))) return;
  LI.m.levels.forEach(l => { if (l.profile === P.id) l.profile = null; });
  LI.m.profiles.splice(LI.m.profiles.indexOf(P), 1);
  LI.sub = (LI.m.profiles[0] || {}).id || 'levels'; LI.render();
}

function liRender() {
  const root = $('#light'); root.innerHTML = '';
  const sub = (k, label) => h('button', { class: 'tab' + (LI.sub === k ? ' on' : ''), onclick: () => { LI.sub = k; store.set('li.sub', k); LI.render(); } }, label);
  const P = liProfile(), mode = liMode();
  let body;
  if (P) body = liRenderProfile(P);
  else if (mode === 'street') body = liRenderStreet();
  else if (mode === 'witch') body = liRenderWitch();
  else if (mode === 'library') body = liRenderLibrary();
  else body = liRenderLevels();

  root.append(h('div', { class: 'gr' },
    h('div', { class: 'gr-bar' },
      LI.m.profiles.map(p => sub(p.id, '💡 ' + (p.title || p.id))),
      h('button', { class: 'chip', title: 'Новый профиль — копия текущего', onclick: liAddProfile }, '+'),
      P ? h('button', { class: 'chip', title: 'Удалить этот профиль', onclick: () => liDelProfile(P) }, '🗑') : null,
      h('span', { class: 'pe-sep' }), sub('levels', '🏠 Уровни'),
      LI.m.street ? [h('span', { class: 'pe-sep' }), sub('street', '🌤 Улица')] : null,
      LI.m.witch ? sub('witch', '🌸 Лес (ведьмы)') : null,
      LI.m.library ? sub('library', '🔮 Библиотека') : null,
      h('div', { class: 'spacer' }),
      h('span', { class: 'tl-hint' }, LI.fileHint()),
      ...LI.buttons()),
    h('div', { class: 'gr-body' }, body)));
  if (mode) {
    const tmx = liMapFor(mode);
    if (LI.imgKey !== tmx) liLoadImg(tmx).then(() => liPaint()); else liPaint();
  }
}
