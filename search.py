"""Search the Claude Code transcripts of every live herdr agent for a string.

Usage: python search.py <query> [hc path]
Prints JSON: {"results": [{"address", "count", "snippets": [{"role", "text", "ts"}]}],
              "skipped": [...], "unreachable": [...]}

Terminal -> transcript: `hc get <t> --json` gives the foreground claude pid,
~/.claude/sessions/<pid>.json (on the machine the agent runs on) gives its
sessionId, and the transcript is ~/.claude/projects/*/<sessionId>.jsonl.

Agents on other machines (addresses like `macbook/t6`) are searched there:
this script pipes itself to `hc exec --on <machine> -i python3 - --pids ...`,
which needs python3 on that machine (rg is used when present).
"""
import glob
import json
import os
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

HOME = os.path.expanduser("~")
SESSIONS = os.path.join(HOME, ".claude", "sessions")
PROJECTS = os.path.join(HOME, ".claude", "projects")
MAX_SNIPPETS = 3
DEFAULT_HC = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "herdr-core", "hc.exe")
NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def run(args, stdin=None):
    return subprocess.run(args, input=stdin, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", creationflags=NOWIN)


def claude_pid(hc, address):
    """The pid of the Claude Code process in front of this terminal, on its own machine."""
    r = run([hc, "get", address, "--json"])
    if r.returncode != 0:
        return None
    fg = (json.loads(r.stdout).get("foreground") or {})
    pid = fg.get("pid")
    if not pid or "claude" not in (fg.get("name") or "").lower():
        return None
    return pid


def transcript_for(pid):
    try:
        with open(os.path.join(SESSIONS, f"{pid}.json"), encoding="utf-8") as f:
            sid = json.load(f).get("sessionId")
    except (OSError, ValueError):
        return None
    if not sid:
        return None
    hits = glob.glob(os.path.join(PROJECTS, "*", f"{sid}.jsonl"))
    return max(hits, key=os.path.getmtime) if hits else None


def pieces(rec):
    """(role, text) pairs of what a person would read in this record."""
    t = rec.get("type")
    if t not in ("user", "assistant"):
        return
    content = (rec.get("message") or {}).get("content")
    if isinstance(content, str):
        yield ("you" if t == "user" else "claude"), content
        return
    for b in content or []:
        if not isinstance(b, dict):
            continue
        k = b.get("type")
        if k == "text":
            yield ("you" if t == "user" else "claude"), b.get("text") or ""
        elif k == "tool_use":
            yield "tool", f"{b.get('name')}: " + " ".join(strings(b.get("input")))
        elif k == "tool_result":
            c = b.get("content")
            if isinstance(c, list):
                c = "\n".join(x.get("text", "") for x in c if isinstance(x, dict))
            yield "result", c or ""


def strings(v):
    if isinstance(v, str):
        yield v
    elif isinstance(v, dict):
        for x in v.values():
            yield from strings(x)
    elif isinstance(v, list):
        for x in v:
            yield from strings(x)


def snippet(text, at, n):
    a, b = max(0, at - 70), min(len(text), at + n + 110)
    s = " ".join(text[a:b].split())
    return ("…" if a else "") + s + ("…" if b < len(text) else "")


def candidate_lines(path, q):
    """Lines that may hold q. rg prefilters the raw JSON when q survives JSON escaping."""
    plain = q.isascii() and not any(c in q for c in '"\\') and all(c >= " " for c in q)
    rg = shutil.which("rg") or next((p for p in ("/opt/homebrew/bin/rg", "/usr/local/bin/rg") if os.path.exists(p)), None)
    if plain and rg:
        r = run([rg, "-i", "-F", "--no-filename", "--no-line-number", "--", q, path])
        if r.returncode in (0, 1):
            return r.stdout.splitlines()
    with open(path, encoding="utf-8", errors="replace") as f:
        return list(f)


def search(path, q):
    ql = q.lower()
    count, snips = 0, []
    for line in candidate_lines(path, q):
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        for role, text in pieces(rec):
            at = text.lower().find(ql)
            if at < 0:
                continue
            count += text.lower().count(ql)
            snips.append({"role": role, "text": snippet(text, at, len(q)), "ts": rec.get("timestamp")})
    return count, snips[-MAX_SNIPPETS:][::-1]


def search_pids(q, pids):
    """{address: pid} -> (results, skipped), reading transcripts on this machine."""
    def one(item):
        address, pid = item
        path = transcript_for(pid)
        if not path:
            return {"address": address, "skipped": True}
        count, snips = search(path, q)
        return {"address": address, "count": count, "snippets": snips}

    with ThreadPoolExecutor(max_workers=8) as pool:
        out = list(pool.map(one, pids.items()))
    return ([o for o in out if not o.get("skipped") and o["count"]],
            [o["address"] for o in out if o.get("skipped")])


def search_remote(hc, machine, q, pids):
    """Run this script on another machine through herdr-core."""
    with open(os.path.abspath(__file__), encoding="utf-8") as f:
        src = f.read()
    for py in ("python3", "python"):
        r = run([hc, "exec", "--on", machine, "-i", py, "-", "--pids", q, json.dumps(pids)], stdin=src)
        if r.returncode == 0:
            d = json.loads(r.stdout)
            return d["results"], d["skipped"], []
    return [], [], list(pids)


def main():
    if sys.argv[1] == "--pids":
        results, skipped = search_pids(sys.argv[2], json.loads(sys.argv[3]))
        json.dump({"results": results, "skipped": skipped}, sys.stdout, ensure_ascii=False)
        return

    q = sys.argv[1]
    hc = sys.argv[2] if len(sys.argv) > 2 else (shutil.which("hc") or DEFAULT_HC)
    ls = json.loads(run([hc, "ls", "--json"]).stdout)
    live = [t["address"] for t in ls.get("terminals", []) if t.get("state") == "live"]

    with ThreadPoolExecutor(max_workers=8) as pool:
        pids = dict(zip(live, pool.map(lambda a: claude_pid(hc, a), live)))
    skipped = [a for a, p in pids.items() if not p]
    groups = {}
    for a, p in pids.items():
        if p:
            machine, _, local = a.rpartition("/")
            groups.setdefault(machine, {})[local if machine else a] = p

    def run_group(machine):
        if not machine:
            return (*search_pids(q, groups[machine]), [])
        res, skip, down = search_remote(hc, machine, q, groups[machine])
        fix = lambda a: f"{machine}/{a}"
        for r in res:
            r["address"] = fix(r["address"])
        return res, [fix(a) for a in skip], [fix(a) for a in down]

    results, unreachable = [], []
    with ThreadPoolExecutor(max_workers=4) as pool:
        for res, skip, down in pool.map(run_group, list(groups)):
            results += res
            skipped += skip
            unreachable += down
    results.sort(key=lambda o: max((s["ts"] or "") for s in o["snippets"]), reverse=True)
    json.dump({"results": results, "skipped": skipped, "unreachable": unreachable},
              sys.stdout, ensure_ascii=False)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
