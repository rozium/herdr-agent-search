"""Search the transcripts of every live herdr agent for a string.

Usage: python search.py <query> [hc path]
Prints JSON: {"results": [{"address", "count", "snippets": [{"role", "text", "ts"}]}],
              "skipped": [...], "unreachable": [...]}

Supported agents, and how a terminal is matched to its conversation:

  Claude Code  exact: the foreground claude pid -> ~/.claude/sessions/<pid>.json
               -> sessionId -> ~/.claude/projects/*/<sessionId>.jsonl
  Codex        best match: the newest thread in ~/.codex/state_5.sqlite with the
               terminal's folder, updated since the terminal started -> its rollout .jsonl
  OpenCode     best match: the newest session in opencode.db with the terminal's
               folder, updated since the terminal started

Agents on other machines (addresses like `remote/t6`) are searched there: this
script pipes itself to `hc exec --on <machine> -i python3 - --agents ...`, which
needs python3 on that machine (rg is used when present).
"""
import datetime
import glob
import json
import os
import shutil
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

HOME = os.path.expanduser("~")
MAX_SNIPPETS = 3
DEFAULT_HC = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "herdr-core", "hc.exe")
NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def run(args, stdin=None):
    return subprocess.run(args, input=stdin, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", creationflags=NOWIN)


# ---------------------------------------------------------------- shared helpers

def strings(v):
    """Every string inside a JSON value."""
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


def plain(q):
    """True when q is written the same way inside JSON, so raw text can be prefiltered."""
    return q.isascii() and not any(c in q for c in '"\\') and all(c >= " " for c in q)


def candidate_lines(path, q):
    """Lines of a .jsonl file that may hold q (ripgrep prefilter when it can)."""
    rg = shutil.which("rg") or next((p for p in ("/opt/homebrew/bin/rg", "/usr/local/bin/rg") if os.path.exists(p)), None)
    if plain(q) and rg:
        r = run([rg, "-i", "-F", "--no-filename", "--no-line-number", "--", q, path])
        if r.returncode in (0, 1):
            return r.stdout.splitlines()
    with open(path, encoding="utf-8", errors="replace") as f:
        return list(f)


def collect(q, items):
    """items: (role, text, ts) in conversation order -> (count, newest snippets first)."""
    ql = q.lower()
    count, snips = 0, []
    for role, text, ts in items:
        low = (text or "").lower()
        at = low.find(ql)
        if at < 0:
            continue
        count += low.count(ql)
        snips.append({"role": role, "text": snippet(text, at, len(q)), "ts": ts})
    return count, snips[-MAX_SNIPPETS:][::-1]


def jsonl_items(path, q, pieces):
    for line in candidate_lines(path, q):
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        for role, text in pieces(rec):
            yield role, text, rec.get("timestamp")


def same_dir(a, b):
    norm = lambda p: (p or "").replace("\\\\?\\", "").replace("\\", "/").rstrip("/").lower()
    return norm(a) == norm(b)


def iso(ms):
    return datetime.datetime.fromtimestamp(ms / 1000, datetime.timezone.utc).isoformat().replace("+00:00", "Z")


def readonly(path):
    return sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=2)


# ---------------------------------------------------------------- Claude Code

def claude_pieces(rec):
    t = rec.get("type")
    if t not in ("user", "assistant"):
        return
    who = "you" if t == "user" else "claude"
    content = (rec.get("message") or {}).get("content")
    if isinstance(content, str):
        yield who, content
        return
    for b in content or []:
        if not isinstance(b, dict):
            continue
        k = b.get("type")
        if k == "text":
            yield who, b.get("text") or ""
        elif k == "tool_use":
            yield "tool", f"{b.get('name')}: " + " ".join(strings(b.get("input")))
        elif k == "tool_result":
            yield "result", "\n".join(strings(b.get("content")))


def claude_search(agent, q):
    try:
        with open(os.path.join(HOME, ".claude", "sessions", f"{agent['pid']}.json"), encoding="utf-8") as f:
            sid = json.load(f).get("sessionId")
    except (OSError, ValueError):
        return None
    hits = glob.glob(os.path.join(HOME, ".claude", "projects", "*", f"{sid}.jsonl")) if sid else []
    if not hits:
        return None
    return collect(q, jsonl_items(max(hits, key=os.path.getmtime), q, claude_pieces))


# ---------------------------------------------------------------- Codex

def codex_pieces(rec):
    if rec.get("type") != "response_item":
        return
    p = rec.get("payload") or {}
    k = p.get("type")
    if k == "message" and p.get("role") in ("user", "assistant"):
        who = "you" if p["role"] == "user" else "codex"
        for c in p.get("content") or []:
            text = c.get("text") if isinstance(c, dict) else None
            if text and not text.startswith("<environment_context>"):
                yield who, text
    elif k in ("function_call", "custom_tool_call"):
        yield "tool", f"{p.get('name')}: {p.get('arguments') or p.get('input') or ''}"
    elif k in ("function_call_output", "custom_tool_call_output"):
        yield "result", "\n".join(strings(p.get("output")))


