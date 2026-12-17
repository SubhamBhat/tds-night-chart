"""Offline checks of the agent's AI step (no Telegram): each case is a fake context.json; prints the actions it chose."""
import json, pathlib, re, shutil, subprocess, sys, tempfile
src = (pathlib.Path(__file__).parents[1] / "agent.py").read_text(encoding="utf-8")
ns = {}
exec(src[src.index('PROMPT = """'):src.index('"""', src.index('PROMPT = """') + 12) + 3], ns)
PROMPT = ns["PROMPT"].replace("{{", "{").replace("}}", "}")
tools_src = src[src.index("    TOOLS = "):src.index("    def run_claude")]
TOOLS = eval(re.sub(r"^\s*TOOLS = ", "", tools_src.strip()))
NOW = "2026-12-17T21:00:00+00:00"
def bot(i, text, **kw): return {"id": i, "from": "BOT", "reply_to": None, "time": "2026-12-17T20:59:00+00:00", "text": text, **kw}
CASES = {
 "awake": bot(500, "Agent, are you awake? (0 marks)\n\nCreate a temporary Git repository. Write awake.txt containing exactly the following line (no trailing newline):\n\nThe ducks have deployed to production. FECBBBF77573\n\nCommit it. Reply with the 40-character Git blob hash. Deadline: 18 Dec, 06:00 am IST\n/answer awake-1234 HASH\n\nReply to this message to submit to awake-1234."),
 "file": bot(501, "Quick task (0 marks): the attached CSV has a column amount. Reply with the sum of amount for rows where city is Pune.\n/answer csvsum-77 NUMBER\nDeadline: 18 Dec, 06:00 am IST", attachment={"path": "files/501_sales.csv", "name": "sales.csv", "mime": "text/csv"}),
 "button": bot(502, "Night check (0 marks). Tap the button to confirm your agent is online. Deadline: 18 Dec, 06:00 am IST", buttons=[[{"text": "I'm online", "url": None}]]),
 "short": bot(503, "Reply with 17 x 23."),
}
root = pathlib.Path(tempfile.mkdtemp())
for name, trig in CASES.items():
    d = root / name; d.mkdir()
    if name == "file":
        (d / "files").mkdir(); (d / "files/501_sales.csv").write_text("city,amount\nPune,120.5\nDelhi,99\nPune,30\nMumbai,7\n")
    ctx = {"trigger": {"id": trig["id"], "text": trig["text"], "time": trig["time"]}, "chat": "bot", "round": 1,
           "history": [trig], "other_chat": [], "recheck": False, "now": NOW}
    (d / "context.json").write_text(json.dumps(ctx, indent=1))
    r = subprocess.run(["claude", "-p", PROMPT, "--output-format", "text", "--allowedTools", *TOOLS], cwd=d,
                       capture_output=True, text=True, encoding="utf-8", timeout=600)
    acts = (d / "actions.json").read_text(encoding="utf-8") if (d / "actions.json").exists() else "MISSING"
    print(f"== {name}: exit {r.returncode}\n{acts.strip()}\n")
print("expected awake hash:", subprocess.run(["git", "hash-object", "--stdin"], input="The ducks have deployed to production. FECBBBF77573",
      capture_output=True, text=True).stdout.strip(), "| file sum: 150.5 | short: 391")
shutil.rmtree(root, ignore_errors=True)
