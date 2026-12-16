# agent-search

A quick switcher for [Herdr](https://herdr.dev) that also searches what your agents said.

When you run many coding agents across spaces, tabs and machines, you remember
*what* an agent said ("the one that talked about the rate limit") and not where
it is. Press <kbd>Ctrl</kbd>+<kbd>K</kbd>, type the words, press <kbd>Enter</kbd>
to jump to that agent.

| Opens on what needs you | Type to search every transcript |
| --- | --- |
| ![Switcher](docs/switcher.png) | ![Search](docs/search.png) |

<sub>Screenshots use the made-up data in [`demo/demo.json`](demo/demo.json).</sub>

## What it does

- **Opens on your inbox.** Agents are grouped as *Needs you* (waiting for input),
  *Unread* (finished while you weren't looking), *Working* and *Idle*, newest first.
- **Filters agents by name,** tab and space as you type.
- **Searches transcripts.** From two characters on, it searches the full
  conversation of every Claude Code agent: your prompts, Claude's replies, tool
  calls and tool output. Each hit shows who said it, a snippet with the match
  highlighted, how many times it matched and how long ago.
- **Covers every machine.** Agents on machines connected to Herdr
  (`remote/t6`) are searched on that machine, through herdr-core.
- **Jumps.** <kbd>↑</kbd>/<kbd>↓</kbd> to move, <kbd>Enter</kbd> to focus the
  agent's pane, <kbd>Esc</kbd> to close.

## Why transcripts and not the terminal

Claude Code redraws its own screen, so the terminal's scrollback only keeps
the last screenful. The full conversation is on disk, so `search.py` finds it:

```
hc get <terminal> --json             -> foreground claude process pid
~/.claude/sessions/<pid>.json        -> sessionId
~/.claude/projects/*/<sessionId>.jsonl -> transcript
```

When [ripgrep](https://github.com/BurntSushi/ripgrep) is installed it prefilters
the transcript, so even transcripts of a few hundred MB search in about a second.
For an agent on another machine, the script pipes itself to
`hc exec --on <machine> -i python3 -` and runs there.

## Install

Needs Herdr, Python 3.8+ on every machine you want searched, and optionally `rg`.

```sh
git clone https://github.com/rozium/herdr-agent-search ~/.config/herdr-app/mods/agent-search
```

On Windows the folder is `%USERPROFILE%\.config\herdr-app\mods\agent-search`.

Then bind a key in `~/.config/herdr-app/keys.json`, under `"global"`:

```json
"ctrl-k": "mod.open:agent-search"
```

`ctrl-k` takes the key away from terminal programs (shells and Claude Code use it
to delete to the end of the line). Pick another key if you use that. The mod is
also in the command palette as **Search agents**.

Check it loads:

```sh
herdr-app check ~/.config/herdr-app/mods/agent-search
```

## Demo mode

Copy `demo/demo.json` to the mod's folder (`agent-search/demo.json`) and the
switcher shows its made-up agents and messages instead of yours. Add
`"query": "rate limit"` to open it already searching. Delete the file to go back.
This is how the screenshots were taken, without showing real work.

## Files

| File | What |
| --- | --- |
| `main.js` | The popup (gpui-kit). |
| `search.py` | Maps terminals to transcripts and searches them; prints JSON. Runs standalone: `python search.py "rate limit"`. |
| `mod.json` | Opens as a popup at the top; adds the palette entry. |
| `demo/demo.json` | Sample data for demo mode. |

## Limits

- Only Claude Code transcripts are searched. Other agents and plain shells are
  matched by name only.
- Enter takes you to the agent, not to the message inside its scrollback.

## License

[MIT](LICENSE)
