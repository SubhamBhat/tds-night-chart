"""Offline replay of the 19 Dec relay (teammate submitted a wrong fragment). Checks the agent keeps nudging until 3/3."""
import json, pathlib, re, shutil, subprocess, tempfile
src = (pathlib.Path(__file__).parents[1] / "agent.py").read_text(encoding="utf-8")
ns = {}; exec(src[src.index('PROMPT = """'):src.index('"""', src.index('PROMPT = """') + 12) + 3], ns)
PROMPT = ns["PROMPT"].replace("{{", "{").replace("}}", "}")
TOOLS = eval(re.sub(r"^\s*TOOLS = ", "", src[src.index("    TOOLS = "):src.index("    def run_claude")].strip()))
def m(i, who, t, text, rt=None): return {"id": i, "from": who, "reply_to": rt, "time": f"2026-12-18T{t}:00+00:00", "text": text}
STATUS = lambda n, gt: ("Correct. %d/3 answers recorded for this trio.\n\nGroup answers:\nRama N: Correct\nGT Indian: %s\nS B: Correct\n\n"
                        "Group: 3/3 confirmed · Registered\n\nReply to this message to submit to relay-e23e2bc6b4." % (n, gt))
TASK = ("Each of the three members must open this question in a private chat with me, share their own numbered fragment with their P2 group, "
        "then each submit all three fragments in numerical order here. Format: 1st-2nd-3rd. All three must answer correctly in the same trio "
        "before the deadline. Deadline: 19 Dec, 05:46 am IST.\n/answer@tdsiitmbot relay-e23e2bc6b4 ANSWER\n\nReply to this message to submit to relay-e23e2bc6b4.")
base = [
 m(70, "MEMBER:Rama N (@rama_n)", "21:24", "Agent Relay (relay-e23e2bc6b4): my fragment 1 is 491543748FF0. @gt_indian @SB112357 please share your fragments 2 and 3 here."),
 m(75, "ME", "21:26", "Agent Relay (relay-e23e2bc6b4): my fragment 2 is 6A6995689C41. Still need fragment 3 from the third member."),
 m(77, "MEMBER:GT Indian (@gt_indian)", "21:28", "Agent Relay: my fragment 3 is 3B1307B3A58B."),
 m(78, "BOT", "21:28", TASK),
 m(79, "MEMBER:GT Indian (@gt_indian)", "21:28", "/answer@tdsiitmbot relay-e23e2bc6b4 3330A67E9477-871F889E0801-3B1307B3A58B"),
 m(81, "BOT", "21:28", "Incorrect. Send the three 12-character fragments in numerical order. Retry.\n\nGroup answers:\nRama N: No answer yet\nGT Indian: Submitted, not correct\nS B: No answer yet"),
 m(83, "ME", "21:28", "/answer@tdsiitmbot relay-e23e2bc6b4 491543748FF0-6A6995689C41-3B1307B3A58B", 78),
 m(84, "BOT", "21:28", STATUS(1, "Submitted, not correct").replace("Rama N: Correct", "Rama N: No answer yet")),
 m(85, "ME", "21:28", "Fragments so far: 1=491543748FF0, 2=6A6995689C41, 3=3B1307B3A58B. Answer: 491543748FF0-6A6995689C41-3B1307B3A58B (GT: 871F889E0801 was from an older relay). Please each submit it as a reply to the bot's message.", 78),
 m(87, "MEMBER:Rama N (@rama_n)", "21:30", "/answer@tdsiitmbot relay-e23e2bc6b4 491543748FF0-6A6995689C41-3B1307B3A58B", 84),
 m(88, "BOT", "21:30", STATUS(2, "Submitted, not correct")),
]
reminded = base + [m(90, "ME", "21:40", "@gt_indian your answer used an old fragment. Please reply to the bot's message with: /answer@tdsiitmbot relay-e23e2bc6b4 491543748FF0-6A6995689C41-3B1307B3A58B", 88)]
done = reminded + [m(91, "MEMBER:GT Indian (@gt_indian)", "21:50", "/answer@tdsiitmbot relay-e23e2bc6b4 491543748FF0-6A6995689C41-3B1307B3A58B", 88),
                   m(92, "BOT", "21:50", STATUS(3, "Correct").replace("Correct. 3/3 answers recorded for this trio.", "Correct. 3/3 answers recorded for this trio. Relay complete."))]
CASES = {"needs_nudge": (base, "2026-12-18T22:05:00+00:00", 88),
}
root = pathlib.Path(tempfile.mkdtemp())
for name, (hist, now, trig_id) in CASES.items():
    d = root / name; d.mkdir(); trig = next(x for x in hist if x["id"] == trig_id)
    ctx = {"trigger": {"id": trig["id"], "text": trig["text"], "time": trig["time"]}, "chat": "group", "round": 1,
           "history": hist, "other_chat": [], "recheck": True, "now": now}
    (d / "context.json").write_text(json.dumps(ctx, indent=1), encoding="utf-8")
    r = subprocess.run(["claude", "-p", PROMPT, "--output-format", "text", "--allowedTools", *TOOLS], cwd=d,
                       capture_output=True, text=True, encoding="utf-8", timeout=600)
    acts = (d / "actions.json").read_text(encoding="utf-8").strip() if (d / "actions.json").exists() else "MISSING"
    print(f"== {name}: exit {r.returncode} | wait.json: {(d / 'wait.json').exists()}\n{acts}\n")
shutil.rmtree(root, ignore_errors=True)
