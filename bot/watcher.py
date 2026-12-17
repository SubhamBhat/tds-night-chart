"""GA6 "The chart without a CSV" night watcher.

Every 30 s: check /night-chart-status. When a chart opens:
  1. capture the chart page in headless Edge (capture.py)
  2. try a fast heuristic extraction; if it fails or scores < full, ask a headless Claude Code agent
  3. publish report.json + README.md + extract.txt to github.com/SubhamBhat/tds-night-chart (one commit)
  4. submit the commit permalink and log the grade; retry until full marks or the deadline.
Run:  python watcher.py          (Ctrl+C to stop)    Test once: python watcher.py --once
"""
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import time
import traceback
from pathlib import Path

import requests

HERE = Path(__file__).resolve().parent
REPO = Path(os.environ.get("REPO_DIR") or HERE.parent / "night-chart-repo").resolve()
RUNS = Path(os.environ.get("RUNS_DIR") or HERE / "runs")
BASE = "https://exam.sanand.workers.dev"
QID = "q-night-chart-server"
AUTH = ({"email": os.environ["QUIZ_EMAIL"], "quizSign": os.environ["QUIZ_SIGN"]} if os.environ.get("QUIZ_SIGN")
        else json.loads((HERE / ".auth.json").read_text()))
MAX_SECONDS = int(os.environ.get("MAX_SECONDS") or 10**9)  # cloud runs stop before GitHub's 6 h job limit
UA = {"User-Agent": "Mozilla/5.0 (TDS night-chart watcher)"}
CODE = re.compile(r"^D\d{1,3}$")


def log(*a):
    line = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S ") + " ".join(str(x) for x in a)
    print(line, flush=True)
    with open(RUNS / "watch.log", "a", encoding="utf-8") as f:
        f.write(line + "\n")


def scrub(text):
    return text.replace(AUTH["quizSign"], "<SIGN>").replace(AUTH["email"], "<EMAIL>").replace(AUTH["email"].split("@")[0], "<ID>")


def status():
    r = requests.get(f"{BASE}/night-chart-status", params={**AUTH, "questionId": QID}, headers=UA, timeout=30)
    r.raise_for_status()
    return r.json()


def chart_url():
    return f"{BASE}/questionData?" + requests.compat.urlencode({**AUTH, "questionId": QID})


# ------------------------------------------------------------------ heuristic extraction
def to_int(v):
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return int(float(v) + 0.5) if v >= 0 else -int(-float(v) + 0.5)
    if isinstance(v, str):
        s = v.replace(",", "").replace("$", "").strip()
        if re.fullmatch(r"-?\d+(\.\d+)?", s):
            return to_int(float(s))
    return None


def walk(node, found):
    """Collect {code: value} candidate maps from any nested structure."""
    if isinstance(node, dict):
        codes = [k for k, v in node.items() if isinstance(v, str) and CODE.match(v.strip())]
        nums = [k for k, v in node.items() if to_int(v) is not None and not (isinstance(v, str) and CODE.match(v))]
        if codes and nums:
            pref = [k for k in nums if re.search(r"rev|value|y$|amount|sales|total", k, re.I)] or nums
            found.setdefault("objects:" + codes[0] + ">" + pref[0], {})[node[codes[0]].strip()] = to_int(node[pref[0]])
        if all(isinstance(k, str) and CODE.match(k) for k in node) and node and all(to_int(v) is not None for v in node.values()):
            found["mapping:" + str(len(found))] = {k: to_int(v) for k, v in node.items()}
        for v in node.values():
            walk(v, found)
    elif isinstance(node, list):
        for v in node:
            walk(v, found)


def pairs_from_arrays(probe, found):
    for c in (probe.get("libs") or {}).get("chartjs") or []:
        labels = c.get("labels") or []
        for d in c.get("datasets") or []:
            data = d.get("data") or []
            m = {str(l).strip(): to_int(v if not isinstance(v, dict) else v.get("y")) for l, v in zip(labels, data) if CODE.match(str(l).strip())}
            if m:
                found["chartjs:" + str(d.get("label"))] = m
    for traces in (probe.get("libs") or {}).get("plotly") or []:
        for t in traces or []:
            xs, ys = t.get("x") or [], t.get("y") or []
            m = {str(x).strip(): to_int(y) for x, y in zip(xs, ys) if CODE.match(str(x).strip())}
            if m:
                found["plotly:" + str(t.get("name"))] = m


