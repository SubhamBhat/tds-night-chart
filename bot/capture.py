"""Open the chart page in headless Edge and dump everything an extractor could need.

Usage: python capture.py URL OUTDIR
Writes OUTDIR/page.html (rendered DOM), OUTDIR/raw.html (as served), OUTDIR/screenshot.png,
OUTDIR/probe.json (chart-library data, bound SVG data, page globals, tooltip texts).
"""
import json
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

PROBE = r"""
() => {
  const out = {libs: {}, svgData: [], globals: {}, text: document.body ? document.body.innerText : ''};
  const safe = (v, depth = 0) => {
    try {
      if (v == null || typeof v === 'number' || typeof v === 'string' || typeof v === 'boolean') return v;
      if (depth > 6) return '[deep]';
      if (Array.isArray(v)) return v.slice(0, 2000).map(x => safe(x, depth + 1));
      if (v instanceof Date) return v.toISOString();
      if (typeof v === 'object') {
        if (v instanceof Node || v === window) return '[node]';
        const o = {};
        for (const k of Object.keys(v).slice(0, 200)) { if (typeof v[k] !== 'function') o[k] = safe(v[k], depth + 1); }
        return o;
      }
    } catch (e) { return '[err]'; }
    return null;
  };
  try { if (window.Chart) { const inst = Object.values(window.Chart.instances || {});
    out.libs.chartjs = inst.map(c => ({type: c.config.type, labels: safe(c.data.labels), datasets: safe(c.data.datasets.map(d => ({label: d.label, data: d.data})))})); } } catch (e) {}
  try { out.libs.plotly = [...document.querySelectorAll('.js-plotly-plot')].map(g => safe(g.data)); } catch (e) {}
  try { if (window.echarts) out.libs.echarts = [...document.querySelectorAll('div')].map(d => window.echarts.getInstanceByDom(d)).filter(Boolean).map(i => safe(i.getOption())); } catch (e) {}
  try { if (window.Highcharts) out.libs.highcharts = window.Highcharts.charts.filter(Boolean).map(c => c.series.map(s => ({name: s.name, points: s.points.map(p => ({x: p.x, y: p.y, category: p.category, name: p.name, options: safe(p.options)}))}))); } catch (e) {}
  try { if (window.vegaEmbed || window.vega) out.libs.vega = 'present'; } catch (e) {}
  try { for (const el of document.querySelectorAll('*')) { if (el.__data__ !== undefined) out.svgData.push({tag: el.tagName, data: safe(el.__data__)}); if (out.svgData.length > 3000) break; } } catch (e) {}
  try { const f = document.createElement('iframe'); document.body.appendChild(f); const base = new Set(Object.getOwnPropertyNames(f.contentWindow)); f.remove();
    for (const k of Object.getOwnPropertyNames(window)) { if (base.has(k) || k.startsWith('webkit') || k === 'goatcounter') continue; const v = window[k]; if (typeof v === 'function' || v instanceof Node) continue; out.globals[k] = safe(v); } } catch (e) {}
  try { out.dataAttrs = [...document.querySelectorAll('*')].filter(e => [...e.attributes].some(a => a.name.startsWith('data-') || a.name === 'title' || a.name === 'aria-label')).slice(0, 3000)
    .map(e => ({tag: e.tagName, attrs: Object.fromEntries([...e.attributes].filter(a => a.name.startsWith('data-') || a.name === 'title' || a.name === 'aria-label').map(a => [a.name, a.value]))})); } catch (e) {}
  return out;
}
"""


def tooltip_sweep(page):
    """Hover over chart marks (SVG shapes, or a grid over canvases) and record any new visible text."""
    texts = []
    base = page.evaluate("() => document.body.innerText")
    seen = set()

    def grab():
        t = page.evaluate("() => document.body.innerText")
        extra = [line for line in t.splitlines() if line.strip() and line not in base]
        for line in extra:
            if line not in seen:
                seen.add(line)
                texts.append(line)

    marks = page.query_selector_all("svg rect, svg circle, svg path.point, svg .bar, svg [class*=bar], svg [class*=dot]")
    for m in marks[:600]:
        try:
            box = m.bounding_box()
            if not box or box["width"] * box["height"] < 2:
                continue
            page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
            page.wait_for_timeout(40)
            t = m.get_attribute("title") or ""
            if t:
                texts.append(t)
            grab()
        except Exception:
            pass
    for c in page.query_selector_all("canvas")[:3]:
        box = c.bounding_box()
        if not box:
            continue
        for fy in (0.2, 0.4, 0.6, 0.8, 0.95):
            for i in range(0, int(box["width"]), 3):
                page.mouse.move(box["x"] + i, box["y"] + box["height"] * fy)
                page.wait_for_timeout(15)
                grab()
    return texts


def capture(url, outdir):
    out = Path(outdir)
    out.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge" if sys.platform == "win32" else None, headless=True)
        page = browser.new_page(viewport={"width": 1600, "height": 1000})
        resp = page.goto(url, wait_until="networkidle", timeout=60000)
        (out / "raw.html").write_text(resp.text() if resp else "", encoding="utf-8")
        page.wait_for_timeout(2500)
        (out / "page.html").write_text(page.content(), encoding="utf-8")
        page.screenshot(path=str(out / "screenshot.png"), full_page=True)
        probe = page.evaluate(PROBE)
        try:
            probe["tooltips"] = tooltip_sweep(page)
        except Exception as e:
            probe["tooltips_error"] = str(e)
        (out / "probe.json").write_text(json.dumps(probe, indent=1, default=str), encoding="utf-8")
        browser.close()
    return probe


if __name__ == "__main__":
    capture(sys.argv[1], sys.argv[2])
    print("captured to", sys.argv[2])
