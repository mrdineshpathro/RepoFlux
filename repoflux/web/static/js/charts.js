/* Zero-dependency responsive SVG charts for offline Android Termux performance */
window.RF = window.RF || {};

(function (RF) {
  "use strict";

  const PALETTE = ["#22d3ee", "#a855f7", "#22c55e", "#f59e0b", "#38bdf8", "#f472b6", "#34d399", "#fb7185", "#818cf8", "#facc15"];

  function emptyMsg(el, text) {
    el.innerHTML = `<div class="empty">${RF.esc(text || "No recorded observations in this range yet.")}</div>`;
  }

  RF.renderBarChart = function (el, items, opts) {
    if (!el) return;
    const data = (items || []).filter((d) => d && Number.isFinite(Number(d.value)));
    if (!data.length) return emptyMsg(el, opts && opts.empty);
    const W = 520, H = 190, padL = 38, padR = 10, padT = 12, padB = 34;
    const color = (opts && opts.color) || "#22d3ee";
    const maxV = Math.max(1, ...data.map((d) => Number(d.value)));
    const plotW = W - padL - padR, plotH = H - padT - padB;
    const step = plotW / data.length;
    const bw = Math.max(4, Math.min(36, step * 0.68));
    let svg = `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="${RF.esc((opts && opts.title) || "Bar chart")}">`;
    for (let i = 0; i <= 3; i++) {
      const y = padT + (plotH * i) / 3;
      const lbl = Math.round(maxV * (1 - i / 3));
      svg += `<line x1="${padL}" y1="${y}" x2="${W - padR}" y2="${y}" stroke="currentColor" stroke-opacity="0.1"/>`;
      svg += `<text x="${padL - 5}" y="${y + 4}" text-anchor="end" font-size="10" fill="#94a3b8">${lbl}</text>`;
    }
    const showEvery = Math.max(1, Math.ceil(data.length / 7));
    data.forEach((d, i) => {
      const v = Number(d.value);
      const bh = (v / maxV) * plotH;
      const x = padL + i * step + (step - bw) / 2;
      const y = padT + plotH - bh;
      const c = (opts && opts.multiColor) ? PALETTE[i % PALETTE.length] : color;
      svg += `<rect x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${bw.toFixed(1)}" height="${bh.toFixed(1)}" rx="3" fill="${c}"><title>${RF.esc(d.label)}: ${RF.esc(v)}</title></rect>`;
      if (i % showEvery === 0 || i === data.length - 1) {
        const shortLbl = String(d.label || "").slice(0, 10);
        svg += `<text x="${(x + bw / 2).toFixed(1)}" y="${H - 10}" text-anchor="middle" font-size="9.5" fill="#94a3b8">${RF.esc(shortLbl)}</text>`;
      }
    });
    svg += "</svg>";
    el.innerHTML = svg;
  };

  RF.renderLineChart = function (el, seriesList, opts) {
    if (!el) return;
    const clean = (seriesList || []).filter((s) => s.data && s.data.length);
    if (!clean.length) return emptyMsg(el, opts && opts.empty);
    const labels = clean[0].data.map((d) => d.label);
    const W = 520, H = 190, padL = 44, padR = 12, padT = 12, padB = 34;
    const allVals = clean.flatMap((s) => s.data.map((d) => Number(d.value || 0)));
    const maxV = Math.max(1, ...allVals);
    const plotW = W - padL - padR, plotH = H - padT - padB;
    let svg = `<svg viewBox="0 0 ${W} ${H}" role="img">`;
    for (let i = 0; i <= 3; i++) {
      const y = padT + (plotH * i) / 3;
      const lbl = Math.round(maxV * (1 - i / 3));
      svg += `<line x1="${padL}" y1="${y}" x2="${W - padR}" y2="${y}" stroke="currentColor" stroke-opacity="0.1"/>`;
      svg += `<text x="${padL - 5}" y="${y + 4}" text-anchor="end" font-size="10" fill="#94a3b8">${lbl}</text>`;
    }
    clean.forEach((s, si) => {
      const c = s.color || PALETTE[si % PALETTE.length];
      const pts = s.data.map((d, i) => {
        const x = s.data.length === 1 ? padL + plotW / 2 : padL + (i / (s.data.length - 1)) * plotW;
        const y = padT + plotH - (Number(d.value || 0) / maxV) * plotH;
        return [x, y, d];
      });
      const poly = pts.map((p) => `${p[0].toFixed(1)},${p[1].toFixed(1)}`).join(" ");
      if (pts.length > 1) {
        svg += `<polyline fill="none" stroke="${c}" stroke-width="2.2" points="${poly}"/>`;
      }
      pts.forEach((p) => {
        svg += `<circle cx="${p[0].toFixed(1)}" cy="${p[1].toFixed(1)}" r="3" fill="${c}"><title>${RF.esc(s.name)} (${RF.esc(p[2].label)}): ${RF.esc(p[2].value)}</title></circle>`;
      });
    });
    const showEvery = Math.max(1, Math.ceil(labels.length / 6));
    labels.forEach((lbl, i) => {
      if (i % showEvery === 0 || i === labels.length - 1) {
        const x = labels.length === 1 ? padL + plotW / 2 : padL + (i / (labels.length - 1)) * plotW;
        svg += `<text x="${x.toFixed(1)}" y="${H - 10}" text-anchor="middle" font-size="9.5" fill="#94a3b8">${RF.esc(String(lbl).slice(0, 10))}</text>`;
      }
    });
    svg += "</svg>";
    const legend = clean.map((s, si) => `<span><i class="chart-swatch" style="background:${s.color || PALETTE[si % PALETTE.length]}"></i>${RF.esc(s.name)}</span>`).join("");
    el.innerHTML = svg + `<div class="chart-legend">${legend}</div>`;
  };

  RF.renderDonutChart = function (el, items, opts) {
    if (!el) return;
    const data = (items || []).filter((d) => Number(d.value) > 0);
    if (!data.length) return emptyMsg(el, opts && opts.empty);
    const total = data.reduce((a, b) => a + Number(b.value), 0);
    const R = 58, C = 2 * Math.PI * R;
    let offset = 0;
    let arcs = "";
    const fmt = (opts && opts.format) || ((v) => RF.fmtNum(v));
    data.forEach((d, i) => {
      const frac = Number(d.value) / total;
      const len = frac * C;
      const c = PALETTE[i % PALETTE.length];
      arcs += `<circle cx="80" cy="80" r="${R}" fill="none" stroke="${c}" stroke-width="20" stroke-dasharray="${len.toFixed(2)} ${(C - len).toFixed(2)}" stroke-dashoffset="${(-offset).toFixed(2)}" transform="rotate(-90 80 80)"><title>${RF.esc(d.label)}: ${RF.esc(fmt(d.value))}</title></circle>`;
      offset += len;
    });
    const legend = data.map((d, i) => `<span><i class="chart-swatch" style="background:${PALETTE[i % PALETTE.length]}"></i>${RF.esc(d.label)} (${RF.esc(fmt(d.value))})</span>`).join("");
    el.innerHTML = `
      <div class="flex flex-wrap" style="align-items:center;justify-content:center;gap:16px;">
        <svg viewBox="0 0 160 160" style="width:150px;height:150px;flex-shrink:0;" role="img">${arcs}
          <text x="80" y="84" text-anchor="middle" font-size="13" font-weight="700" fill="currentColor">${RF.esc(fmt(total))}</text>
        </svg>
        <div class="chart-legend" style="flex-direction:column;gap:5px;max-width:260px;">${legend}</div>
      </div>`;
  };
})(window.RF);
