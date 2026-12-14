# repo-diagram

A Claude Code skill that turns a repository into an interactive architecture diagram: a single offline HTML file you open in a browser. GitDiagram-style, but local, with no API key and no upload.

Claude reads the code and writes a graph of components, groups and relationships. Each relationship cites the `path:line` that makes the call, or is drawn dashed. `scripts/render.py` checks every path against the repo, compiles the graph to Mermaid, pre-renders it in headless Chrome, and reloads the page to confirm that every component is clickable.

## Requirements

- Claude Code
- Python 3.9+ (standard library only)
- A headless-capable Chrome, Chromium or Edge. No display is needed.
- git (optional; adds links to the git host and faster file listing)

## Install

Skills live in `~/.claude/skills/<name>/` (all projects) or `<project>/.claude/skills/<name>/` (one project).

Clone it and link it in:

```sh
git clone https://github.com/handcrafting-codes/repo-diagram.git ~/work/repo-diagram
ln -s ~/work/repo-diagram ~/.claude/skills/repo-diagram
```

Or copy the folder:

```sh
cp -R repo-diagram ~/.claude/skills/repo-diagram
```

Start a new Claude Code session so the skill is discovered, then confirm a browser is found:

```sh
python3 ~/.claude/skills/repo-diagram/scripts/render.py --check-browser
```

### Browser setup

| Platform | What to install |
|---|---|
| macOS | Google Chrome, Chromium or Edge in `/Applications` |
| Linux desktop | `google-chrome` or a non-snap `chromium` |
| Linux server / AWS | [Chrome for Testing](https://googlechromelabs.github.io/chrome-for-testing/) or Google's `.deb`/`.rpm` |
| Windows | Chrome or Edge in the default location |

Snap Chromium (Ubuntu's default `chromium`) is skipped because its confinement hides the temp files. If the browser is somewhere non-standard:

```sh
export REPO_DIAGRAM_CHROME=~/chrome-linux64/chrome
```

As root or in Docker/Podman the script adds `--no-sandbox` itself, and it retries with `--no-sandbox` once when Chrome reports no usable sandbox (Ubuntu 24.04, non-root containers).

## Use

In Claude Code, from inside a repo:

- `diagram this repo`
- `/repo-diagram`
- `/repo-diagram force-app data flow only`
- `map the integration layer, left to right`

Optional arguments, in free text: a subfolder, a focus, `LR`/`TD`, `--editor cursor|idea|none`.

Output goes to `<repo>/.repo-diagram/`:

| File | What it is |
|---|---|
| `diagram.html` | The diagram, about 100–550 KB, works offline |
| `diagram.mmd` | Mermaid source, can be pasted into a README or PR |
| `graph.json` | The graph Claude wrote; edit it and ask to re-render |
| `.gitignore` | `*`, so the folder never shows up in `git status` |

In the page:
- drag to pan; Ctrl/⌘ + wheel or `+`/`−` to zoom; `f` fits the diagram, `t` toggles the theme.
- click a component to see its files, what it calls and what uses it, with evidence links.
- each file links to your editor, to the git host at the pushed commit, and to the local file.
- export as SVG, PNG or Mermaid source.

To update after code changes, ask Claude to update the diagram. It edits the existing `graph.json` rather than starting over.

## Remote machines (SSH, AWS, no display)

When Claude Code runs on a remote machine, the skill notices (an SSH session, or Linux with no display) and switches to remote mode:

- `file://` links are left out, since they would point at the server's disk.
- The file isn't opened; Claude prints an `scp` command to copy it to your laptop.
- Editor links are off unless you name the SSH alias your VS Code or Cursor uses for that machine. They then open through Remote-SSH:

```sh
export REPO_DIAGRAM_REMOTE_HOST=my-ec2
```

`--remote-host <alias>` does the same and also forces remote mode. `--links local|remote` overrides the detection, e.g. for a stale `DISPLAY` (Xvfb) or a stale `SSH_CONNECTION` inside tmux.

## Settings

| Environment variable | Effect |
|---|---|
| `REPO_DIAGRAM_CHROME` | Browser binary to use |
| `REPO_DIAGRAM_EDITOR` | Default editor links: `vscode` (default), `cursor`, `idea`, `none` |
| `REPO_DIAGRAM_REMOTE_HOST` | Remote-SSH alias for editor links in remote mode |

## Running the scripts directly

```sh
python3 scripts/scan.py [subfolder] [--budget 1200]   # context Claude reads
python3 scripts/render.py <repo>/.repo-diagram/graph.json --root <repo>
```

`render.py` exit codes:
- `0` written and verified.
- `1` the graph failed validation; nothing written.
- `2` bad input: unreadable graph, root not found, bad host alias, or output folder not writable.
- `3` the browser is missing, failed to start, or the render check failed; previous outputs untouched.

## Layout

```
SKILL.md                    instructions Claude follows
scripts/scan.py             repo context: remote, manifests, README, trimmed tree
scripts/render.py           validate, compile to Mermaid, pre-render, verify
assets/template.html        the page
assets/mermaid-12.4.1.min.js  pinned Mermaid, used only while pre-rendering
assets/mermaid-LICENSE      MIT
```
