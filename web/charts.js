/* Ledgerline charts: dependency-free responsive SVG charts, exposed as window.LLCharts. */
(function () {
  'use strict';

  const SVGNS = 'http://www.w3.org/2000/svg';
  const PALETTE = ['#0072B2', '#E69F00', '#009E73', '#CC79A7', '#56B4E9', '#D55E00', '#F0E442', '#444444'];
  const DASHES = ['', '7 4', '2 3', '9 3 2 3', '4 2', '12 4'];
  const SYMBOLS = ['circle', 'square', 'diamond', 'triangle'];
  const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
  const MAX_TABLE_ROWS = 400;
  const DAY = 864e5;
  let uid = 0;

  // ---------------------------------------------------------------- basics

  function nextId(prefix) { uid += 1; return 'llc-' + prefix + '-' + uid; }

  function esc(value) {
    const map = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
    return String(value == null ? '' : value).replace(/[&<>"']/g, (c) => map[c]);
  }

  function isNum(v) { return typeof v === 'number' && isFinite(v); }

  function num(v) {
    if (v == null || v === '' || typeof v === 'boolean') return NaN;
    const n = typeof v === 'number' ? v : Number(v);
    return isFinite(n) ? n : NaN;
  }

  function safeColor(c, fallback) {
    return typeof c === 'string' && /^(#[0-9a-f]{3,8}|[a-z]+|(rgb|hsl)a?\([0-9.,%\s/-]+\))$/i.test(c.trim()) ? c.trim() : fallback;
  }

  function clamp(v, lo, hi) { return Math.min(hi, Math.max(lo, v)); }
  function round1(v) { return Math.round(v * 10) / 10; }
  function clear(node) { while (node.firstChild) node.removeChild(node.firstChild); }
  function trunc(s, n) { s = String(s); return s.length > n ? s.slice(0, Math.max(1, n - 1)) + '\u2026' : s; }
  function tw(text, size) { return String(text).length * size * 0.57; }
  function maxW(list, size) { return list.reduce((m, t) => Math.max(m, tw(t, size)), 0); }
  function pct(v) { return (Math.round(v * 10) / 10).toFixed(1) + '%'; }
  function pad2(n) { return n < 10 ? '0' + n : String(n); }

  function linear(d0, d1, r0, r1) {
    if (d1 === d0) return () => (r0 + r1) / 2;
    const k = (r1 - r0) / (d1 - d0);
    return (v) => r0 + (v - d0) * k;
  }

  function extent(values) {
    let lo = Infinity;
    let hi = -Infinity;
    values.forEach((v) => { if (isNum(v)) { if (v < lo) lo = v; if (v > hi) hi = v; } });
    return lo <= hi ? [lo, hi] : null;
  }

  function nearestIdx(n, at, v) {
    let lo = 0;
    let hi = n - 1;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      if (at(mid) < v) lo = mid + 1; else hi = mid;
    }
    if (lo > 0 && Math.abs(at(lo - 1) - v) <= Math.abs(at(lo) - v)) lo -= 1;
    return lo;
  }

  function sampleEvenly(arr, max) {
    if (arr.length <= max) return arr;
    const out = [];
    for (let i = 0; i < max; i += 1) out.push(arr[Math.round(i * (arr.length - 1) / (max - 1))]);
    return out;
  }

  // ----------------------------------------------------------------- DOM / SVG

  function H(tag, cls, text, parent) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    if (parent) parent.appendChild(n);
    return n;
  }

  function S(tag, attrs, parent) {
    const n = document.createElementNS(SVGNS, tag);
    if (attrs) {
      Object.keys(attrs).forEach((k) => {
        const v = attrs[k];
        if (v != null && v !== false && v !== '') n.setAttribute(k, v);
      });
    }
    if (parent) parent.appendChild(n);
    return n;
  }

  function T(parent, x, y, text, attrs) {
    const t = S('text', Object.assign({ x, y }, attrs), parent);
    t.textContent = text;
    return t;
  }

  function marker(parent, symbol, cx, cy, r, attrs) {
    let n;
    const poly = (pts) => pts.map((p) => round1(p[0]) + ',' + round1(p[1])).join(' ');
    if (symbol === 'square') n = S('rect', { x: cx - r, y: cy - r, width: 2 * r, height: 2 * r });
    else if (symbol === 'diamond') n = S('polygon', { points: poly([[cx, cy - r * 1.3], [cx + r * 1.3, cy], [cx, cy + r * 1.3], [cx - r * 1.3, cy]]) });
    else if (symbol === 'triangle') n = S('polygon', { points: poly([[cx, cy - r * 1.25], [cx + r * 1.15, cy + r * 0.95], [cx - r * 1.15, cy + r * 0.95]]) });
    else n = S('circle', { cx, cy, r });
    Object.keys(attrs || {}).forEach((k) => n.setAttribute(k, attrs[k]));
    if (parent) parent.appendChild(n);
    return n;
  }

  function svgToClient(svg, x, y) {
    const r = svg.getBoundingClientRect();
    const vb = svg.viewBox.baseVal;
    const sx = vb && vb.width ? r.width / vb.width : 1;
    const sy = vb && vb.height ? r.height / vb.height : 1;
    return { x: r.left + x * sx, y: r.top + y * sy };
  }

  function clientToSvg(svg, cx, cy) {
    const r = svg.getBoundingClientRect();
    const vb = svg.viewBox.baseVal;
    const sx = vb && vb.width ? vb.width / (r.width || 1) : 1;
    const sy = vb && vb.height ? vb.height / (r.height || 1) : 1;
    return { x: (cx - r.left) * sx, y: (cy - r.top) * sy };
  }

  function userFmt(fn) {
    if (typeof fn !== 'function') return null;
    return (v) => {
      try { const r = fn(v); return r == null ? '' : String(r); } catch (e) { return String(v); }
    };
  }

  // --------------------------------------------------------------- numbers/dates

  function fmtVal(v) {
    return isNum(v) ? v.toLocaleString('en-US', { maximumFractionDigits: 2 }) : '\u2013';
  }

  function fmtAxis(v) {
    if (!isNum(v)) return '\u2013';
    const a = Math.abs(v);
    const c = (x, s) => String(+x.toFixed(2)) + s;
    if (a >= 1e9) return c(v / 1e9, 'B');
    if (a >= 1e6) return c(v / 1e6, 'M');
    if (a >= 1e4) return c(v / 1e3, 'k');
    if (a > 0 && a < 1) return String(+v.toPrecision(3));
    return v.toLocaleString('en-US', { maximumFractionDigits: 2 });
  }

  function niceScale(min, max, count) {
    if (!(max > min)) {
      const padv = Math.abs(min) * 0.05 || 1;
      min -= padv;
      max += padv;
    }
    const raw = (max - min) / Math.max(1, count);
    const mag = Math.pow(10, Math.floor(Math.log10(raw)));
    const f = raw / mag;
    const step = (f <= 1 ? 1 : f <= 2 ? 2 : f <= 5 ? 5 : 10) * mag;
    const lo = Math.floor(min / step + 1e-9);
    const hi = Math.ceil(max / step - 1e-9);
    const ticks = [];
    for (let i = lo; i <= hi; i += 1) ticks.push(parseFloat((i * step).toPrecision(12)));
    return { min: ticks[0], max: ticks[ticks.length - 1], ticks, step };
  }

  // Value-axis domain; fixed bounds win over the "nice" ones.
  function valueDomain(min, max, fixedMin, fixedMax, count) {
    const ns = niceScale(isNum(fixedMin) ? fixedMin : min, isNum(fixedMax) ? fixedMax : max, count);
    const lo = isNum(fixedMin) ? fixedMin : ns.min;
    const hi = isNum(fixedMax) ? fixedMax : ns.max;
    return { min: lo, max: hi > lo ? hi : lo + 1, ticks: ns.ticks.filter((t) => t >= lo - 1e-9 && t <= hi + 1e-9) };
  }

  function parseDate(s) {
    if (typeof s !== 'string') return NaN;
    const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(s.trim());
    if (!m) return NaN;
    const t = Date.UTC(+m[1], +m[2] - 1, +m[3]);
    return new Date(t).getUTCMonth() === +m[2] - 1 ? t : NaN;
  }

  function isoDate(t) {
    const d = new Date(t);
    return d.getUTCFullYear() + '-' + pad2(d.getUTCMonth() + 1) + '-' + pad2(d.getUTCDate());
  }

  function longDate(t) {
    const d = new Date(t);
    return MONTHS[d.getUTCMonth()] + ' ' + d.getUTCDate() + ', ' + d.getUTCFullYear();
  }

  // Calendar-aligned day / month / year ticks, coarsest step that still fits maxTicks.
  function timeTicks(min, max, maxTicks) {
    const steps = [['d', 1], ['d', 2], ['d', 7], ['d', 14], ['m', 1], ['m', 2], ['m', 3], ['m', 6],
      ['y', 1], ['y', 2], ['y', 5], ['y', 10], ['y', 20], ['y', 50], ['y', 100]];
    const make = (unit, n) => {
      const out = [];
      if (unit === 'd') {
        const offset = n === 7 ? 4 : 0; // weeks start on Monday
        for (let d = Math.ceil((min / DAY - offset) / n) * n + offset; d * DAY <= max; d += n) {
          const dt = new Date(d * DAY);
          out.push({ t: d * DAY, label: MONTHS[dt.getUTCMonth()] + ' ' + dt.getUTCDate() });
        }
      } else if (unit === 'm') {
        const s = new Date(min);
        for (let idx = s.getUTCFullYear() * 12 + s.getUTCMonth(); ; idx += 1) {
          const t = Date.UTC(Math.floor(idx / 12), idx % 12, 1);
          if (t > max) break;
          if (t >= min && idx % n === 0) out.push({ t, label: MONTHS[idx % 12] + ' ' + Math.floor(idx / 12) });
        }
      } else {
        for (let y = Math.ceil(new Date(min).getUTCFullYear() / n) * n; Date.UTC(y, 0, 1) <= max; y += n) {
          if (Date.UTC(y, 0, 1) >= min) out.push({ t: Date.UTC(y, 0, 1), label: String(y) });
        }
      }
      return out;
    };
    let best = [];
    for (let i = 0; i < steps.length; i += 1) {
      best = make(steps[i][0], steps[i][1]);
      if (best.length <= maxTicks) break;
    }
    return best.length ? best : [{ t: min, label: isoDate(min) }];
  }

  // Classify an x array: ISO dates -> 'time', finite numbers -> 'num', anything else -> 'cat'.
  function detectX(xs, hint) {
    const dates = xs.map(parseDate);
    const allDates = xs.length > 0 && dates.every(isNum);
    if (hint === 'category') return { mode: 'cat', pos: xs.map((x, i) => i) };
    if (allDates && (hint === 'date' || !hint)) return { mode: 'time', pos: dates };
    if (!hint || hint === 'number') {
      if (xs.length > 0 && xs.every((x) => typeof x === 'number' && isFinite(x))) return { mode: 'num', pos: xs.slice() };
    }
    return { mode: 'cat', pos: xs.map((x, i) => i) };
  }

  function xTicksFor(mode, min, max, sx, labels, fmt, maxTicks) {
    if (mode === 'time') return timeTicks(min, max, maxTicks).map((t) => ({ px: sx(t.t), label: t.label }));
    if (mode === 'num') {
      return niceScale(min, max, maxTicks).ticks.filter((v) => v >= min - 1e-9 && v <= max + 1e-9).map((v) => ({ px: sx(v), label: fmt(v) }));
    }
    const k = Math.max(1, Math.ceil(labels.length / maxTicks));
    const out = [];
    for (let i = 0; i < labels.length; i += k) out.push({ px: sx(i), label: trunc(labels[i], 14) });
    return out;
  }

  // ------------------------------------------------------------ shared drawing

  function drawAxes(svg, geo, w, a) {
    const g = S('g', { 'class': 'llc-axes' }, svg);
    a.yTicks.forEach((v) => {
      const y = a.sy(v);
      S('line', { 'class': 'llc-grid', x1: geo.x0, x2: geo.x1, y1: y, y2: y }, g);
      T(g, geo.x0 - 8, y, a.yFmt(v), { 'class': 'llc-axis-text', 'text-anchor': 'end', dy: '0.32em' });
    });
    S('line', { 'class': 'llc-axis-line', x1: geo.x0, x2: geo.x1, y1: geo.y1, y2: geo.y1 }, g);
    a.xTicks.forEach((t) => {
      S('line', { 'class': 'llc-tick', x1: t.px, x2: t.px, y1: geo.y1, y2: geo.y1 + 4 }, g);
      const half = tw(t.label, 11) / 2;
      const anchor = t.px - half < 0 ? 'start' : t.px + half > w ? 'end' : 'middle';
      T(g, t.px, geo.y1 + 17, t.label, { 'class': 'llc-axis-text', 'text-anchor': anchor });
    });
    if (a.xLabel) T(g, (geo.x0 + geo.x1) / 2, geo.y1 + 35, a.xLabel, { 'class': 'llc-axis-title', 'text-anchor': 'middle' });
    if (a.yLabel) {
      T(g, 0, 0, a.yLabel, { 'class': 'llc-axis-title', 'text-anchor': 'middle', transform: 'translate(12 ' + (geo.y0 + geo.y1) / 2 + ') rotate(-90)' });
    }
    return g;
  }

  function tipHtml(title, rows) {
    let html = '<div class="llc-tip-title">' + esc(title) + '</div>';
    rows.forEach((r) => {
      html += '<div class="llc-tip-row">' +
        (r.c ? '<span class="llc-tip-swatch" style="background:' + esc(r.c) + '"></span>' : '<span class="llc-tip-swatch llc-tip-swatch--none"></span>') +
        '<span class="llc-tip-name">' + esc(r.n) + '</span>' +
        (r.v != null ? '<span class="llc-tip-val">' + esc(r.v) + '</span>' : '') + '</div>';
    });
    return html;
  }

  function createTooltip(plot) {
    const el = H('div', 'llc-tooltip', null, plot);
    return {
      el,
      show(html, cx, cy) {
        el.innerHTML = html; // callers build html with esc()
        el.classList.add('is-visible');
        const pr = plot.getBoundingClientRect();
        const x = cx - pr.left;
        const y = cy - pr.top;
        const w = el.offsetWidth;
        const h = el.offsetHeight;
        let left = x + 14;
        if (left + w > pr.width) left = x - w - 14;
        left = clamp(left, 0, Math.max(0, pr.width - w));
        let top = y - h - 10;
        if (top < 0) top = Math.min(y + 16, Math.max(0, pr.height - h));
        el.style.left = Math.round(left) + 'px';
        el.style.top = Math.round(top) + 'px';
      },
      hide() { el.classList.remove('is-visible'); },
    };
  }

  function swatch(item) {
    const svg = S('svg', { 'class': 'llc-swatch', width: 26, height: 14, viewBox: '0 0 26 14', 'aria-hidden': 'true', focusable: 'false' });
    const color = item.color;
    if (item.kind === 'box') {
      S('rect', { x: 1.5, y: 1.5, width: 23, height: 11, rx: 2, fill: color, 'fill-opacity': item.alpha == null ? 1 : item.alpha, stroke: color, 'stroke-width': 1.2, 'stroke-dasharray': item.dash }, svg);
    } else if (item.kind === 'marker') {
      marker(svg, item.symbol || 'circle', 13, 7, 4.6, { fill: color, 'fill-opacity': 0.9, stroke: '#fff', 'stroke-width': 1 });
    } else {
      S('line', { x1: 1, x2: 25, y1: 7, y2: 7, stroke: color, 'stroke-width': 2.4, 'stroke-dasharray': item.dash }, svg);
      if (item.symbol) marker(svg, item.symbol, 13, 7, 3.4, { fill: color, stroke: '#fff', 'stroke-width': 1 });
    }
    return svg;
  }

  /**
   * Shared chart shell: title, optional legend, plot (svg + tooltip), live region and data table.
   * Builders assign chart.draw(width), call setLegend/setTable/setAria, then chart.start().
   */
  function createChart(container, kind, o, opts) {
    opts = opts || {};
    clear(container);
    const id = nextId(kind);
    const root = H('div', 'llc-chart llc-chart--' + kind, null, container);
    const head = H('div', 'llc-head', null, root);
    const titleText = o.title ? String(o.title) : 'Chart';
    H('h3', 'llc-title', titleText, head).id = id + '-title';
    if (o.subtitle) H('p', 'llc-subtitle', String(o.subtitle), head);
    const body = H('div', 'llc-body' + (opts.side ? ' llc-body--side' : ''), null, root);
    const plot = H('div', 'llc-plot', null, body);
    const scroll = H('div', 'llc-scroll', null, plot);
    const svg = S('svg', { 'class': 'llc-svg', role: 'img', focusable: 'false' }, scroll);
    const tip = createTooltip(plot);
    const live = H('div', 'visually-hidden llc-visually-hidden', null, root);
    live.setAttribute('aria-live', 'polite');
    let details = null;
    let ro = null;
    let raf = 0;
    let lastW = 0;

    const chart = {
      id, root, body, plot, svg, tip, title: titleText, hidden: new Set(), state: {}, w: 0, draw: null,
      isOn(key) { return !chart.hidden.has(key); },
      setAria(text) { svg.setAttribute('aria-label', text); },
      announce(text) { live.textContent = ''; live.textContent = text; },
      size(w, h, fixed) {
        svg.setAttribute('viewBox', '0 0 ' + w + ' ' + h);
        svg.style.width = fixed ? w + 'px' : '';
        svg.style.maxWidth = fixed ? 'none' : '';
      },
      // Show a tooltip for an element on hover (at the pointer) and on keyboard focus (above the element).
      attachTip(el, htmlFn, onShow, onHide) {
        const show = (cx, cy) => { chart.tip.show(htmlFn(), cx, cy); if (onShow) onShow(); };
        const hide = () => { chart.tip.hide(); if (onHide) onHide(); };
        el.addEventListener('mouseenter', (e) => show(e.clientX, e.clientY));
        el.addEventListener('mousemove', (e) => show(e.clientX, e.clientY));
        el.addEventListener('mouseleave', hide);
        el.addEventListener('focus', () => {
          const r = el.getBoundingClientRect();
          show(r.left + r.width / 2, r.top);
        });
        el.addEventListener('blur', hide);
      },
      setLegend(items, o2) {
        o2 = o2 || {};
        if (chart.legendEl) chart.legendEl.remove();
        if (items.length < 2 && !o2.force) return;
        const ul = H('ul', 'llc-legend');
        ul.setAttribute('aria-label', o2.interactive === false ? 'Legend' : 'Legend, toggle to show or hide');
        items.forEach((item) => {
          const li = H('li', null, null, ul);
          if (o2.interactive === false) {
            const chip = H('span', 'llc-legend-item llc-legend-item--static', null, li);
            chip.appendChild(swatch(item));
            H('span', 'llc-legend-text', item.label, chip);
            return;
          }
          const b = H('button', 'llc-legend-item', null, li);
          b.type = 'button';
          b.setAttribute('aria-pressed', 'true');
          b.appendChild(swatch(item));
          H('span', 'llc-legend-text', item.label, b);
          b.addEventListener('click', () => {
            const off = chart.hidden.has(item.key);
            if (!off && items.length - chart.hidden.size <= 1) return; // keep one visible
            if (off) chart.hidden.delete(item.key); else chart.hidden.add(item.key);
            b.setAttribute('aria-pressed', off ? 'true' : 'false');
            b.classList.toggle('is-off', !off);
            chart.redraw();
          });
        });
        body.insertBefore(ul, opts.side ? null : plot);
        chart.legendEl = ul;
      },
      setTable(spec) {
        if (details) details.remove();
        details = H('details', 'llc-details', null, root);
        H('summary', null, 'View data table', details);
        const notes = (spec.notes || []).slice();
        let rows = spec.rows;
        if (rows.length > MAX_TABLE_ROWS) {
          rows = sampleEvenly(rows, MAX_TABLE_ROWS);
          notes.push('Showing ' + MAX_TABLE_ROWS + ' of ' + spec.rows.length.toLocaleString('en-US') + ' rows, sampled evenly.');
        }
        if (notes.length) H('p', 'llc-note', notes.join(' '), details);
        const table = H('table', 'llc-table', null, H('div', 'table-wrap', null, details));
        H('caption', 'visually-hidden llc-visually-hidden', spec.caption || titleText + ' data', table);
        const trh = H('tr', null, null, H('thead', null, null, table));
        spec.headers.forEach((t) => { H('th', null, t, trh).scope = 'col'; });
        const tbody = H('tbody', null, null, table);
        rows.forEach((r) => {
          const tr = H('tr', null, null, tbody);
          r.forEach((cell, i) => {
            if (i === 0) H('th', null, cell, tr).scope = 'row';
            else H('td', (spec.textCols || []).indexOf(i) >= 0 ? null : 'llc-num', cell, tr);
          });
        });
      },
      redraw() {
        tip.hide();
        clear(svg);
        const w = opts.fixedWidth || Math.max(240, Math.round(plot.clientWidth) || 640);
        chart.w = w;
        try {
          chart.draw(w);
        } catch (e) {
          if (api.debug) throw e;
          clear(svg);
          chart.size(w, 48);
          T(svg, w / 2, 28, 'This chart could not be drawn.', { 'class': 'llc-axis-text', 'text-anchor': 'middle' });
        }
      },
      start() {
        chart.redraw();
        if (opts.fixedWidth || typeof ResizeObserver !== 'function') return;
        lastW = Math.round(plot.clientWidth);
        ro = new ResizeObserver(() => {
          const w = Math.round(plot.clientWidth);
          if (!w || w === lastW) return;
          lastW = w;
          if (raf) cancelAnimationFrame(raf);
          raf = requestAnimationFrame(() => { raf = 0; chart.redraw(); });
        });
        ro.observe(plot);
      },
      destroy() {
        if (ro) ro.disconnect();
        if (raf) cancelAnimationFrame(raf);
        ro = null;
        raf = 0;
        clear(container);
      },
    };
    root.addEventListener('keydown', (e) => { if (e.key === 'Escape') tip.hide(); });
    return chart;
  }

  function emptyState(container, title, message) {
    clear(container);
    const root = H('div', 'llc-chart llc-chart--empty', null, container);
    if (title) H('h3', 'llc-title', String(title), root);
    const d = H('div', 'llc-empty', message, root);
    d.setAttribute('role', 'status');
    return { destroy() { clear(container); } };
  }

  function guard(container, o, fn) {
    if (!container || typeof container.appendChild !== 'function') return { destroy() {} };
    o = o && typeof o === 'object' ? o : {};
    try {
      return fn(o) || { destroy() {} };
    } catch (e) {
      if (api.debug) throw e;
      return emptyState(container, o.title, 'This chart could not be displayed.');
    }
  }

  // Roving tabindex: one tab stop per chart, arrow keys move between items via nav(index, key).
  function roving(items, nav, start) {
    const setActive = (i) => items.forEach((el, j) => el.setAttribute('tabindex', j === i ? '0' : '-1'));
    items.forEach((el, i) => {
      el.addEventListener('focus', () => setActive(i));
      el.addEventListener('keydown', (e) => {
        const t = nav(i, e.key);
        if (t != null && t !== i && items[t]) {
          e.preventDefault();
          items[t].focus();
        }
      });
    });
    setActive(items.length ? clamp(start || 0, 0, items.length - 1) : -1);
  }

  const stepNav = (n) => (i, key) => {
    if (key === 'ArrowRight' || key === 'ArrowDown') return Math.min(n - 1, i + 1);
    if (key === 'ArrowLeft' || key === 'ArrowUp') return Math.max(0, i - 1);
    if (key === 'Home') return 0;
    if (key === 'End') return n - 1;
    return null;
  };

  // Vertical crosshair that follows the pointer and arrow keys across n snap positions.
  function addCursor(chart, g, geo, c) {
    const svg = chart.svg;
    const line = S('line', { 'class': 'llc-crosshair', y1: geo.y0, y2: geo.y1 }, g);
    line.style.display = 'none';
    const dots = S('g', { 'class': 'llc-cursor-dots' }, g);
    const hit = S('rect', {
      'class': 'llc-hit', x: geo.x0, y: geo.y0, width: geo.x1 - geo.x0, height: geo.y1 - geo.y0,
      tabindex: '0', role: 'group', 'aria-label': c.label,
    }, g);
    let cur = -1;

    function show(i, kb, clientY) {
      cur = i;
      const info = c.content(i);
      const x = c.xAt(i);
      line.setAttribute('x1', x);
      line.setAttribute('x2', x);
      line.style.display = '';
      clear(dots);
      (info.markers || []).forEach((m) => {
        marker(dots, m.symbol || 'circle', m.x == null ? x : m.x, m.y, 3.8, { fill: m.color, stroke: '#fff', 'stroke-width': 1.5 });
      });
      const p = svgToClient(svg, x, geo.y0 + 14);
      chart.tip.show(tipHtml(info.title, info.rows), p.x, clientY != null ? clientY : p.y);
      if (kb) chart.announce(info.title + '. ' + info.rows.map((r) => r.n + (r.v != null ? ' ' + r.v : '')).join('. '));
    }

    function hide() {
      line.style.display = 'none';
      clear(dots);
      chart.tip.hide();
    }

    const fromPointer = (e) => {
      const pt = clientToSvg(svg, e.clientX, e.clientY);
      show(nearestIdx(c.n, c.xAt, pt.x), false, e.clientY);
    };
    hit.addEventListener('pointermove', fromPointer);
    hit.addEventListener('pointerdown', fromPointer);
    hit.addEventListener('pointerleave', () => { if (document.activeElement !== hit) hide(); });
    hit.addEventListener('focus', () => show(cur < 0 ? c.n - 1 : cur, true));
    hit.addEventListener('blur', hide);
    hit.addEventListener('keydown', (e) => {
      const jump = Math.max(1, Math.round(c.n / 10));
      const base = cur < 0 ? c.n - 1 : cur;
      const moves = { ArrowLeft: base - 1, ArrowRight: base + 1, PageUp: base - jump, PageDown: base + jump, Home: 0, End: c.n - 1 };
      if (!(e.key in moves)) return;
      e.preventDefault();
      show(clamp(moves[e.key], 0, c.n - 1), true);
    });
    return hit;
  }

  function seriesStyle(s, i) {
    return {
      color: safeColor(s.color, PALETTE[i % PALETTE.length]),
      dash: s.dashed === true ? '7 4' : s.dashed === false ? '' : DASHES[i % DASHES.length],
      symbol: SYMBOLS[i % SYMBOLS.length],
    };
  }

  function pathOf(xs, ys, sx, sy) {
    let d = '';
    let pen = false;
    for (let i = 0; i < xs.length; i += 1) {
      if (!isNum(xs[i]) || !isNum(ys[i])) { pen = false; continue; }
      d += (pen ? 'L' : 'M') + round1(sx(xs[i])) + ' ' + round1(sy(ys[i]));
      pen = true;
    }
    return d;
  }

  const api = { version: '1.0', palette: PALETTE.slice(), debug: false };

  // ============================================================== line chart

  api.line = function (container, o) {
    return guard(container, o, (o) => {
      const isDate = o.xType === 'date';
      const xBase = userFmt(o.xFormat);
      const yBase = userFmt(o.yFormat);
      const fy = yBase || fmtVal;
      const fyAxis = yBase || fmtAxis;
      const fx = isDate ? (t) => (xBase ? xBase(isoDate(t)) : longDate(t)) : (xBase || fmtVal);
      const fxTable = isDate ? (t) => (xBase ? xBase(isoDate(t)) : isoDate(t)) : fx;
      let dropped = 0;

      const series = (Array.isArray(o.series) ? o.series : []).map((s, i) => {
        s = s || {};
        const raw = Array.isArray(s.points) ? s.points : [];
        const pts = raw.map((p) => {
          p = p || {};
          return { x: isDate ? parseDate(p.x) : num(p.x), y: num(p.y) };
        }).filter((p) => isNum(p.x) && isNum(p.y)).sort((a, b) => a.x - b.x);
        dropped += raw.length - pts.length;
        return Object.assign({ key: 's' + i, name: s.name == null ? 'Series ' + (i + 1) : String(s.name), pts }, seriesStyle(s, i));
      }).filter((s) => s.pts.length > 0);

      if (!series.length) return emptyState(container, o.title, 'No data to display.');
      if (series.every((s) => s.pts.length < 2)) return emptyState(container, o.title, 'Not enough data to draw a line (at least two points are needed).');

      const refs = (Array.isArray(o.referenceLines) ? o.referenceLines : [])
        .map((r) => ({ y: num(r && r.y), label: r && r.label != null ? String(r.label) : '' })).filter((r) => isNum(r.y));

      const chart = createChart(container, 'line', o);
      const allY = series.reduce((a, s) => a.concat(s.pts.map((p) => p.y)), []);
      const [yLo, yHi] = extent(allY);
      const [xLo, xHi] = extent(series.reduce((a, s) => a.concat([s.pts[0].x, s.pts[s.pts.length - 1].x]), []));
      chart.setAria('Line chart: ' + chart.title + '. X axis' + (o.xLabel ? ' ' + o.xLabel : '') + ' from ' + fx(xLo) + ' to ' + fx(xHi) + '. ' +
        series.slice(0, 5).map((s) => {
          const e = extent(s.pts.map((p) => p.y));
          return s.name + ': starts ' + fy(s.pts[0].y) + ', ends ' + fy(s.pts[s.pts.length - 1].y) + ', low ' + fy(e[0]) + ', high ' + fy(e[1]) + '.';
        }).join(' '));

      chart.setLegend(series.map((s) => ({ key: s.key, label: s.name, color: s.color, dash: s.dash, symbol: s.symbol, kind: 'line' })));

      const xs = new Set();
      series.forEach((s) => s.pts.forEach((p) => xs.add(p.x)));
      const rows = Array.from(xs).sort((a, b) => a - b);
      const lookups = series.map((s) => new Map(s.pts.map((p) => [p.x, p.y])));
      chart.setTable({
        caption: chart.title + ' data',
        headers: [o.xLabel || (isDate ? 'Date' : 'X')].concat(series.map((s) => s.name + (o.yLabel ? ' (' + o.yLabel + ')' : ''))),
        rows: rows.map((x) => [fxTable(x)].concat(lookups.map((m) => (m.has(x) ? fy(m.get(x)) : '\u2013')))),
        notes: dropped ? [dropped + ' invalid point' + (dropped === 1 ? ' was' : 's were') + ' skipped.'] : [],
      });

      chart.draw = (w) => {
        const h = o.height > 120 ? o.height : 320;
        const vis = series.filter((s) => chart.isOn(s.key));
        let [x0v, x1v] = extent(vis.reduce((a, s) => a.concat([s.pts[0].x, s.pts[s.pts.length - 1].x]), [])) || [xLo, xHi];
        if (x0v === x1v) { const pad = isDate ? DAY : 1; x0v -= pad; x1v += pad; }
        const [vLo, vHi] = extent(vis.reduce((a, s) => a.concat(s.pts.map((p) => p.y)), refs.map((r) => r.y))) || [yLo, yHi];
        const yd = valueDomain(vLo, vHi, num(o.yMin), num(o.yMax), Math.max(3, Math.round((h - 70) / 48)));
        const yLabels = yd.ticks.map(fyAxis);
        const geo = { x0: 14 + (o.yLabel ? 16 : 0) + maxW(yLabels, 11), x1: w - 18, y0: 10, y1: h - 30 - (o.xLabel ? 18 : 0) };
        const sx = linear(x0v, x1v, geo.x0, geo.x1);
        const sy = linear(yd.min, yd.max, geo.y1, geo.y0);
        chart.size(w, h);
        const svg = chart.svg;
        const clip = S('clipPath', { id: chart.id + '-clip' }, S('defs', null, svg));
        S('rect', { x: geo.x0, y: geo.y0 - 2, width: geo.x1 - geo.x0, height: geo.y1 - geo.y0 + 4 }, clip);
        drawAxes(svg, geo, w, {
          yTicks: yd.ticks, sy, yFmt: fyAxis, xLabel: o.xLabel, yLabel: o.yLabel,
          xTicks: xTicksFor(isDate ? 'time' : 'num', x0v, x1v, sx, [], fxAxisFor(xBase), Math.max(2, Math.floor((geo.x1 - geo.x0) / 90))),
        });
        const g = S('g', { 'clip-path': 'url(#' + chart.id + '-clip)' }, svg);
        refs.forEach((r) => {
          if (r.y < yd.min || r.y > yd.max) return;
          S('line', { 'class': 'llc-ref', x1: geo.x0, x2: geo.x1, y1: sy(r.y), y2: sy(r.y) }, g);
          if (r.label) T(svg, geo.x1 - 4, sy(r.y) - 5, r.label, { 'class': 'llc-ref-text', 'text-anchor': 'end' });
        });
        vis.forEach((s) => {
          S('path', {
            'class': 'llc-line', d: pathOf(s.pts.map((p) => p.x), s.pts.map((p) => p.y), sx, sy),
            stroke: s.color, 'stroke-dasharray': s.dash, fill: 'none',
          }, g);
          if (s.pts.length <= 50) {
            s.pts.forEach((p) => marker(g, s.symbol, sx(p.x), sy(p.y), 3, { fill: s.color, stroke: '#fff', 'stroke-width': 1 }));
          }
        });

        const ux = Array.from(new Set(vis.reduce((a, s) => a.concat(s.pts.map((p) => p.x)), []))).sort((a, b) => a - b);
        addCursor(chart, svg, geo, {
          n: ux.length,
          xAt: (i) => sx(ux[i]),
          label: 'Chart values. Use left and right arrow keys to move the cursor.',
          content(i) {
            const x = ux[i];
            const rowsOut = [];
            const markers = [];
            vis.forEach((s) => {
              const p = s.pts[nearestIdx(s.pts.length, (k) => s.pts[k].x, x)];
              rowsOut.push({ c: s.color, n: s.name, v: fy(p.y) + (p.x !== x ? ' (' + fx(p.x) + ')' : '') });
              markers.push({ x: sx(p.x), y: sy(p.y), color: s.color, symbol: s.symbol });
            });
            return { title: fx(x), rows: rowsOut, markers };
          },
        });
      };
      chart.start();
      return chart;
    });
  };

  // Date ticks use calendar labels; numeric ticks use the caller's x formatter when provided.
  function fxAxisFor(xBase) { return xBase || fmtAxis; }

  function catBudget(labels, plotW) {
    const longest = Math.min(14, labels.reduce((m, l) => Math.max(m, String(l).length), 1));
    return Math.max(2, Math.floor(plotW / (longest * 6.3 + 16)));
  }

  function xAxisSetup(det, xs, xBase) {
    if (det.mode !== 'cat' && !det.pos.every((v, i) => i === 0 || v >= det.pos[i - 1])) det = { mode: 'cat', pos: xs.map((x, i) => i) };
    const labels = xs.map((x) => (xBase ? xBase(x) : String(x)));
    const tip = (i) => {
      if (det.mode === 'time') return xBase ? xBase(xs[i]) : longDate(det.pos[i]);
      if (det.mode === 'num') return (xBase || fmtVal)(xs[i]);
      return labels[i];
    };
    const table = (i) => (det.mode === 'time' && !xBase ? isoDate(det.pos[i]) : tip(i));
    const lo = det.mode === 'cat' ? 0 : det.pos[0];
    const hi = det.mode === 'cat' ? xs.length - 1 : det.pos[det.pos.length - 1];
    return { det, labels, tip, table, lo, hi };
  }

  function buildXTicks(ax, sx, geo, xBase) {
    const pw = geo.x1 - geo.x0;
    const budget = ax.det.mode === 'cat' ? catBudget(ax.labels, pw) : Math.max(2, Math.floor(pw / 90));
    return xTicksFor(ax.det.mode, ax.lo, ax.hi, sx, ax.labels, fxAxisFor(xBase), budget);
  }

  // ================================================================ fan chart

  api.fan = function (container, o) {
    return guard(container, o, (o) => {
      const xs = Array.isArray(o.x) ? o.x : [];
      const n = xs.length;
      if (n < 2) return emptyState(container, o.title, n ? 'Not enough data to draw a chart (at least two x values are needed).' : 'No data to display.');
      const xBase = userFmt(o.xFormat);
      const yBase = userFmt(o.yFormat);
      const fy = yBase || fmtVal;
      const fyAxis = yBase || fmtAxis;
      const ax = xAxisSetup(detectX(xs), xs, xBase);
      const arr = (a) => Array.from({ length: n }, (_, i) => (Array.isArray(a) ? num(a[i]) : NaN));
      const hasData = (a) => a.some(isNum);

      const nb = Array.isArray(o.bands) ? o.bands.length : 0;
      const bands = (Array.isArray(o.bands) ? o.bands : []).map((b, i) => ({
        key: 'b' + i, label: b && b.label != null ? String(b.label) : 'Band ' + (i + 1),
        lo: arr(b && b.lower), hi: arr(b && b.upper),
        alpha: nb === 1 ? 0.3 : 0.12 + 0.28 * i / (nb - 1),
      })).filter((b) => hasData(b.lo) && hasData(b.hi));
      const median = arr(o.median);
      const medianLabel = o.medianLabel ? String(o.medianLabel) : 'Median';
      const ref = o.reference && Array.isArray(o.reference.values) ? { label: o.reference.label != null ? String(o.reference.label) : 'Reference', v: arr(o.reference.values) } : null;
      if (ref && !hasData(ref.v)) return emptyState(container, o.title, 'No data to display.');
      if (!bands.length && !hasData(median) && !ref) return emptyState(container, o.title, 'No data to display.');

      const BAND = PALETTE[0];
      const MED = '#003d5c';
      const REF = PALETTE[5];
      const chart = createChart(container, 'fan', o);
      const last = n - 1;
      chart.setAria('Fan chart: ' + chart.title + '. ' + (o.xLabel ? o.xLabel + ' ' : 'From ') + ax.tip(0) + ' to ' + ax.tip(last) + '. ' +
        (hasData(median) ? medianLabel + ' goes from ' + fy(median.find(isNum)) + ' to ' + fy(median.slice().reverse().find(isNum)) + '. ' : '') +
        bands.map((b) => b.label + ' at the end spans ' + fy(b.lo[last]) + ' to ' + fy(b.hi[last]) + '.').join(' ') +
        (ref ? ' ' + ref.label + ' ends at ' + fy(ref.v.slice().reverse().find(isNum)) + '.' : ''));

      const legend = bands.map((b) => ({ key: b.key, label: b.label, color: BAND, alpha: b.alpha, kind: 'box' }));
      if (hasData(median)) legend.push({ key: 'median', label: medianLabel, color: MED, dash: '7 4', kind: 'line' });
      if (ref) legend.push({ key: 'ref', label: ref.label, color: REF, dash: '2 3', kind: 'line' });
      chart.setLegend(legend);

      const f = (v) => (isNum(v) ? fy(v) : '\u2013');
      const headers = [o.xLabel || 'X'];
      bands.forEach((b) => headers.push(b.label + ' lower', b.label + ' upper'));
      if (hasData(median)) headers.push(medianLabel);
      if (ref) headers.push(ref.label);
      chart.setTable({
        caption: chart.title + ' data', headers,
        rows: xs.map((x, i) => {
          const r = [ax.table(i)];
          bands.forEach((b) => r.push(f(b.lo[i]), f(b.hi[i])));
          if (hasData(median)) r.push(f(median[i]));
          if (ref) r.push(f(ref.v[i]));
          return r;
        }),
      });

      chart.draw = (w) => {
        const h = o.height > 120 ? o.height : 340;
        const vb = bands.filter((b) => chart.isOn(b.key));
        const showMed = hasData(median) && chart.isOn('median');
        const showRef = ref && chart.isOn('ref');
        let pool = [];
        vb.forEach((b) => { pool = pool.concat(b.lo, b.hi); });
        if (showMed) pool = pool.concat(median);
        if (showRef) pool = pool.concat(ref.v);
        const [vLo, vHi] = extent(pool) || [0, 1];
        const yd = valueDomain(vLo, vHi, NaN, NaN, Math.max(3, Math.round((h - 70) / 48)));
        const yLabels = yd.ticks.map(fyAxis);
        const geo = { x0: 14 + (o.yLabel ? 16 : 0) + maxW(yLabels, 11), x1: w - 18, y0: 10, y1: h - 30 - (o.xLabel ? 18 : 0) };
        const sx = linear(ax.lo, ax.hi, geo.x0, geo.x1);
        const pos = ax.det.mode === 'cat' ? xs.map((x, i) => i) : ax.det.pos;
        const sy = linear(yd.min, yd.max, geo.y1, geo.y0);
        chart.size(w, h);
        const svg = chart.svg;
        drawAxes(svg, geo, w, { yTicks: yd.ticks, sy, yFmt: fyAxis, xLabel: o.xLabel, yLabel: o.yLabel, xTicks: buildXTicks(ax, sx, geo, xBase) });
        const g = S('g', null, svg);
        vb.forEach((b) => {
          const idx = pos.map((p, i) => i).filter((i) => isNum(b.lo[i]) && isNum(b.hi[i]));
          if (!idx.length) return;
          const up = idx.map((i, k) => (k ? 'L' : 'M') + round1(sx(pos[i])) + ' ' + round1(sy(b.hi[i]))).join('');
          const down = idx.slice().reverse().map((i) => 'L' + round1(sx(pos[i])) + ' ' + round1(sy(b.lo[i]))).join('');
          S('path', { 'class': 'llc-band', d: up + down + 'Z', fill: BAND, 'fill-opacity': b.alpha, stroke: BAND, 'stroke-opacity': 0.55 }, g);
        });
        if (showRef) S('path', { 'class': 'llc-line', d: pathOf(pos, ref.v, sx, sy), stroke: REF, 'stroke-dasharray': '2 3', fill: 'none' }, g);
        if (showMed) S('path', { 'class': 'llc-line llc-line--median', d: pathOf(pos, median, sx, sy), stroke: MED, 'stroke-dasharray': '7 4', fill: 'none' }, g);

        addCursor(chart, svg, geo, {
          n, xAt: (i) => sx(pos[i]),
          label: 'Projection values. Use left and right arrow keys to move the cursor.',
          content(i) {
            const rows = [];
            const markers = [];
            vb.forEach((b) => rows.push({ c: BAND, n: b.label, v: f(b.lo[i]) + ' \u2013 ' + f(b.hi[i]) }));
            if (showMed) {
              rows.push({ c: MED, n: medianLabel, v: f(median[i]) });
              if (isNum(median[i])) markers.push({ y: sy(median[i]), color: MED });
            }
            if (showRef) {
              rows.push({ c: REF, n: ref.label, v: f(ref.v[i]) });
              if (isNum(ref.v[i])) markers.push({ y: sy(ref.v[i]), color: REF, symbol: 'square' });
            }
            return { title: ax.tip(i), rows, markers };
          },
        });
      };
      chart.start();
      return chart;
    });
  };

  // ============================================================ stacked area

  api.stackedArea = function (container, o) {
    return guard(container, o, (o) => {
      const xs = Array.isArray(o.x) ? o.x : [];
      const n = xs.length;
      const xBase = userFmt(o.xFormat);
      const yBase = userFmt(o.yFormat);
      const fy = yBase || fmtVal;
      const hint = o.xType === 'date' || o.xType === 'category' ? o.xType : null;
      const norm = o.normalize === true;
      const series = (Array.isArray(o.series) ? o.series : []).map((s, i) => {
        s = s || {};
        const vals = Array.from({ length: n }, (_, k) => {
          const v = Array.isArray(s.values) ? num(s.values[k]) : NaN;
          return isNum(v) && v > 0 ? v : 0;
        });
        return { key: 's' + i, idx: i, name: s.name == null ? 'Series ' + (i + 1) : String(s.name), color: safeColor(s.color, PALETTE[i % PALETTE.length]), vals };
      });
      if (!n || !series.length) return emptyState(container, o.title, 'No data to display.');
      if (n < 2) return emptyState(container, o.title, 'Not enough data to draw a chart (at least two x values are needed).');
      if (series.every((s) => s.vals.every((v) => v === 0))) return emptyState(container, o.title, 'No positive values to display.');

      const ax = xAxisSetup(detectX(xs, hint), xs, xBase);
      const chart = createChart(container, 'area', o);
      const totalsAll = xs.map((x, i) => series.reduce((t, s) => t + s.vals[i], 0));
      const last = n - 1;
      chart.setAria('Stacked area chart' + (norm ? ' (shares of total)' : '') + ': ' + chart.title + '. From ' + ax.tip(0) + ' to ' + ax.tip(last) + '. At the end, ' +
        series.slice(0, 6).map((s) => s.name + ' ' + (norm ? pct(totalsAll[last] ? 100 * s.vals[last] / totalsAll[last] : 0) : fy(s.vals[last]))).join(', ') +
        (norm ? '.' : '; total ' + fy(totalsAll[last]) + '.'));
      chart.setLegend(series.map((s) => ({ key: s.key, label: s.name, color: s.color, kind: 'box', alpha: 0.85 })));
      chart.setTable({
        caption: chart.title + ' data',
        headers: [o.xLabel || 'X'].concat(series.map((s) => s.name), ['Total']),
        rows: xs.map((x, i) => [ax.table(i)].concat(series.map((s) => fy(s.vals[i])), [fy(totalsAll[i])])),
        notes: ['Negative or missing values are treated as zero.'],
      });

      chart.draw = (w) => {
        const h = o.height > 120 ? o.height : 320;
        const vis = series.filter((s) => chart.isOn(s.key));
        const totals = xs.map((x, i) => vis.reduce((t, s) => t + s.vals[i], 0));
        const yd = norm
          ? { min: 0, max: 1, ticks: [0, 0.25, 0.5, 0.75, 1] }
          : valueDomain(0, extent(totals)[1], 0, NaN, Math.max(3, Math.round((h - 70) / 48)));
        const yFmt = norm ? (v) => Math.round(v * 100) + '%' : (yBase || fmtAxis);
        const yTitle = o.yLabel || (norm ? 'Share of total' : '');
        const geo = { x0: 14 + (yTitle ? 16 : 0) + maxW(yd.ticks.map(yFmt), 11), x1: w - 18, y0: 10, y1: h - 30 - (o.xLabel ? 18 : 0) };
        const sx = linear(ax.lo, ax.hi, geo.x0, geo.x1);
        const pos = ax.det.mode === 'cat' ? xs.map((x, i) => i) : ax.det.pos;
        const sy = linear(yd.min, yd.max, geo.y1, geo.y0);
        chart.size(w, h);
        const svg = chart.svg;
        const hatch = S('pattern', { id: chart.id + '-hatch', width: 6, height: 6, patternUnits: 'userSpaceOnUse', patternTransform: 'rotate(45)' }, S('defs', null, svg));
        S('line', { x1: 0, y1: 0, x2: 0, y2: 6, stroke: '#fff', 'stroke-width': 1.6, 'stroke-opacity': 0.55 }, hatch);
        drawAxes(svg, geo, w, { yTicks: yd.ticks, sy, yFmt, xLabel: o.xLabel, yLabel: yTitle, xTicks: buildXTicks(ax, sx, geo, xBase) });

        const base = new Array(n).fill(0);
        const tops = [];
        const g = S('g', null, svg);
        vis.forEach((s) => {
          const top = base.map((b, i) => b + (norm ? (totals[i] ? s.vals[i] / totals[i] : 0) : s.vals[i]));
          const fwd = top.map((v, i) => (i ? 'L' : 'M') + round1(sx(pos[i])) + ' ' + round1(sy(v))).join('');
          const back = base.map((v, i) => 'L' + round1(sx(pos[i])) + ' ' + round1(sy(v))).reverse().join('');
          const d = fwd + back + 'Z';
          S('path', { 'class': 'llc-area', d, fill: s.color, 'fill-opacity': 0.85, stroke: '#fff', 'stroke-width': 1 }, g);
          if (s.idx % 2 === 1) S('path', { d, fill: 'url(#' + chart.id + '-hatch)', 'pointer-events': 'none' }, g);
          tops.push(top);
          for (let i = 0; i < n; i += 1) base[i] = top[i];
        });

        addCursor(chart, svg, geo, {
          n, xAt: (i) => sx(pos[i]),
          label: 'Stacked values. Use left and right arrow keys to move the cursor.',
          content(i) {
            const rows = [];
            const markers = [];
            for (let k = vis.length - 1; k >= 0; k -= 1) {
              const s = vis[k];
              const share = totals[i] ? 100 * s.vals[i] / totals[i] : 0;
              rows.push({ c: s.color, n: s.name, v: fy(s.vals[i]) + (norm ? ' (' + pct(share) + ')' : '') });
              markers.push({ y: sy(tops[k][i]), color: s.color });
            }
            if (vis.length > 1) rows.push({ n: 'Total', v: fy(totals[i]) });
            return { title: ax.tip(i), rows, markers };
          },
        });
      };
      chart.start();
      return chart;
    });
  };

  // ================================================================== donut

  function textOn(color) {
    const m = /^#([0-9a-f]{6})$/i.exec(color);
    if (!m) return '#fff';
    const n = parseInt(m[1], 16);
    const lum = (0.299 * (n >> 16) + 0.587 * ((n >> 8) & 255) + 0.114 * (n & 255)) / 255;
    return lum > 0.62 ? '#1c2925' : '#fff';
  }

  api.donut = function (container, o) {
    return guard(container, o, (o) => {
      const fv = userFmt(o.valueFormat) || fmtVal;
      let slices = (Array.isArray(o.slices) ? o.slices : []).map((s, i) => ({
        label: s && s.label != null ? String(s.label) : 'Item ' + (i + 1),
        value: num(s && s.value), color: safeColor(s && s.color, null),
      })).filter((s) => isNum(s.value) && s.value > 0);
      const total = slices.reduce((t, s) => t + s.value, 0);
      if (!slices.length) return emptyState(container, o.title, 'No data to display.');

      const small = slices.filter((s) => s.value / total < 0.005);
      let merged = 0;
      if (small.length > 1) {
        merged = small.length;
        slices = slices.filter((s) => s.value / total >= 0.005);
        slices.push({ label: 'Other', value: small.reduce((t, s) => t + s.value, 0), color: '#8c8c8c' });
      }
      slices.forEach((s, i) => {
        s.color = s.color || PALETTE[i % PALETTE.length];
        s.p = 100 * s.value / total;
      });

      const chart = createChart(container, 'donut', o, { side: true, fixedWidth: 240 });
      chart.setAria('Donut chart: ' + chart.title + '. Total ' + fv(total) + '. ' +
        slices.slice().sort((a, b) => b.value - a.value).slice(0, 5).map((s) => s.label + ' ' + pct(s.p)).join(', ') + '.');

      const ul = H('ul', 'llc-donut-legend', null, chart.body);
      const lis = slices.map((s) => {
        const li = H('li', null, null, ul);
        H('span', 'llc-donut-swatch', null, li).style.background = s.color;
        H('span', 'llc-donut-name', s.label, li);
        H('span', 'llc-donut-value', fv(s.value), li);
        H('span', 'llc-donut-pct', pct(s.p), li);
        return li;
      });
      chart.setTable({
        caption: chart.title + ' data', headers: ['Label', 'Value', 'Percent'],
        rows: slices.map((s) => [s.label, fv(s.value), pct(s.p)]),
        notes: merged ? [merged + ' slices below 0.5% are combined as Other.'] : [],
      });

      chart.draw = () => {
        const size = 240;
        const cx = size / 2;
        const R = 108;
        const r0 = 64;
        chart.size(size, size, true);
        const svg = chart.svg;
        const g = S('g', { 'class': 'llc-slices' }, svg);
        const pt = (r, a) => [cx + r * Math.cos(a), cx + r * Math.sin(a)];
        const paths = [];
        let angle = -Math.PI / 2;
        slices.forEach((s, i) => {
          const a0 = angle;
          const a1 = angle + 2 * Math.PI * s.value / total;
          angle = a1;
          let d;
          if (a1 - a0 >= 2 * Math.PI - 1e-4) {
            d = 'M' + (cx + R) + ' ' + cx + 'A' + R + ' ' + R + ' 0 1 1 ' + (cx - R) + ' ' + cx + 'A' + R + ' ' + R + ' 0 1 1 ' + (cx + R) + ' ' + cx +
              'ZM' + (cx + r0) + ' ' + cx + 'A' + r0 + ' ' + r0 + ' 0 1 0 ' + (cx - r0) + ' ' + cx + 'A' + r0 + ' ' + r0 + ' 0 1 0 ' + (cx + r0) + ' ' + cx + 'Z';
          } else {
            const large = a1 - a0 > Math.PI ? 1 : 0;
            const p = [pt(R, a0), pt(R, a1), pt(r0, a1), pt(r0, a0)].map((q) => round1(q[0]) + ' ' + round1(q[1]));
            d = 'M' + p[0] + 'A' + R + ' ' + R + ' 0 ' + large + ' 1 ' + p[1] + 'L' + p[2] + 'A' + r0 + ' ' + r0 + ' 0 ' + large + ' 0 ' + p[3] + 'Z';
          }
          const el = S('path', {
            'class': 'llc-slice', d, fill: s.color, 'fill-rule': 'evenodd', tabindex: '-1', role: 'img',
            'aria-label': s.label + ': ' + fv(s.value) + ', ' + pct(s.p),
          }, g);
          paths.push(el);
          if (s.p >= 7) {
            const tp = pt((R + r0) / 2, (a0 + a1) / 2);
            T(g, round1(tp[0]), round1(tp[1]), Math.round(s.p) + '%', { 'class': 'llc-slice-text', fill: textOn(s.color), 'text-anchor': 'middle', dy: '0.35em' });
          }
          const setActive = (on) => {
            g.classList.toggle('has-active', on);
            el.classList.toggle('is-active', on);
            lis[i].classList.toggle('is-active', on);
          };
          chart.attachTip(el, () => tipHtml(s.label, [{ c: s.color, n: 'Value', v: fv(s.value) }, { n: 'Share', v: pct(s.p) }]), () => setActive(true), () => setActive(false));
          lis[i].addEventListener('mouseenter', () => setActive(true));
          lis[i].addEventListener('mouseleave', () => setActive(false));
        });
        roving(paths, stepNav(paths.length), 0);
        const cv = o.centerValue != null ? String(o.centerValue) : fv(total);
        const cl = o.centerLabel != null ? String(o.centerLabel) : o.centerValue != null ? '' : 'Total';
        T(svg, cx, cx + (cl ? 2 : 8), cv, { 'class': 'llc-center-value', 'text-anchor': 'middle', 'font-size': cv.length > 9 ? 15 : 21 });
        if (cl) T(svg, cx, cx + 20, trunc(cl, 18), { 'class': 'llc-center-label', 'text-anchor': 'middle' });
      };
      chart.start();
      return chart;
    });
  };

  // ================================================================ heatmap

  const BLUE = [0, 114, 178];
  const ORANGE = [213, 94, 0];
  const mixRgb = (a, b, t) => a.map((v, i) => Math.round(v + (b[i] - v) * clamp(t, 0, 1)));

  api.heatmap = function (container, o) {
    return guard(container, o, (o) => {
      const labels = (Array.isArray(o.labels) ? o.labels : []).map(String);
      const matrix = Array.isArray(o.matrix) ? o.matrix : [];
      const R = matrix.length;
      const C = matrix.reduce((m, r) => Math.max(m, Array.isArray(r) ? r.length : 0), 0);
      if (!R || !C) return emptyState(container, o.title, 'No data to display.');
      const vals = matrix.map((row) => Array.from({ length: C }, (_, j) => (Array.isArray(row) ? num(row[j]) : NaN)));
      const flat = vals.reduce((a, r) => a.concat(r), []).filter(isNum);
      if (!flat.length) return emptyState(container, o.title, 'No values to display.');

      const diverging = o.diverging !== false;
      let min = num(o.min);
      let max = num(o.max);
      if (!isNum(min)) min = diverging ? -1 : Math.min.apply(null, flat);
      if (!isNum(max)) max = diverging ? 1 : Math.max.apply(null, flat);
      if (max <= min) max = min + 1;
      const mid = diverging ? (min < 0 && max > 0 ? 0 : (min + max) / 2) : min;
      const fmt = userFmt(o.format) || ((v) => v.toFixed(2));
      const rowName = (i) => (labels[i] != null ? labels[i] : 'Row ' + (i + 1));
      const colName = (j) => (labels[j] != null ? labels[j] : 'Column ' + (j + 1));

      const rgbAt = (v) => {
        const c = clamp(v, min, max);
        if (!diverging) return mixRgb([255, 255, 255], BLUE, (c - min) / (max - min));
        return c < mid ? mixRgb([255, 255, 255], BLUE, (mid - c) / (mid - min)) : mixRgb([255, 255, 255], ORANGE, (c - mid) / (max - mid));
      };
      const css = (rgb) => 'rgb(' + rgb.join(',') + ')';
      const inkOn = (rgb) => ((0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2]) / 255 > 0.55 ? '#1c2925' : '#fff');
      const hasNull = vals.some((r) => r.some((v) => !isNum(v)));

      const chart = createChart(container, 'heatmap', o);
      let hiPos = null;
      let loPos = null;
      vals.forEach((row, i) => row.forEach((v, j) => {
        if (!isNum(v) || (R === C && i === j)) return;
        if (!hiPos || v > vals[hiPos[0]][hiPos[1]]) hiPos = [i, j];
        if (!loPos || v < vals[loPos[0]][loPos[1]]) loPos = [i, j];
      }));
      chart.setAria('Heatmap: ' + chart.title + '. ' + R + ' rows by ' + C + ' columns, scale ' + fmt(min) + ' to ' + fmt(max) + '.' +
        (hiPos ? ' Highest' + (R === C ? ' off-diagonal' : '') + ': ' + rowName(hiPos[0]) + ' and ' + colName(hiPos[1]) + ' ' + fmt(vals[hiPos[0]][hiPos[1]]) +
          '. Lowest: ' + rowName(loPos[0]) + ' and ' + colName(loPos[1]) + ' ' + fmt(vals[loPos[0]][loPos[1]]) + '.' : ''));
      chart.setTable({
        caption: chart.title + ' data',
        headers: [''].concat(Array.from({ length: C }, (_, j) => colName(j))),
        rows: vals.map((row, i) => [rowName(i)].concat(row.map((v) => (isNum(v) ? fmt(v) : '\u2013')))),
      });

      chart.draw = (w) => {
        const fs = 11;
        const rowTxt = Array.from({ length: R }, (_, i) => rowName(i));
        const colTxt = Array.from({ length: C }, (_, j) => colName(j));
        const left = Math.round(clamp(maxW(rowTxt.map((t) => trunc(t, 18)), fs) + 16, 40, Math.max(70, w * 0.3)));
        const rowChars = Math.max(3, Math.floor((left - 14) / (fs * 0.57)));
        const colShort = colTxt.map((t) => trunc(t, 14));
        const colW = maxW(colShort, fs);
        let right = 12;
        let s = Math.floor((w - left - right) / C);
        const rotated = s < colW + 6;
        if (rotated) {
          right = Math.min(70, Math.round(colW * 0.71) + 8);
          s = Math.floor((w - left - right) / C);
        }
        s = clamp(s, 24, 64);
        const top = rotated ? Math.round(colW * 0.71) + 16 : 26;
        const gridW = s * C;
        const legendY = top + s * R + 24;
        const total = left + gridW + right;
        const barW = Math.min(240, Math.max(120, gridW));
        const noDataBeside = left + barW + 90 <= total;
        chart.size(total, legendY + 36 + (hasNull && !noDataBeside ? 22 : 0), true);
        const svg = chart.svg;
        const defs = S('defs', null, svg);
        const hatch = S('pattern', { id: chart.id + '-hatch', width: 6, height: 6, patternUnits: 'userSpaceOnUse', patternTransform: 'rotate(45)' }, defs);
        S('rect', { width: 6, height: 6, fill: '#eef0ed' }, hatch);
        S('line', { x1: 0, y1: 0, x2: 0, y2: 6, stroke: '#b3bbb5', 'stroke-width': 1.6 }, hatch);
        const grad = S('linearGradient', { id: chart.id + '-grad', x1: 0, x2: 1, y1: 0, y2: 0 }, defs);
        for (let k = 0; k <= 10; k += 1) S('stop', { offset: k * 10 + '%', 'stop-color': css(rgbAt(min + (max - min) * k / 10)) }, grad);

        rowTxt.forEach((t, i) => {
          const el = T(svg, left - 8, top + i * s + s / 2, trunc(t, rowChars), { 'class': 'llc-axis-text', 'text-anchor': 'end', dy: '0.32em' });
          if (t.length > rowChars) S('title', null, el).textContent = t;
        });
        colShort.forEach((t, j) => {
          const cx = left + j * s + s / 2;
          const el = rotated
            ? T(svg, cx, top - 8, t, { 'class': 'llc-axis-text', 'text-anchor': 'start', transform: 'rotate(-45 ' + cx + ' ' + (top - 8) + ')' })
            : T(svg, cx, top - 9, t, { 'class': 'llc-axis-text', 'text-anchor': 'middle' });
          if (t !== colTxt[j]) S('title', null, el).textContent = colTxt[j];
        });

        const grid = S('g', { role: 'group', 'aria-label': 'Heatmap cells. Use arrow keys to move between cells.' }, svg);
        const cells = [];
        vals.forEach((row, i) => row.forEach((v, j) => {
          const ok = isNum(v);
          const rgb = ok ? rgbAt(v) : null;
          const text = ok ? fmt(v) : '';
          const cell = S('g', {
            'class': 'llc-cell', tabindex: '-1', role: 'img',
            'aria-label': rowName(i) + ', ' + colName(j) + ': ' + (ok ? text : 'no data'),
          }, grid);
          S('rect', { 'class': 'llc-cell-bg', x: left + j * s, y: top + i * s, width: s, height: s, fill: ok ? css(rgb) : 'url(#' + chart.id + '-hatch)' }, cell);
          if (ok && s >= tw(text, fs) + 8) {
            T(cell, left + j * s + s / 2, top + i * s + s / 2, text, { 'class': 'llc-cell-text', fill: inkOn(rgb), 'text-anchor': 'middle', dy: '0.35em' });
          }
          chart.attachTip(cell, () => tipHtml(rowName(i) + ' \u00d7 ' + colName(j), [{ c: ok ? css(rgb) : null, n: 'Value', v: ok ? text : 'No data' }]));
          cells.push(cell);
        }));
        roving(cells, (idx, key) => {
          const i = Math.floor(idx / C);
          const j = idx % C;
          if (key === 'ArrowRight') return j < C - 1 ? idx + 1 : null;
          if (key === 'ArrowLeft') return j > 0 ? idx - 1 : null;
          if (key === 'ArrowDown') return i < R - 1 ? idx + C : null;
          if (key === 'ArrowUp') return i > 0 ? idx - C : null;
          if (key === 'Home') return i * C;
          if (key === 'End') return i * C + C - 1;
          return null;
        }, 0);

        S('rect', { x: left, y: legendY, width: barW, height: 10, fill: 'url(#' + chart.id + '-grad)', stroke: '#d5ddd5', rx: 2 }, svg);
        const marks = [[min, 'start', left], [max, 'end', left + barW]];
        if (diverging && min < mid && mid < max) marks.splice(1, 0, [mid, 'middle', left + barW * (mid - min) / (max - min)]);
        marks.forEach((m) => T(svg, m[2], legendY + 24, fmt(m[0]), { 'class': 'llc-axis-text', 'text-anchor': m[1] }));
        if (hasNull) {
          const nx = noDataBeside ? left + barW + 20 : left;
          const ny = noDataBeside ? legendY : legendY + 36;
          S('rect', { x: nx, y: ny, width: 14, height: 10, fill: 'url(#' + chart.id + '-hatch)', stroke: '#b3bbb5' }, svg);
          T(svg, nx + 20, ny + 9, 'No data', { 'class': 'llc-axis-text' });
        }
      };
      chart.start();
      return chart;
    });
  };

  // ================================================================= scatter

  api.scatter = function (container, o) {
    return guard(container, o, (o) => {
      const xBase = userFmt(o.xFormat);
      const yBase = userFmt(o.yFormat);
      const fx = xBase || fmtVal;
      const fy = yBase || fmtVal;
      const xName = o.xLabel ? String(o.xLabel) : 'X';
      const yName = o.yLabel ? String(o.yLabel) : 'Y';

      const groups = new Map();
      const addGroup = (name, def) => {
        const i = groups.size;
        const symbol = def && SYMBOLS.indexOf(def.symbol) >= 0 ? def.symbol : SYMBOLS[i % SYMBOLS.length];
        groups.set(name, { key: 'g' + i, name, color: safeColor(def && def.color, PALETTE[i % PALETTE.length]), symbol });
      };
      (Array.isArray(o.groups) ? o.groups : []).forEach((g) => { if (g && g.name != null && !groups.has(String(g.name))) addGroup(String(g.name), g); });

      const points = [];
      (Array.isArray(o.points) ? o.points : []).forEach((p, i) => {
        p = p || {};
        const x = num(p.x);
        const y = num(p.y);
        if (!isNum(x) || !isNum(y)) return;
        const gname = p.group != null ? String(p.group) : 'Points';
        if (!groups.has(gname)) addGroup(gname, null);
        points.push({ id: p.id != null ? p.id : i, x, y, label: p.label != null ? String(p.label) : '', group: groups.get(gname), size: num(p.size), emphasis: p.emphasis === true, raw: p });
      });
      if (!points.length) return emptyState(container, o.title, 'No data to display.');
      // Groups that no point uses are not offered in the legend.
      const used = Array.from(groups.values()).filter((g) => points.some((p) => p.group === g));

      const curves = (Array.isArray(o.curves) ? o.curves : []).map((c, i) => {
        c = c || {};
        const pts = (Array.isArray(c.points) ? c.points : []).map((p) => ({ x: num(p && p.x), y: num(p && p.y) })).filter((p) => isNum(p.x) && isNum(p.y));
        return { key: 'c' + i, name: c.name != null ? String(c.name) : 'Curve ' + (i + 1), color: safeColor(c.color, PALETTE[(groups.size + i) % PALETTE.length]), dash: c.dashed ? '7 4' : '', pts };
      }).filter((c) => c.pts.length > 1);

      const chart = createChart(container, 'scatter', o);
      chart.state.selected = o.selectedId != null ? o.selectedId : null;
      const [xLo, xHi] = extent(points.map((p) => p.x));
      const [yLo, yHi] = extent(points.map((p) => p.y));
      chart.setAria('Scatter plot: ' + chart.title + '. ' + points.length + ' point' + (points.length === 1 ? '' : 's') + '. ' +
        xName + ' from ' + fx(xLo) + ' to ' + fx(xHi) + '; ' + yName + ' from ' + fy(yLo) + ' to ' + fy(yHi) + '. ' +
        used.map((g) => g.name + ': ' + points.filter((p) => p.group === g).length).join(', ') + '.' +
        (curves.length ? ' Curves: ' + curves.map((c) => c.name).join(', ') + '.' : ''));
      chart.setLegend(used.map((g) => ({ key: g.key, label: g.name, color: g.color, symbol: g.symbol, kind: 'marker' }))
        .concat(curves.map((c) => ({ key: c.key, label: c.name, color: c.color, dash: c.dash, kind: 'line' }))));

      const sizes = extent(points.map((p) => p.size));
      const radius = (p) => {
        if (!sizes || !isNum(p.size)) return 5.5;
        return sizes[1] === sizes[0] ? 7 : 4 + 7 * Math.sqrt((p.size - sizes[0]) / (sizes[1] - sizes[0]));
      };
      chart.setTable({
        caption: chart.title + ' data',
        headers: ['Point', 'Group', xName, yName].concat(sizes ? ['Size'] : []),
        rows: points.map((p) => [p.label || String(p.id), p.group.name, fx(p.x), fy(p.y)].concat(sizes ? [isNum(p.size) ? fmtVal(p.size) : '\u2013'] : [])),
        textCols: [1],
      });

      chart.draw = (w) => {
        const h = o.height > 160 ? o.height : 380;
        const vp = points.filter((p) => chart.isOn(p.group.key));
        const vc = curves.filter((c) => chart.isOn(c.key));
        const xsAll = vp.map((p) => p.x).concat(...vc.map((c) => c.pts.map((q) => q.x)));
        const ysAll = vp.map((p) => p.y).concat(...vc.map((c) => c.pts.map((q) => q.y)));
        const [x0v, x1v] = extent(xsAll) || [xLo, xHi];
        const [y0v, y1v] = extent(ysAll) || [yLo, yHi];
        const padOf = (a, b) => (b > a ? (b - a) * 0.05 : 0);
        const yd = valueDomain(y0v - padOf(y0v, y1v), y1v + padOf(y0v, y1v), NaN, NaN, Math.max(3, Math.round((h - 70) / 48)));
        const yLabels = yd.ticks.map(yBase || fmtAxis);
        const geo = { x0: 16 + 16 + maxW(yLabels, 11), x1: w - 22, y0: 12, y1: h - 52 };
        const xd = valueDomain(x0v - padOf(x0v, x1v), x1v + padOf(x0v, x1v), NaN, NaN, Math.max(2, Math.floor((geo.x1 - geo.x0) / 80)));
        const sx = linear(xd.min, xd.max, geo.x0, geo.x1);
        const sy = linear(yd.min, yd.max, geo.y1, geo.y0);
        chart.size(w, h);
        const svg = chart.svg;
        drawAxes(svg, geo, w, {
          yTicks: yd.ticks, sy, yFmt: yBase || fmtAxis, xLabel: xName, yLabel: yName,
          xTicks: xd.ticks.map((v) => ({ px: sx(v), label: (xBase || fmtAxis)(v) })),
        });
        const clip = S('clipPath', { id: chart.id + '-clip' }, S('defs', null, svg));
        S('rect', { x: geo.x0, y: geo.y0 - 4, width: geo.x1 - geo.x0, height: geo.y1 - geo.y0 + 8 }, clip);
        const cg = S('g', { 'clip-path': 'url(#' + chart.id + '-clip)' }, svg);
        vc.forEach((c) => S('path', { 'class': 'llc-line', d: pathOf(c.pts.map((p) => p.x), c.pts.map((p) => p.y), sx, sy), stroke: c.color, 'stroke-dasharray': c.dash, fill: 'none' }, cg));

        const pg = S('g', { role: 'group', 'aria-label': 'Points. Use arrow keys to move between points, Enter to select.' }, svg);
        const labelLayer = S('g', { 'pointer-events': 'none' }, svg);
        const nodes = [];
        const paint = () => nodes.forEach((n, i) => {
          const on = chart.state.selected != null && vp[i].id === chart.state.selected;
          n.classList.toggle('is-selected', on);
          n.setAttribute('aria-pressed', on ? 'true' : 'false');
        });
        const select = (p) => {
          chart.state.selected = p.id;
          paint();
          if (typeof o.onSelect === 'function') {
            try { o.onSelect(p.raw); } catch (e) { if (api.debug) throw e; }
          }
        };
        vp.forEach((p) => {
          const px = sx(p.x);
          const py = sy(p.y);
          const r = radius(p);
          const node = S('g', {
            'class': 'llc-point', tabindex: '-1', role: 'button', 'aria-pressed': 'false',
            'aria-label': (p.label || String(p.id)) + ', ' + p.group.name + ', ' + xName + ' ' + fx(p.x) + ', ' + yName + ' ' + fy(p.y),
          }, pg);
          S('circle', { 'class': 'llc-point-halo', cx: px, cy: py, r: r + 6, fill: 'transparent' }, node);
          S('circle', { 'class': 'llc-sel-ring', cx: px, cy: py, r: r + 4, fill: 'none' }, node);
          marker(node, p.group.symbol, px, py, r, { fill: p.group.color, 'fill-opacity': 0.88, stroke: '#fff', 'stroke-width': 1.4 });
          if (p.emphasis && p.label) {
            const flip = px + tw(p.label, 11) + r + 8 > geo.x1;
            T(labelLayer, flip ? px - r - 5 : px + r + 5, py, p.label, { 'class': 'llc-point-label', 'text-anchor': flip ? 'end' : 'start', dy: '0.32em' });
          }
          chart.attachTip(node, () => tipHtml(p.label || String(p.id), [
            { c: p.group.color, n: p.group.name },
            { n: xName, v: fx(p.x) },
            { n: yName, v: fy(p.y) },
          ].concat(isNum(p.size) ? [{ n: 'Size', v: fmtVal(p.size) }] : [])));
          node.addEventListener('click', () => select(p));
          node.addEventListener('keydown', (e) => {
            if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); select(p); }
          });
          nodes.push(node);
        });
        paint();

        // Arrow keys jump to the nearest point in that direction.
        const dirs = { ArrowRight: [1, 0], ArrowLeft: [-1, 0], ArrowDown: [0, 1], ArrowUp: [0, -1] };
        const px = vp.map((p) => sx(p.x));
        const py = vp.map((p) => sy(p.y));
        const sel = vp.findIndex((p) => p.id === chart.state.selected);
        roving(nodes, (i, key) => {
          if (key === 'Home' || key === 'End') {
            let best = 0;
            vp.forEach((p, k) => { if (key === 'Home' ? p.x < vp[best].x : p.x > vp[best].x) best = k; });
            return best;
          }
          const d = dirs[key];
          if (!d) return null;
          let best = null;
          let bestCost = Infinity;
          vp.forEach((p, k) => {
            const dx = (px[k] - px[i]) * d[0] + (py[k] - py[i]) * d[1];
            if (k === i || dx <= 0) return;
            const off = Math.abs((px[k] - px[i]) * d[1]) + Math.abs((py[k] - py[i]) * d[0]);
            if (dx + 2 * off < bestCost) { bestCost = dx + 2 * off; best = k; }
          });
          return best;
        }, sel >= 0 ? sel : 0);
      };
      chart.start();
      return chart;
    });
  };

  // =============================================================== candlestick

  const UP = PALETTE[2];
  const DOWN = PALETTE[5];
  const MAX_CANDLES = 260;

  api.candlestick = function (container, o) {
    return guard(container, o, (o) => {
      const yBase = userFmt(o.yFormat);
      const fy = yBase || fmtVal;
      let dropped = 0;
      const raw = Array.isArray(o.candles) ? o.candles : [];
      const all = raw.map((c) => {
        c = c || {};
        return { date: c.date == null ? '' : String(c.date), t: parseDate(c.date), open: num(c.open), high: num(c.high), low: num(c.low), close: num(c.close), volume: num(c.volume) };
      }).filter((c) => isNum(c.open) && isNum(c.high) && isNum(c.low) && isNum(c.close));
      dropped = raw.length - all.length;
      if (!all.length) return emptyState(container, o.title, 'No data to display.');
      if (all.every((c) => isNum(c.t))) all.sort((a, b) => a.t - b.t);
      const candles = all.slice(-MAX_CANDLES);
      const n = candles.length;
      const hasVol = candles.some((c) => isNum(c.volume) && c.volume > 0);
      const dateText = (c) => (isNum(c.t) ? longDate(c.t) : c.date);
      const changeOf = (i) => {
        const base = i > 0 ? candles[i - 1].close : candles[i].open;
        const d = candles[i].close - base;
        return { d, p: base ? 100 * d / base : NaN };
      };
      const signed = (v, txt) => (v > 0 ? '+' : v < 0 ? '\u2212' : '') + txt;
      const changeText = (i) => {
        const ch = changeOf(i);
        return isNum(ch.p) ? signed(ch.d, Math.abs(ch.p).toFixed(2) + '%') : '\u2013';
      };

      const chart = createChart(container, 'candles', o);
      const first = candles[0];
      const lastC = candles[n - 1];
      const lows = extent(candles.map((c) => c.low));
      const highs = extent(candles.map((c) => c.high));
      chart.setAria('Candlestick chart: ' + chart.title + '. ' + n + ' candle' + (n === 1 ? '' : 's') + ' from ' + dateText(first) + ' to ' + dateText(lastC) +
        '. Close moved from ' + fy(first.close) + ' to ' + fy(lastC.close) + '. Lowest ' + fy(lows[0]) + ', highest ' + fy(highs[1]) + '.');
      chart.setLegend([
        { key: 'up', label: 'Up (close \u2265 open, hollow)', color: UP, kind: 'box', alpha: 0 },
        { key: 'down', label: 'Down (close < open, filled)', color: DOWN, kind: 'box', alpha: 1 },
      ], { force: true, interactive: false });
      const notes = [];
      if (all.length > MAX_CANDLES) notes.push('Showing the most recent ' + MAX_CANDLES + ' of ' + all.length + ' candles.');
      if (dropped) notes.push(dropped + ' incomplete candle' + (dropped === 1 ? ' was' : 's were') + ' skipped.');
      chart.setTable({
        caption: chart.title + ' data',
        headers: ['Date', 'Open', 'High', 'Low', 'Close'].concat(hasVol ? ['Volume'] : [], ['Change']),
        rows: candles.map((c, i) => [isNum(c.t) ? isoDate(c.t) : c.date, fy(c.open), fy(c.high), fy(c.low), fy(c.close)]
          .concat(hasVol ? [isNum(c.volume) ? fmtVal(c.volume) : '\u2013'] : [], [changeText(i)])),
        notes,
      });

      chart.draw = (w) => {
        const h = o.height > 180 ? o.height : hasVol ? 400 : 340;
        const fyAxis = yBase || fmtAxis;
        const plotH = h - 36 - 10;
        const priceH = hasVol ? Math.round(plotH * 0.74) : plotH;
        const yd = valueDomain(lows[0], highs[1], NaN, NaN, Math.max(3, Math.round((priceH - 10) / 46)));
        const geo = { x0: 14 + maxW(yd.ticks.map(fyAxis), 11), x1: w - 14, y0: 10, y1: 10 + plotH };
        const sy = linear(yd.min, yd.max, 10 + priceH, 10);
        const step = (geo.x1 - geo.x0) / n;
        const cx = (i) => geo.x0 + (i + 0.5) * step;
        const bw = clamp(step * 0.62, 1, 16);
        const span = isNum(first.t) && isNum(lastC.t) ? (lastC.t - first.t) / DAY : 0;
        const label = (c) => {
          if (!isNum(c.t)) return trunc(c.date, 10);
          const d = new Date(c.t);
          return span > 500 ? MONTHS[d.getUTCMonth()] + ' ' + d.getUTCFullYear() : MONTHS[d.getUTCMonth()] + ' ' + d.getUTCDate();
        };
        const k = Math.max(1, Math.ceil(n / Math.max(2, Math.floor((geo.x1 - geo.x0) / 80))));
        const xTicks = [];
        for (let i = 0; i < n; i += k) xTicks.push({ px: cx(i), label: label(candles[i]) });
        chart.size(w, h);
        const svg = chart.svg;
        drawAxes(svg, geo, w, { yTicks: yd.ticks.filter((t) => t >= yd.min && t <= yd.max), sy, yFmt: fyAxis, xTicks, yLabel: '' });
        const g = S('g', null, svg);
        const vMax = hasVol ? Math.max.apply(null, candles.map((c) => (isNum(c.volume) ? c.volume : 0))) : 0;
        const vTop = 10 + priceH + 20;
        if (hasVol) {
          S('line', { 'class': 'llc-grid', x1: geo.x0, x2: geo.x1, y1: vTop, y2: vTop }, svg);
          T(svg, geo.x0 - 8, vTop, fmtAxis(vMax), { 'class': 'llc-axis-text', 'text-anchor': 'end', dy: '0.32em' });
          T(svg, geo.x0 + 2, vTop - 5, 'Volume', { 'class': 'llc-axis-text' });
        }
        candles.forEach((c, i) => {
          const up = c.close >= c.open;
          const color = up ? UP : DOWN;
          const x = cx(i);
          S('line', { 'class': 'llc-wick', x1: x, x2: x, y1: sy(c.high), y2: sy(c.low), stroke: color }, g);
          const yTop = Math.min(sy(c.open), sy(c.close));
          S('rect', {
            'class': 'llc-candle', x: x - bw / 2, y: yTop, width: bw, height: Math.max(1.5, Math.abs(sy(c.open) - sy(c.close))),
            stroke: color, fill: up ? '#fff' : color,
          }, g);
          if (hasVol && isNum(c.volume) && c.volume > 0) {
            const vh = Math.max(1, (geo.y1 - vTop) * c.volume / vMax);
            S('rect', { 'class': 'llc-vol', x: x - bw / 2, y: geo.y1 - vh, width: bw, height: vh, stroke: color, fill: up ? '#fff' : color, 'fill-opacity': up ? 1 : 0.7 }, g);
          }
        });
        addCursor(chart, svg, geo, {
          n, xAt: cx,
          label: 'Candles. Use left and right arrow keys to move the cursor.',
          content(i) {
            const c = candles[i];
            const up = c.close >= c.open;
            const rows = [
              { c: up ? UP : DOWN, n: up ? 'Up day' : 'Down day' },
              { n: 'Open', v: fy(c.open) }, { n: 'High', v: fy(c.high) }, { n: 'Low', v: fy(c.low) }, { n: 'Close', v: fy(c.close) },
            ];
            if (isNum(c.volume)) rows.push({ n: 'Volume', v: fmtVal(c.volume) });
            rows.push({ n: i > 0 ? 'Change vs prior close' : 'Change vs open', v: changeText(i) });
            return { title: dateText(c), rows };
          },
        });
      };
      chart.start();
      return chart;
    });
  };

  // ================================================================= bar chart

  api.bar = function (container, o) {
    return guard(container, o, (o) => {
      const fv = userFmt(o.valueFormat) || fmtVal;
      const fvAxis = userFmt(o.valueFormat) || fmtAxis;
      const horizontal = o.horizontal === true;
      const groups = new Map();
      const addGroup = (name, color) => {
        groups.set(name, { key: 'g' + groups.size, name, color: safeColor(color, PALETTE[groups.size % PALETTE.length]) });
      };
      (Array.isArray(o.groups) ? o.groups : []).forEach((g) => { if (g && g.name != null && !groups.has(String(g.name))) addGroup(String(g.name), g.color); });
      let skipped = 0;
      const bars = [];
      (Array.isArray(o.bars) ? o.bars : []).forEach((b) => {
        b = b || {};
        const value = num(b.value);
        if (!isNum(value)) { skipped += 1; return; }
        let group = null;
        if (b.group != null) {
          if (!groups.has(String(b.group))) addGroup(String(b.group), null);
          group = groups.get(String(b.group));
        }
        bars.push({ label: b.label == null ? '' : String(b.label), value, group, color: safeColor(b.color, group ? group.color : PALETTE[0]) });
      });
      if (!bars.length) return emptyState(container, o.title, 'No data to display.');
      const usedGroups = Array.from(groups.values()).filter((g) => bars.some((b) => b.group === g));
      const ref = num(o.referenceValue);
      const refLabel = o.referenceLabel != null ? String(o.referenceLabel) : '';

      const chart = createChart(container, 'bar', o);
      const hi = bars.reduce((a, b) => (b.value > a.value ? b : a));
      const lo = bars.reduce((a, b) => (b.value < a.value ? b : a));
      chart.setAria('Bar chart: ' + chart.title + '. ' + bars.length + ' bar' + (bars.length === 1 ? '' : 's') + '. Highest: ' + hi.label + ' ' + fv(hi.value) +
        '. Lowest: ' + lo.label + ' ' + fv(lo.value) + '.' + (isNum(ref) ? ' Reference ' + (refLabel ? refLabel + ' ' : '') + fv(ref) + '.' : ''));
      chart.setLegend(usedGroups.map((g) => ({ key: g.key, label: g.name, color: g.color, kind: 'box', alpha: 1 })));
      chart.setTable({
        caption: chart.title + ' data',
        headers: ['Label'].concat(usedGroups.length ? ['Group'] : [], ['Value']),
        rows: bars.map((b) => [b.label].concat(usedGroups.length ? [b.group ? b.group.name : '\u2013'] : [], [fv(b.value)])),
        textCols: [1],
        notes: skipped ? [skipped + ' bar' + (skipped === 1 ? ' with a missing value was' : 's with missing values were') + ' skipped.'] : [],
      });

      chart.draw = (w) => {
        const vis = bars.filter((b) => !b.group || chart.isOn(b.group.key));
        const n = vis.length;
        const vals = vis.map((b) => b.value).concat(isNum(ref) ? [ref] : []);
        const [vLo, vHi] = extent(vals) || [0, 1];
        const short = vis.map((b) => trunc(b.label, 18));
        const labelW = maxW(short, 11);
        const svg = chart.svg;
        const defs = S('defs', null, svg);
        const stripe = S('pattern', { id: chart.id + '-neg', width: 6, height: 6, patternUnits: 'userSpaceOnUse', patternTransform: 'rotate(45)' }, defs);
        S('line', { x1: 0, y1: 0, x2: 0, y2: 6, stroke: '#fff', 'stroke-width': 2, 'stroke-opacity': 0.65 }, stripe);
        const draw = (b, x, y, ww, hh, node) => {
          S('rect', { 'class': 'llc-bar-rect', x, y, width: Math.max(ww, 0.5), height: Math.max(hh, 0.5), fill: b.color, rx: 1.5 }, node);
          if (b.value < 0) S('rect', { x, y, width: Math.max(ww, 0.5), height: Math.max(hh, 0.5), fill: 'url(#' + chart.id + '-neg)', 'pointer-events': 'none' }, node);
        };
        const items = [];
        const mk = (b, parent, i) => {
          const node = S('g', {
            'class': 'llc-bar', tabindex: '-1', role: 'img',
            'aria-label': b.label + (b.group ? ', ' + b.group.name : '') + ': ' + fv(b.value),
          }, parent);
          chart.attachTip(node, () => tipHtml(b.label, [{ c: b.color, n: b.group ? b.group.name : 'Value', v: fv(b.value) }].concat(b.value < 0 ? [{ n: 'Negative value' }] : [])));
          items[i] = node;
          return node;
        };

        if (!horizontal) {
          const h = o.height > 140 ? o.height : 320;
          const yd = valueDomain(Math.min(0, vLo), Math.max(0, vHi), NaN, NaN, Math.max(3, Math.round((h - 70) / 48)));
          const x0 = 14 + maxW(yd.ticks.map(fvAxis), 11);
          const band = (w - 16 - x0) / n;
          const rotated = labelW > band - 6;
          const geo = { x0, x1: w - 16, y0: 12, y1: h - (rotated ? Math.round(Math.min(labelW, 110) * 0.6) + 16 : 28) };
          const sy = linear(yd.min, yd.max, geo.y1, geo.y0);
          chart.size(w, h);
          drawAxes(svg, geo, w, { yTicks: yd.ticks, sy, yFmt: fvAxis, xTicks: [] });
          const zero = sy(0);
          S('line', { 'class': 'llc-zero', x1: geo.x0, x2: geo.x1, y1: zero, y2: zero }, svg);
          const g = S('g', { role: 'group', 'aria-label': 'Bars. Use arrow keys to move between bars.' }, svg);
          const bwid = clamp(band * 0.66, 3, 64);
          vis.forEach((b, i) => {
            const cx = geo.x0 + (i + 0.5) * band;
            const top = Math.min(sy(b.value), zero);
            const node = mk(b, g, i);
            S('rect', { x: cx - band / 2, y: geo.y0, width: band, height: geo.y1 - geo.y0, fill: 'transparent' }, node);
            draw(b, cx - bwid / 2, top, bwid, Math.abs(sy(b.value) - zero), node);
            if (n <= 24 && tw(fv(b.value), 10) <= band - 2) {
              T(node, cx, b.value >= 0 ? top - 4 : top + Math.abs(sy(b.value) - zero) + 11, fv(b.value), { 'class': 'llc-bar-value', 'text-anchor': 'middle' });
            }
            const lab = T(svg, cx, geo.y1 + 16, short[i], rotated
              ? { 'class': 'llc-axis-text', 'text-anchor': 'end', transform: 'rotate(-35 ' + cx + ' ' + (geo.y1 + 16) + ')' }
              : { 'class': 'llc-axis-text', 'text-anchor': 'middle' });
            if (short[i] !== b.label) S('title', null, lab).textContent = b.label;
          });
          if (isNum(ref)) {
            S('line', { 'class': 'llc-ref', x1: geo.x0, x2: geo.x1, y1: sy(ref), y2: sy(ref) }, svg);
            if (refLabel) T(svg, geo.x1 - 4, sy(ref) - 5, refLabel, { 'class': 'llc-ref-text', 'text-anchor': 'end' });
          }
        } else {
          const rowH = 30;
          const h = o.height > 140 ? o.height : n * rowH + 52;
          const lw = Math.round(clamp(labelW + 14, 50, w * 0.38));
          const chars = Math.max(3, Math.floor((lw - 14) / 6.3));
          const geo = { x0: lw, x1: w - 54, y0: isNum(ref) && refLabel ? 20 : 8, y1: h - 34 };
          const xd = valueDomain(Math.min(0, vLo), Math.max(0, vHi), NaN, NaN, Math.max(2, Math.floor((geo.x1 - geo.x0) / 80)));
          const sx = linear(xd.min, xd.max, geo.x0, geo.x1);
          const band = (geo.y1 - geo.y0) / n;
          chart.size(w, h);
          xd.ticks.forEach((v) => {
            S('line', { 'class': 'llc-grid', x1: sx(v), x2: sx(v), y1: geo.y0, y2: geo.y1 }, svg);
            const lab = fvAxis(v);
            const half = tw(lab, 11) / 2;
            T(svg, sx(v), geo.y1 + 17, lab, { 'class': 'llc-axis-text', 'text-anchor': sx(v) + half > w ? 'end' : 'middle' });
          });
          S('line', { 'class': 'llc-axis-line', x1: geo.x0, x2: geo.x1, y1: geo.y1, y2: geo.y1 }, svg);
          const zero = sx(0);
          S('line', { 'class': 'llc-zero', x1: zero, x2: zero, y1: geo.y0, y2: geo.y1 }, svg);
          const g = S('g', { role: 'group', 'aria-label': 'Bars. Use arrow keys to move between bars.' }, svg);
          const bh = clamp(band * 0.62, 4, 30);
          vis.forEach((b, i) => {
            const cy = geo.y0 + (i + 0.5) * band;
            const node = mk(b, g, i);
            S('rect', { x: geo.x0, y: cy - band / 2, width: geo.x1 - geo.x0, height: band, fill: 'transparent' }, node);
            const left = Math.min(sx(b.value), zero);
            draw(b, left, cy - bh / 2, Math.abs(sx(b.value) - zero), bh, node);
            const txt = fv(b.value);
            const room = b.value >= 0 ? w - sx(b.value) - 4 : sx(b.value) - 4;
            if (tw(txt, 10) <= room) {
              T(node, b.value >= 0 ? sx(b.value) + 5 : sx(b.value) - 5, cy, txt, { 'class': 'llc-bar-value', 'text-anchor': b.value >= 0 ? 'start' : 'end', dy: '0.32em' });
            }
            const lab = T(svg, geo.x0 - 8, cy, trunc(b.label, chars), { 'class': 'llc-axis-text', 'text-anchor': 'end', dy: '0.32em' });
            if (b.label.length > chars) S('title', null, lab).textContent = b.label;
          });
          if (isNum(ref)) {
            S('line', { 'class': 'llc-ref', x1: sx(ref), x2: sx(ref), y1: geo.y0, y2: geo.y1 }, svg);
            if (refLabel) T(svg, sx(ref), geo.y0 - 6, refLabel, { 'class': 'llc-ref-text', 'text-anchor': 'middle' });
          }
        }
        roving(items, stepNav(items.length), 0);
      };
      chart.start();
      return chart;
    });
  };

  // ============================================================== sparkline

  api.sparkline = function (container, o) {
    if (!container || typeof container.appendChild !== 'function') return { destroy() {} };
    o = o && typeof o === 'object' ? o : {};
    clear(container);
    const vals = (Array.isArray(o.values) ? o.values : []).map(num).filter(isNum);
    const w = o.width > 0 ? o.width : 96;
    const h = o.height > 0 ? o.height : 28;
    if (vals.length < 2) {
      const e = H('span', 'llc-empty llc-empty--inline', '\u2013', container);
      e.setAttribute('role', 'img');
      e.setAttribute('aria-label', o.ariaLabel ? String(o.ariaLabel) : 'No trend data');
      return { destroy() { clear(container); } };
    }
    const [lo, hi] = extent(vals);
    const first = vals[0];
    const lastV = vals[vals.length - 1];
    const color = safeColor(o.color, lastV >= first ? PALETTE[2] : PALETTE[5]);
    const sx = linear(0, vals.length - 1, 2, w - 4);
    const sy = linear(lo, hi, h - 3, 3);
    const svg = S('svg', {
      'class': 'llc-sparkline', width: w, height: h, viewBox: '0 0 ' + w + ' ' + h, role: 'img', focusable: 'false',
      'aria-label': o.ariaLabel ? String(o.ariaLabel) : 'Trend of ' + vals.length + ' values, from ' + fmtVal(first) + ' to ' + fmtVal(lastV) + ', low ' + fmtVal(lo) + ', high ' + fmtVal(hi) + '.',
    }, container);
    S('path', { 'class': 'llc-spark-line', d: pathOf(vals.map((v, i) => i), vals, sx, sy), stroke: color, fill: 'none' }, svg);
    S('circle', { cx: sx(vals.length - 1), cy: sy(lastV), r: 2.4, fill: color }, svg);
    return { destroy() { clear(container); } };
  };

  window.LLCharts = api;
}());