def from_tooltips(probe, found):
    m = {}
    for line in probe.get("tooltips") or []:
        hit = re.search(r"\b(D\d{1,3})\b.*?\$?\s?(-?[\d,]+(?:\.\d+)?)", line)
        if hit:
            m[hit[1]] = to_int(hit[2])
    if m:
        found["tooltips"] = m


def code_labels(probe, html):
    """Map date codes to the labels the chart uses (e.g. D01 -> 2026-03-01) from tables or 'D01 = ...' text."""
    m = {}
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", html, re.S | re.I):
        cells = [re.sub(r"<[^>]+>", "", c).strip() for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", row, re.S | re.I)]
        codes = [c for c in cells if CODE.match(c)]
        others = [c for c in cells if c and not CODE.match(c)]
        if len(codes) == 1 and others:
            m[codes[0]] = others
    for code, label in re.findall(r"\b(D\d{1,3})\s*(?:[:=→]|->)\s*([^\n,;|]+)", probe.get("text") or ""):
        m.setdefault(code, []).append(label.strip())
    return m


def label_values(probe):
    """label -> value candidates from objects with one string and one number field, chart arrays and 'label: $n' texts."""
    lv = {}

    def rec(node):
        if isinstance(node, dict):
            strs = {k: v for k, v in node.items() if isinstance(v, str) and to_int(v) is None}
            nums = {k: to_int(v) for k, v in node.items() if to_int(v) is not None}
            if strs and nums:
                nk = next((k for k in nums if re.search(r"rev|value|amount|sales|total|^y$", k, re.I)), next(iter(nums)))
                for s in strs.values():
                    lv.setdefault(s.strip(), nums[nk])
            for v in node.values():
                rec(v)
        elif isinstance(node, list):
            for v in node:
                rec(v)

    for part in ("globals", "svgData", "libs"):
        rec(probe.get(part))
    for c in (probe.get("libs") or {}).get("chartjs") or []:
        for d in c.get("datasets") or []:
            for l, v in zip(c.get("labels") or [], d.get("data") or []):
                lv.setdefault(str(l).strip(), to_int(v if not isinstance(v, dict) else v.get("y")))
    texts = list(probe.get("tooltips") or []) + [a.get("attrs", {}).get("title", "") for a in probe.get("dataAttrs") or []]
    for t in texts:
        hit = re.match(r"\s*(.+?)\s*[:=]\s*\$?\s?(-?[\d,]+(?:\.\d+)?)\s*$", t or "")
        if hit:
            lv.setdefault(hit[1], to_int(hit[2]))
    return lv


def assignment_id(probe, html):
    text = (probe.get("text") or "") + "\n" + re.sub(r"<[^>]+>", " ", html)
    for pat in (r"assignment(?:\s*id)?\s*[:#=]\s*([A-Za-z0-9][A-Za-z0-9_-]{3,})", r"\bID\s*[:#]\s*([A-Za-z0-9][A-Za-z0-9_-]{3,})",
                r'"assignment"\s*:\s*"([^"]+)"'):
        hit = re.search(pat, text, re.I)
        if hit:
            return hit[1]
    return None


def heuristic(run):
    probe = json.loads((run / "probe.json").read_text(encoding="utf-8"))
    html = (run / "page.html").read_text(encoding="utf-8")
    found = {}
    pairs_from_arrays(probe, found)
    walk(probe.get("globals"), found)
    walk(probe.get("svgData"), found)
    walk(probe.get("libs"), found)
    from_tooltips(probe, found)
    cl, lv = code_labels(probe, html), label_values(probe)
    joined = {code: next((lv[l] for l in labels if lv.get(l) is not None), None) for code, labels in cl.items()}
    if any(v is not None for v in joined.values()):
        found["joined:code->label->value"] = joined
    found = {k: {c: v for c, v in m.items() if v is not None} for k, m in found.items()}
    aid = assignment_id(probe, html)
    if not found or not aid:
        log("heuristic: no result", "(assignment id missing)" if not aid else "(no D-code values found)")
        return None
    best = max(found.items(), key=lambda kv: len(kv[1]))
    log(f"heuristic: {len(best[1])} values from {best[0]}, assignment {aid}")
    return {"assignment": aid, "values": dict(sorted(best[1].items(), key=lambda kv: int(kv[0][1:])))}


# ------------------------------------------------------------------ agent extraction
AGENT_PROMPT = """You are extracting exact data from an interactive chart for a timed task. Work fast (deadline: {deadline}).
Files here: page.html (rendered DOM), raw.html (as served), screenshot.png, probe.json (chart-library data, SVG-bound data,
page globals, hover-tooltip texts). The live page can be re-captured with:  python "{capture}" "$CHART_URL" recap
(never print or save $CHART_URL anywhere: it contains a private token).

Task: the chart shows daily revenue. Find the assignment ID shown on the chart and the exact revenue for every date code
(D01, D02, ...). Values must be exact whole-dollar integers: prefer the numbers in the page's data/scripts over reading pixels.
If dates are shown as real dates, map them to their codes using whatever legend/table the page gives.
If the values are not in the page data (e.g. a canvas or line chart), write a Playwright script that opens the page
(file page.html, or re-capture) and hovers across every point/date to read the exact tooltip values; zoom/inspect as needed.
Never give up and never finish without writing report.json: if some values stay uncertain, write your best reading for them.
{feedback}
Write report.json here as {{"assignment": "ID", "values": {{"D01": 12345, ...}}}} covering every date code, and write extract.txt
with the exact Python script (or step-by-step instructions) you used, reproducible from page.html. Do not put any email address,
token or URL with query parameters in either file. Finish by printing DONE."""


def agent(run, deadline, feedback=""):
    env = {**os.environ, "CHART_URL": chart_url()}
    prompt = AGENT_PROMPT.format(deadline=deadline, feedback=feedback, capture=(HERE / "capture.py").as_posix())
    cmd = ["claude", "-p", prompt, "--output-format", "text",
           "--allowedTools", "Read", "Write", "Edit", "Glob", "Grep", "Bash(python:*)", "Bash(python3:*)", "Bash(node:*)",
           "Bash(ls:*)", "Bash(cat:*)", "Bash(head:*)", "Bash(tail:*)", "Bash(grep:*)", "Bash(sed:*)", "Bash(jq:*)", "Bash(wc:*)"]
    log("agent: starting Claude Code")
    try:
        r = subprocess.run(cmd, cwd=run, env=env, capture_output=True, text=True, encoding="utf-8", timeout=900, shell=False)
        out = scrub((r.stdout or "") + "\n--- stderr ---\n" + (r.stderr or ""))
        (run / "agent.log").write_text(out, encoding="utf-8")
        log(f"agent: exit {r.returncode}; output tail:", " | ".join(out.strip().splitlines())[-700:])
    except Exception as e:
        log("agent: failed", e)
        return None
    try:
        rep = json.loads((run / "report.json").read_text(encoding="utf-8"))
        rep = {"assignment": str(rep["assignment"]), "values": {k: to_int(v) for k, v in rep["values"].items()}}
        log(f"agent: {len(rep['values'])} values, assignment {rep['assignment']}")
        return rep
    except Exception as e:
        log("agent: no usable report.json", e)
        return None


# ------------------------------------------------------------------ publish + submit
def git(*args):
    return subprocess.run(["git", *args], cwd=REPO, capture_output=True, text=True, check=True).stdout.strip()


def publish(report, extract_text, note):
    for attempt in range(3):
        try:
            return _publish(report, extract_text, note)
        except subprocess.CalledProcessError as e:
            log("publish retry:", scrub((e.stderr or "")[:300]))
            time.sleep(5)
    raise RuntimeError("publish failed")


def _publish(report, extract_text, note):
    git("fetch", "-q", "origin", "main")
    git("reset", "-q", "--hard", "origin/main")  # the local and cloud watchers both push here
    body = json.dumps(report, indent=2)
    extract_text = scrub(extract_text)
    for t in (body, extract_text):
        assert AUTH["quizSign"] not in t and AUTH["email"] not in t
    (REPO / "report.json").write_text(body + "\n", encoding="utf-8")
    (REPO / "extract.txt").write_text(extract_text, encoding="utf-8")
    (REPO / "README.md").write_text(
        "# TDS night chart report\n\nRevenue values extracted from the TDS GA6 interactive chart "
        f"(assignment `{report['assignment']}`).\n\n- `report.json`: date code -> whole-dollar revenue\n"
        f"- `extract.txt`: the extraction script / agent instructions\n\nMethod: {note}\n", encoding="utf-8")
    git("add", "report.json", "extract.txt", "README.md")
    git("commit", "-q", "--allow-empty", "-m", f"Chart report {report['assignment']} ({note})\n\nCo-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>")
    git("push", "-q", "origin", "main")
    sha = git("rev-parse", "HEAD")
    url = f"https://github.com/SubhamBhat/tds-night-chart/blob/{sha}/report.json"
    log("published", url)
    return url


def submit(url):
    for attempt in range(3):
        r = requests.post(f"{BASE}/night-chart-submit", json={**AUTH, "url": url}, headers=UA, timeout=60)
        try:
            j = r.json()
        except Exception:
            j = {"error": r.text[:200]}
        log("submit:", r.status_code, scrub(json.dumps(j)))
        if r.ok or "not found" not in json.dumps(j).lower():
            return j
        time.sleep(10)  # GitHub may need a moment
    return j


def extract_script_text():
    return ("# Extraction pipeline (Python, Playwright + headless Edge)\n# 1. capture.py renders the chart page and dumps chart-library data, SVG-bound data and tooltips\n"
            "# 2. watcher.py `heuristic()` maps date codes (D01..) to whole-dollar values from that dump\n\n"
            "########## capture.py ##########\n" + (HERE / "capture.py").read_text(encoding="utf-8") +
            "\n\n########## watcher.py ##########\n" + (HERE / "watcher.py").read_text(encoding="utf-8"))


def handle_window(st):
    deadline = st.get("deadline")
    run = RUNS / dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    run.mkdir(parents=True)
    log("CHART OPEN, deadline", deadline, "->", run.name)
    from capture import capture
    capture(chart_url(), run)
    best, feedback = 0, ""
    rep = heuristic(run)
    if rep:
        res = submit(publish(rep, extract_script_text(), "heuristic extraction from captured chart data"))
        if res.get("total") and res.get("correct") == res.get("total"):
            log("FULL MARKS", res)
            return
        feedback = f"A first attempt got {res.get('correct')}/{res.get('total')} exact values: re-check every value and the assignment ID."
    end = (deadline / 1000 if isinstance(deadline, (int, float)) and deadline > 1e11 else time.time() + 3600) - 90
    attempt = 0
    while time.time() < end and attempt < 12:
        attempt += 1
        if attempt in (4, 8):  # fresh capture in case the first one was incomplete
            run = RUNS / dt.datetime.now().strftime("%Y%m%d-%H%M%S")
            run.mkdir(parents=True)
            capture(chart_url(), run)
        t_start = time.time()
        rep = agent(run, deadline, feedback)
        if not rep:
            if time.time() - t_start < 90:
                time.sleep(60)  # the agent bailed out fast (rate limit or error): wait, then retry
            continue
        extract = (run / "extract.txt").read_text(encoding="utf-8") if (run / "extract.txt").exists() else extract_script_text()
        res = submit(publish(rep, extract, "Claude Code agent extraction"))
        if res.get("total") and res.get("correct") == res.get("total"):
            log("FULL MARKS", res)
            return
        feedback = f"Your previous report got {res.get('correct')}/{res.get('total')} exact values ({res.get('error', '')}). Find and fix the wrong ones."
    log("window handled; best effort submitted")


def selftest(html_file):
    from capture import capture
    run = RUNS / ("selftest-" + dt.datetime.now().strftime("%H%M%S"))
    run.mkdir(parents=True)
    url = Path(html_file).resolve().as_uri()
    log("SELFTEST capture", url)
    capture(url, run)
    log("SELFTEST heuristic ->", heuristic(run))
    global chart_url
    chart_url = lambda: url
    log("SELFTEST agent ->", agent(run, "selftest"))


def main():
    RUNS.mkdir(exist_ok=True)
    if "--selftest" in sys.argv:
        return selftest(sys.argv[sys.argv.index("--selftest") + 1])
    once = "--once" in sys.argv
    if os.name == "nt" and not once:  # stop Windows idle-sleep while the watcher runs (released when it exits)
        import ctypes
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | 0x00000001)
    log("watcher started", "(cloud)" if os.environ.get("QUIZ_SIGN") else "(local)")
    handled, t0, beat = None, time.time(), 0
    while time.time() - t0 < MAX_SECONDS:
        if time.time() - beat > 1800:
            beat = time.time()
            log("alive")
        try:
            st = status()
            if st.get("active") and st.get("deadline") != handled:
                handled = st.get("deadline")
                try:
                    handle_window(st)
                except Exception:
                    log("ERROR in window:", scrub(traceback.format_exc()))
                    handled = None  # let the next poll retry while the window is open
            elif once:
                log("status:", json.dumps({k: st.get(k) for k in ("active", "score", "deadline")}))
        except Exception as e:
            log("status error:", scrub(str(e)))
        if once:
            return
        time.sleep(30)


if __name__ == "__main__":
    main()
