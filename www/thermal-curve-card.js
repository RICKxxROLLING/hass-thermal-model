/* thermal-curve-card — learned HVAC capacity vs outdoor temperature.
   Reads `params` from each zone's thermal_model "Model 1-hour error" sensor.
   Heat mode: heat pump curve (solid), heat pump + aux (dashed), and the net
   rate at a reference indoor temperature after envelope loss (dotted).
   Cool mode: cooling curve and net rate.
   Ghost trail: `param_history` snapshots (every 6 h; the first days replayed
   from recorder history) drawn as thin lines, fading with age, so you can see
   where each curve started and how it moved. `ghosts: false` turns it off.
   Pure SVG, no dependencies. */
(() => {
  const HP = [10, 25, 40, 55, 70];
  const COOL = [65, 75, 85, 95];
  // Blend a #rrggbb colour toward another: t = 0 keeps it, 1 gives the target.
  const mix = (hex, to, t) => {
    const a = hex.replace("#", ""), b = to.replace("#", "");
    if (a.length !== 6 || b.length !== 6) return hex;
    const ch = (s, i) => parseInt(s.slice(i, i + 2), 16);
    return "#" + [0, 2, 4].map((i) => Math.round(ch(a, i) + (ch(b, i) - ch(a, i)) * t).toString(16).padStart(2, "0")).join("");
  };
  const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));

  class ThermalCurveCard extends HTMLElement {
    setConfig(c) {
      if (!c.zones || !c.zones.length) throw new Error("zones required");
      this._c = { mode: "heat", indoor: c.mode === "cool" ? 74 : 68, height: 260, ghosts: true, ...c };
      this._sig = "";
    }
    getCardSize() { return 5; }
    getGridOptions() { return { columns: "full", rows: 6 }; }

    set hass(h) {
      const c = this._c;
      const ids = [...c.zones.map((z) => z.entity), c.outdoor].filter(Boolean);
      const sig = ids.map((i) => (h.states[i] ? h.states[i].last_updated + JSON.stringify(h.states[i].attributes.params || "") + ((h.states[i].attributes.param_history || []).length) : "")).join("|");
      if (sig === this._sig) return;
      this._sig = sig;
      this._render(h);
    }

    _series(p) {
      const c = this._c;
      const env = (t) => (p.envelope || 0) * (t - c.indoor) + (p.gain || 0);
      if (c.mode === "cool") {
        const xs = COOL;
        const gross = xs.map((t) => p[`cool_${t}`]);
        return [
          { xs, ys: gross, dash: "", label: "cooling" },
          { xs, ys: xs.map((t, i) => gross[i] + env(t)), dash: "2 4", label: `net at ${c.indoor}°` },
        ];
      }
      const xs = HP;
      const gross = xs.map((t) => p[`hp_${t}`]);
      return [
        { xs, ys: gross, dash: "", label: "heat pump" },
        { xs, ys: gross.map((v) => v + (p.aux || 0)), dash: "7 5", label: "+ aux" },
        { xs, ys: xs.map((t, i) => gross[i] + env(t)), dash: "2 4", label: `net at ${c.indoor}°` },
      ];
    }

    _render(h) {
      const c = this._c;
      const W = 640, H = c.height, L = 44, R = 12, T = 14, B = 34;
      const lines = [];
      const ghosts = [];
      let oldest = null;
      for (const z of c.zones) {
        const st0 = h.states[z.entity];
        const hist = (c.ghosts && st0 && st0.attributes.param_history) || [];
        const n = hist.length;
        hist.forEach((snap, i) => {
          const g = this._series(snap.p || {})[0];
          const age = n > 1 ? i / (n - 1) : 1;           // 0 oldest → 1 newest
          // Older = darker and more transparent, on a curve so the recent ones stand apart.
          ghosts.push({ ...g, color: mix(z.color, "#000000", 0.65 * (1 - age)),
                        op: 0.04 + 0.36 * Math.pow(age, 1.6), first: i === 0 });
          if (oldest === null || snap.t < oldest) oldest = snap.t;
        });
      }
      for (const z of c.zones) {
        const st = h.states[z.entity];
        const p = st && st.attributes.params;
        if (!p) continue;
        for (const s of this._series(p)) lines.push({ ...s, color: s.dash ? z.color : mix(z.color, "#ffffff", 0.25), zone: z.name });
      }
      const xs = c.mode === "cool" ? COOL : HP;
      const xMin = xs[0] - 3, xMax = xs[xs.length - 1] + 3;
      let ys = [...lines, ...ghosts].flatMap((l) => l.ys).filter((v) => Number.isFinite(v));
      if (!ys.length) ys = [0, 1];
      let yMin = Math.min(0, ...ys), yMax = Math.max(0, ...ys);
      const pad = (yMax - yMin) * 0.08 || 1;
      yMin -= pad; yMax += pad;
      const X = (v) => L + ((v - xMin) / (xMax - xMin)) * (W - L - R);
      const Y = (v) => T + ((yMax - v) / (yMax - yMin)) * (H - T - B);
      const step = (yMax - yMin) > 12 ? 4 : (yMax - yMin) > 6 ? 2 : 1;
      let grid = "";
      for (let v = Math.ceil(yMin / step) * step; v <= yMax; v += step) {
        grid += `<line x1="${L}" x2="${W - R}" y1="${Y(v)}" y2="${Y(v)}" class="g${v === 0 ? " z" : ""}"/>` +
          `<text x="${L - 6}" y="${Y(v) + 4}" class="t" text-anchor="end">${v}</text>`;
      }
      for (const v of xs) {
        grid += `<line x1="${X(v)}" x2="${X(v)}" y1="${T}" y2="${H - B}" class="g"/>` +
          `<text x="${X(v)}" y="${H - B + 16}" class="t" text-anchor="middle">${v}°</text>`;
      }
      const paths = lines.map((l) => {
        const pts = l.xs.map((x, i) => [x, l.ys[i]]).filter(([, y]) => Number.isFinite(y));
        const d = pts.map(([x, y], i) => `${i ? "L" : "M"}${X(x).toFixed(1)},${Y(y).toFixed(1)}`).join("");
        const dots = l.dash ? "" : pts.map(([x, y]) => `<circle cx="${X(x)}" cy="${Y(y)}" r="3.2" fill="${l.color}"/>`).join("");
        const glow = l.dash ? "" : `<path d="${d}" fill="none" stroke="${l.color}" stroke-width="8" opacity="0.18" stroke-linecap="round" stroke-linejoin="round"/>`;
        return `${glow}<path d="${d}" fill="none" stroke="${l.color}" stroke-width="${l.dash ? 2 : 3.2}" stroke-dasharray="${l.dash}" opacity="${l.dash ? 0.8 : 1}" stroke-linecap="round" stroke-linejoin="round"/>${dots}`;
      }).join("");
      const ghostSvg = ghosts.map((l) => {
        const pts = l.xs.map((x, i) => [x, l.ys[i]]).filter(([, y]) => Number.isFinite(y));
        const d = pts.map(([x, y], i) => `${i ? "L" : "M"}${X(x).toFixed(1)},${Y(y).toFixed(1)}`).join("");
        return `<path d="${d}" fill="none" stroke="${l.color}" stroke-width="${l.first ? 1.4 : 1.1}" stroke-dasharray="${l.first ? "1 3" : ""}" opacity="${l.op.toFixed(2)}"/>`;
      }).join("");
      let now = "";
      const o = c.outdoor && h.states[c.outdoor] ? parseFloat(h.states[c.outdoor].state) : NaN;
      if (Number.isFinite(o) && o >= xMin && o <= xMax) {
        now = `<line x1="${X(o)}" x2="${X(o)}" y1="${T}" y2="${H - B}" stroke="#E8934A" stroke-width="1.5" stroke-dasharray="4 4"/>` +
          `<text x="${X(o) + 4}" y="${T + 10}" class="t" fill="#E8934A">now ${o.toFixed(0)}°</text>`;
      }
      const since = oldest ? new Date(oldest * 1000).toLocaleDateString(undefined, { month: "short", day: "numeric" }) : null;
      const legend = (since ? `<span class="k"><svg width="26" height="8"><line x1="0" x2="26" y1="4" y2="4" stroke="currentColor" stroke-width="1.2" opacity="0.35"/></svg>faded = earlier, since ${esc(since)}</span>` : "") + c.zones.map((z) => `<span><i style="background:${z.color}"></i>${esc(z.name)}</span>`).join("") +
        this._series({}).map((s) => `<span class="k"><svg width="26" height="8"><line x1="0" x2="26" y1="4" y2="4" stroke="currentColor" stroke-width="2" stroke-dasharray="${s.dash}"/></svg>${esc(s.label)}</span>`).join("");
      this.innerHTML = `
        <ha-card header="${esc(c.title || "")}">
          <style>
            .w{padding:0 12px 12px}
            svg.c{width:100%;height:auto;display:block}
            .g{stroke:var(--divider-color,#40404040);stroke-width:1}
            .g.z{stroke:var(--secondary-text-color);stroke-width:1.2}
            .t{font-size:11px;fill:var(--secondary-text-color)}
            .lg{display:flex;flex-wrap:wrap;gap:12px;font-size:12px;color:var(--secondary-text-color);padding:4px 4px 0}
            .lg i{display:inline-block;width:10px;height:10px;border-radius:50%;margin-right:5px;vertical-align:-1px}
            .lg svg{vertical-align:middle;margin-right:4px}
          </style>
          <div class="w">
            <svg class="c" viewBox="0 0 ${W} ${H}">${grid}${ghostSvg}${now}${paths}
              <text x="${L}" y="${T - 3}" class="t">°F per hour</text>
              <text x="${W - R}" y="${H - 4}" class="t" text-anchor="end">outdoor temperature</text>
            </svg>
            <div class="lg">${legend}</div>
          </div>
        </ha-card>`;
    }
  }
  customElements.define("thermal-curve-card", ThermalCurveCard);
  window.customCards = window.customCards || [];
  window.customCards.push({ type: "thermal-curve-card", name: "Thermal curve card", description: "Learned heat pump / cooling capacity vs outdoor temperature" });
})();