def codex_search(agent, q):
    home = os.environ.get("CODEX_HOME") or os.path.join(HOME, ".codex")
    dbs = sorted(glob.glob(os.path.join(home, "state_*.sqlite")))
    if not dbs:
        return None
    try:
        rows = readonly(dbs[-1]).execute("SELECT cwd, rollout_path, updated_at FROM threads WHERE archived = 0").fetchall()
    except sqlite3.Error:
        return None
    since = (agent.get("since") or 0) / 1000 - 60
    mine = [r for r in rows if same_dir(r[0], agent["cwd"]) and r[2] >= since]
    if not mine:
        return None
    path = max(mine, key=lambda r: r[2])[1].replace("\\\\?\\", "")
    if not os.path.exists(path):
        return None
    return collect(q, jsonl_items(path, q, codex_pieces))


# ---------------------------------------------------------------- OpenCode

def opencode_search(agent, q):
    data = os.environ.get("XDG_DATA_HOME") or os.path.join(HOME, ".local", "share")
    path = os.path.join(data, "opencode", "opencode.db")
    if not os.path.exists(path):
        return None
    try:
        db = readonly(path)
        since = (agent.get("since") or 0) - 60000
        sessions = [r for r in db.execute("SELECT id, directory, time_updated FROM session_v2 WHERE parent_id IS NULL")
                    if same_dir(r[1], agent["cwd"]) and r[2] >= since]
        if not sessions:
            return None
        sid = max(sessions, key=lambda r: r[2])[0]
        rows = db.execute(
            "SELECT time_created, 'message', type, data FROM session_message WHERE session_id = ? AND type = 'user' "
            "UNION ALL SELECT time_created, 'part', type, data FROM session_part WHERE session_id = ? "
            "ORDER BY 1", (sid, sid)).fetchall()
    except sqlite3.Error:
        return None

    def items():
        for ts, table, kind, raw in rows:
            if plain(q) and q.lower() not in raw.lower():
                continue
            d = json.loads(raw)
            if table == "message":
                yield "you", d.get("text") or "", iso(ts)
            elif kind == "text":
                yield "opencode", d.get("text") or "", iso(ts)
            elif kind == "tool":
                state = d.get("state") or {}
                yield "tool", f"{d.get('name')}: " + " ".join(strings(state.get("input"))), iso(ts)
                yield "result", "\n".join(strings(state.get("output"))), iso(ts)

    return collect(q, items())


ADAPTERS = {"claude": claude_search, "codex": codex_search, "opencode": opencode_search}


def kind_of(term):
    """Which adapter fits this terminal, from herdr's agent report and the foreground program."""
    app = ((term.get("status") or {}).get("app") or "").lower()
    fg = term.get("foreground") or {}
    prog = " ".join([fg.get("name") or ""] + (fg.get("argv") or [])[:2]).lower()
    for kind, words in (("claude", ("claude",)), ("codex", ("codex",)), ("opencode", ("opencode",))):
        if any(w in app for w in words) or any(w in prog for w in words):
            return kind
    return None


# ---------------------------------------------------------------- driver

def search_agents(q, agents):
    """{address: {kind, pid, cwd, since}} -> (results, skipped), on this machine."""
    def one(item):
        address, agent = item
        try:
            found = ADAPTERS[agent["kind"]](agent, q)
        except Exception:  # one broken store must not sink the whole search
            found = None
        if not found:
            return {"address": address, "skipped": True}
        count, snips = found
        return {"address": address, "count": count, "snippets": snips}

    with ThreadPoolExecutor(max_workers=8) as pool:
        out = list(pool.map(one, agents.items()))
    return ([o for o in out if not o.get("skipped") and o["count"]],
            [o["address"] for o in out if o.get("skipped")])


def search_remote(hc, machine, q, agents):
    """Run this script on another machine through herdr-core."""
    with open(os.path.abspath(__file__), encoding="utf-8") as f:
        src = f.read()
    for py in ("python3", "python"):
        r = run([hc, "exec", "--on", machine, "-i", py, "-", "--agents", q, json.dumps(agents)], stdin=src)
        if r.returncode == 0:
            d = json.loads(r.stdout)
            return d["results"], d["skipped"], []
    return [], [], list(agents)


def describe(hc, address):
    r = run([hc, "get", address, "--json"])
    if r.returncode != 0:
        return None
    term = json.loads(r.stdout)
    kind = kind_of(term)
    fg = term.get("foreground") or {}
    if not kind:
        return None
    return {"kind": kind, "pid": fg.get("pid"), "cwd": fg.get("cwd") or term.get("cwd"), "since": term.get("created_ms")}


def main():
    if sys.argv[1] == "--agents":
        results, skipped = search_agents(sys.argv[2], json.loads(sys.argv[3]))
        json.dump({"results": results, "skipped": skipped}, sys.stdout, ensure_ascii=False)
        return

    q = sys.argv[1]
    hc = sys.argv[2] if len(sys.argv) > 2 else (shutil.which("hc") or DEFAULT_HC)
    ls = json.loads(run([hc, "ls", "--json"]).stdout)
    live = [t["address"] for t in ls.get("terminals", []) if t.get("state") == "live"]

    with ThreadPoolExecutor(max_workers=8) as pool:
        described = dict(zip(live, pool.map(lambda a: describe(hc, a), live)))
    skipped = [a for a, d in described.items() if not d]
    groups = {}
    for a, d in described.items():
        if d:
            machine, _, local = a.rpartition("/")
            groups.setdefault(machine, {})[local if machine else a] = d

    def run_group(machine):
        if not machine:
            return (*search_agents(q, groups[machine]), [])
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
