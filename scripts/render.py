#!/usr/bin/env python3
"""Validate a graph.json against the repo, compile it to Mermaid, pre-render it in headless Chrome, and write a standalone HTML diagram."""
import argparse, html, json, os, pathlib, re, shlex, shutil, signal, subprocess, sys, tempfile, urllib.parse

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from scan import git, repo_files, web_remote  # noqa: E402

ASSETS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "assets")
MERMAID_JS = os.path.join(ASSETS, "mermaid-12.4.1.min.js")
ID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,39}$")
KINDS = {"actor", "ui", "service", "module", "data", "queue", "external", "config", "infra"}
SHAPES = {"actor": ('(("', '"))'), "data": ('[("', '")]'), "queue": ('[["', '"]]'), "external": ('{{"', '"}}'),
          "config": ('[/"', '"/]'), "ui": ('(["', '"])')}
EDITORS = {"vscode": "vscode://file{abs}{line}", "cursor": "cursor://file{abs}{line}", "idea": "idea://open?file={abs}{line}", "none": ""}
REMOTE_EDITORS = {"vscode": "vscode://vscode-remote/ssh-remote+{host}{abs}{line}", "cursor": "cursor://vscode-remote/ssh-remote+{host}{abs}{line}"}
EDITOR_LINE = {"vscode": ":{n}", "cursor": ":{n}", "idea": "&line={n}"}
HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._@-]*$")
CHROME = ["/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", "/Applications/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing", "/Applications/Chromium.app/Contents/MacOS/Chromium",
          "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge", "google-chrome", "google-chrome-stable", "chromium", "chromium-browser",
          "/opt/google/chrome/chrome", "chrome", "microsoft-edge", "msedge", r"C:\Program Files\Google\Chrome\Application\chrome.exe", r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
          r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"]
LINE_SUFFIX = re.compile(r":\d+(-\d+)?$")


def read(p):
    with open(p, encoding="utf-8") as fh:
        return fh.read()


def write(p, s):
    with open(p, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(s)


def remote_info(root):
    url = web_remote(root)
    if not url:
        return None
    head = git(root, "rev-parse", "HEAD")
    pushed = any(b.strip().startswith("origin/") for b in git(root, "branch", "-r", "--contains", "HEAD").splitlines())
    ref = head if pushed else (git(root, "rev-parse", "--abbrev-ref", "origin/HEAD").removeprefix("origin/") or "HEAD")
    host = urllib.parse.urlparse(url).netloc.lower()
    if "bitbucket" in host:
        pattern = f"{url}/src/{ref}/{{path}}"
    elif "gitlab" in host:
        pattern = f"{url}/-/blob/{ref}/{{path}}"
    elif "dev.azure.com" in host or "visualstudio.com" in host:
        pattern = f"{url}?path=/{{path}}&version=GC{ref}"
    else:
        pattern = f"{url}/blob/{ref}/{{path}}"
    return {"url": url, "ref": ref, "pushed": pushed, "pattern": pattern}


def split_line(p):
    """'src/a.py:10-20' -> ('src/a.py', '10'); plain paths -> (p, '')."""
    m = LINE_SUFFIX.search(p)
    return (p[: m.start()], m.group(0)[1:].split("-")[0]) if m else (p, "")


def path_index(root):
    """Exact-case repo files (git: tracked + untracked-not-ignored, noise included) and their parent dirs."""
    files = repo_files(root, bool(git(root, "rev-parse", "--show-toplevel")), noise=False)
    dirs = {"/".join(f.split("/")[:i]) for f in files for i in range(1, f.count("/") + 1)}
    return set(files), dirs


def tracked_index(root, ref):
    """Paths (files and dirs) present at the ref remote links point to; None when it can't be listed."""
    out = git(root, "ls-tree", "-r", "-z", "--name-only", ref) if ref else ""
    if not out:
        return None
    files = [f for f in out.split("\0") if f]
    return set(files) | {"/".join(f.split("/")[:i]) for f in files for i in range(1, f.count("/") + 1)}


def check_path(p, files, dirs):
    if not isinstance(p, str) or not p.strip():
        return "must be a non-empty string"
    rel = split_line(p)[0].rstrip("/")
    if rel.startswith("/") or ".." in rel.split("/") or "\\" in rel:
        return "must be repo-relative with forward slashes"
    if rel not in files and rel not in dirs:
        return "not in repo (check exact case; ignored/build files don't count)"
    return None


def validate(g, root):
    errs, warns = [], []
    if not isinstance(g, dict) or not isinstance(g.get("nodes"), list) or not isinstance(g.get("edges"), list) or not g.get("title"):
        return ["top level must be an object with title, nodes[] and edges[]"], warns
    if g.get("direction", "TD") not in ("TD", "LR"):
        errs.append("direction must be TD or LR")
    files, dirs = path_index(root)
    groups = {}
    for i, gr in enumerate(g.get("groups") or []):
        gid = gr.get("id") if isinstance(gr, dict) else None
        if not isinstance(gid, str) or not ID_RE.match(gid):
            errs.append(f"groups[{i}].id {gid!r}: must match {ID_RE.pattern}")
            continue
        if gid in groups:
            errs.append(f"duplicate group id {gid}")
        if not gr.get("label"):
            errs.append(f"group {gid}: missing label")
        groups[gid] = gr
    for gid, gr in groups.items():
        if gr.get("parent") is not None and not isinstance(gr.get("parent"), str):
            errs.append(f"group {gid}: parent must be a string")
            gr["parent"] = None
        p, seen = gr.get("parent"), {gid}
        while p:
            if p not in groups:
                errs.append(f"group {gid}: unknown parent {p!r}")
                break
            if p in seen:
                errs.append(f"group {gid}: parent cycle")
                break
            seen.add(p)
            p = groups[p].get("parent")
    nodes = {}
    for i, n in enumerate(g["nodes"]):
        nid = n.get("id") if isinstance(n, dict) else None
        if not isinstance(nid, str) or not ID_RE.match(nid):
            errs.append(f"nodes[{i}].id {nid!r}: must match {ID_RE.pattern}")
            continue
        if nid in nodes:
            errs.append(f"duplicate node id {nid}")
        nodes[nid] = n
        if not n.get("label"):
            errs.append(f"node {nid}: missing label")
        for f in ("kind", "group"):
            if n.get(f) is not None and not isinstance(n.get(f), str):
                errs.append(f"node {nid}: {f} must be a string")
                n[f] = None
        if n.get("kind") is not None and n.get("kind") not in KINDS:
            errs.append(f"node {nid}: kind {n.get('kind')!r} not in {sorted(KINDS)}")
        if n.get("group") is not None and n.get("group") not in groups:
            errs.append(f"node {nid}: unknown group {n.get('group')!r}")
        paths = n.get("paths") or []
        if not isinstance(paths, list):
            errs.append(f"node {nid}: paths must be a list")
            n["paths"] = paths = []
        for p in paths:
            why = check_path(p, files, dirs)
            if why:
                errs.append(f"node {nid}: path {p!r} {why}")
        if not paths and n.get("kind") not in ("actor", "external"):
            warns.append(f"node {nid}: no paths (only actor/external nodes should lack them)")
    deg = dict.fromkeys(nodes, 0)
    for i, e in enumerate(g["edges"]):
        if not isinstance(e, dict):
            errs.append(f"edges[{i}]: must be an object")
            continue
        for end in ("from", "to"):
            v = e.get(end)
            if not isinstance(v, str) or v not in nodes:
                errs.append(f"edges[{i}].{end} {v!r}: unknown node")
            else:
                deg[v] += 1
        style = e.get("style", "solid")
        if style not in ("solid", "dashed", "thick"):
            errs.append(f"edges[{i}].style must be solid|dashed|thick")
        ev = e.get("evidence")
        if ev is not None:
            why = check_path(ev, files, dirs)
            if why:
                errs.append(f"edges[{i}] evidence {ev!r} {why}")
        elif style != "dashed" and nodes.get(e.get("from"), {}).get("kind") not in ("actor", "external"):
            warns.append(f"edges[{i}] {e.get('from')}->{e.get('to')}: {style} edge without evidence; add evidence or make it dashed")
    for k, d in deg.items():
        if d == 0:
            warns.append(f"node {k}: no edges")
    used = {n.get("group") for n in nodes.values()} | {gr.get("parent") for gr in groups.values()}
    for gid in groups:
        if gid not in used:
            warns.append(f"group {gid}: empty")
    if len(nodes) > 45:
        warns.append(f"{len(nodes)} nodes: diagrams over ~45 nodes get hard to read")
    return errs, warns


def q(s):
    """Label text for SVG (non-HTML) labels: Mermaid strips <...> and mangles #entity; there, so substitute look-alikes."""
    s = re.sub(r"\s+", " ", str(s)).strip()
    s = s.replace('"', "\u201d").replace("<", "\u2039").replace(">", "\u203a").replace("`", "\u02cb")
    return re.sub(r"#(?=\w+;)", "\uff03", s)


def compile_mermaid(g):
    nodes, groups = g["nodes"], {gr["id"]: gr for gr in g.get("groups") or []}
    children = {gid: [] for gid in groups}
    for gid, gr in groups.items():
        if gr.get("parent"):
            children[gr["parent"]].append(gid)
    out = [f"flowchart {g.get('direction', 'TD')}"]

    def node_line(n, ind):
        o, c = SHAPES.get(n.get("kind", "module"), ('["', '"]'))
        return f"{ind}n_{n['id']}{o}{q(n['label'])}{c}:::k_{n.get('kind', 'module')}"

    def emit_group(gid, depth):
        ind = "  " * depth
        out.append(f'{ind}subgraph g_{gid}["{q(groups[gid]["label"])}"]')
        for c in children[gid]:
            emit_group(c, depth + 1)
        out.extend(node_line(n, ind + "  ") for n in nodes if n.get("group") == gid)
        out.append(f"{ind}end")

    for gid, gr in groups.items():
        if not gr.get("parent"):
            emit_group(gid, 1)
    out.extend(node_line(n, "  ") for n in nodes if not n.get("group"))
    for i, e in enumerate(g["edges"]):
        arrow = {"dashed": "-.->", "thick": "==>"}.get(e.get("style", "solid"), "-->")
        lbl = f'|"{q(e["label"])}"|' if e.get("label") else ""
        out.append(f"  n_{e['from']} e{i}@{arrow}{lbl} n_{e['to']}")
    return "\n".join(out) + "\n"


def safe_script(s):
    return re.sub(r"</(script)", r"<\\/\1", s, flags=re.I)


def file_uri(p):
    return pathlib.Path(p).resolve().as_uri()


def is_headless():
    """True when the diagram will be viewed on another machine: an SSH session, or Linux with no display."""
    if any(os.environ.get(v) for v in ("SSH_CONNECTION", "SSH_CLIENT", "SSH_TTY")):
        return True
    return sys.platform.startswith("linux") and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def build_data(g, mmd, root, remote, editor, remote_host=None, local_files=True):
    ed, tracked = EDITORS[editor], tracked_index(root, remote["ref"] if remote else "")
    if remote_host:
        ed = REMOTE_EDITORS[editor].replace("{host}", urllib.parse.quote(remote_host, safe="@"))

    def links(p):
        rel, line = split_line(p)
        absp = pathlib.Path(root, rel.rstrip("/")).resolve()
        posix = absp.as_posix() if absp.as_posix().startswith("/") else "/" + absp.as_posix()
        rem = ""
        if remote and (tracked is None or rel.rstrip("/") in tracked):
            rem = remote["pattern"].replace("{path}", urllib.parse.quote(rel.rstrip("/")))
            rem += f"#L{line}" if line and "?path=" not in rem else ""
        edl = ed.replace("{abs}", urllib.parse.quote(posix)).replace("{line}", EDITOR_LINE[editor].format(n=line) if line else "") if ed else ""
        return {"path": p, "remote": rem, "editor": edl, "file": absp.as_uri() if local_files else ""}

    def rel(e, other):
        return {other: e[other], "label": e.get("label", ""), "style": e.get("style", "solid"), "evidence": links(e["evidence"]) if e.get("evidence") else None}

    meta = {n["id"]: {"label": n["label"], "kind": n.get("kind", "module"), "description": n.get("description") or "",
                      "links": [links(p) for p in n.get("paths") or []],
                      "out": [rel(e, "to") for e in g["edges"] if e["from"] == n["id"]],
                      "in": [rel(e, "from") for e in g["edges"] if e["to"] == n["id"]]} for n in g["nodes"]}
    return {"title": g["title"], "summary": g.get("summary", ""), "mermaid": mmd, "nodes": meta, "editor": editor,
            "edges": [{"i": i, "from": e["from"], "to": e["to"]} for i, e in enumerate(g["edges"])],
            "remote": remote["url"] if remote else "", "ref": remote["ref"] if remote else "", "pushed": remote["pushed"] if remote else None,
            "root": root, "svg": None}


def build_html(data, with_lib):
    lib = "<script>" + safe_script(read(MERMAID_JS)) + "</script>" if with_lib else ""
    subs = {"TITLE": html.escape(data["title"]), "DATA": json.dumps(data).replace("<", "\\u003c"), "MERMAID_LIB": lib}
    return re.sub(r"\{\{(TITLE|DATA|MERMAID_LIB)\}\}", lambda m: subs[m.group(1)], read(os.path.join(ASSETS, "template.html")))


def find_chrome():
    """(path, error): $REPO_DIAGRAM_CHROME when set, else the first known Chrome/Chromium/Edge."""
    env = os.path.expanduser(os.environ.get("REPO_DIAGRAM_CHROME", ""))
    if env:
        p = env if os.path.isabs(env) else shutil.which(env)
        if p and os.path.isfile(p) and os.access(p, os.X_OK):
            if is_snap(p):
                print(f"WARN  REPO_DIAGRAM_CHROME={env!r} is snap Chromium, which usually cannot read the temp files")
            return p, ""
        return None, f"REPO_DIAGRAM_CHROME={env!r} is not an executable file"
    snaps = []
    for c in CHROME:
        p = c if os.path.isabs(c) else shutil.which(c)
        if p and os.path.exists(p):
            if is_snap(p):
                snaps.append(p)
                continue
            return p, ""
    hint = f" (skipped snap {', '.join(snaps)}: it cannot read the temp files)" if snaps else ""
    return None, f"no usable Chrome, Chromium or Edge found{hint}; install Chrome for Testing or google-chrome, or set REPO_DIAGRAM_CHROME to its binary"


def is_snap(p):
    """Ubuntu's chromium/chromium-browser are snap wrappers whose confinement hides /tmp."""
    rp = os.path.realpath(p)
    if p.startswith("/snap/") or rp.startswith("/snap/") or os.path.basename(rp) == "snap":
        return True
    try:
        with open(rp, "rb") as fh:
            head = fh.read(4096)
    except OSError:
        return False
    return head.startswith(b"#!") and (b"/snap/" in head or b"snap run" in head)


_no_sandbox = False
TMP_KW = {"ignore_cleanup_errors": True} if sys.version_info >= (3, 10) else {}


def chrome_flags():
    """Chrome refuses to run as root without --no-sandbox; containers often have a tiny /dev/shm."""
    flags = []
    root = hasattr(os, "geteuid") and os.geteuid() == 0
    if _no_sandbox or root or os.path.exists("/.dockerenv") or os.path.exists("/run/.containerenv"):
        flags.append("--no-sandbox")
    if sys.platform.startswith("linux"):
        flags.append("--disable-dev-shm-usage")
    return flags


def run_chrome(chrome, url):
    """(stdout, returncode, stderr); on timeout kills Chrome's whole process group so no renderer outlives it."""
    with tempfile.TemporaryDirectory(prefix="repo-diagram-", **TMP_KW) as prof:
        args = [chrome, "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check", *chrome_flags(), f"--user-data-dir={prof}",
                "--virtual-time-budget=20000", "--dump-dom", url]
        pr = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
        try:
            out, err = pr.communicate(timeout=120)
        except BaseException:
            kill_tree(pr)
            raise
    return out.decode("utf-8", "replace"), pr.returncode, err.decode("utf-8", "replace")


def kill_tree(pr):
    """Chrome runs in its own session, so signals to this script never reach it: kill its whole group on any abort."""
    try:
        if hasattr(os, "killpg"):
            os.killpg(pr.pid, signal.SIGKILL)
        else:
            pr.kill()
    except (ProcessLookupError, PermissionError):
        pass
    pr.communicate()


def dump_dom(chrome, url):
    """(dom, diagnostic). Retries once with --no-sandbox when Chrome has no usable sandbox (AppArmor userns limits, non-root containers)."""
    global _no_sandbox
    out, rc, err = run_chrome(chrome, url)
    if "<html" not in out and "--no-sandbox" not in chrome_flags() and re.search(r"No usable sandbox|--no-sandbox", err):
        _no_sandbox = True
        print("WARN  Chrome has no usable sandbox here; retrying with --no-sandbox")
        out, rc, err = run_chrome(chrome, url)
    tail = err.strip()[-800:] or "no stderr"
    return out, "" if "<html" in out else f"Chrome produced no page (exit {rc}): {tail}"


def status(dom):
    tag = re.search(r"<html[^>]*>", dom)
    attrs = dict(re.findall(r'data-repo-diagram-([a-z-]+)="([^"]*)"', tag.group(0))) if tag else {}
    err = re.findall(r'<pre id="render-error"[^>]*>(.*?)</pre>', dom, re.S)
    return attrs, html.unescape(err[-1].strip()[:2000]) if err else ""


def minify_svg(svg):
    """Drop Mermaid's base64 edge-point metadata and round coordinates to 0.1px (roughly 3x smaller, visually identical)."""
    svg = re.sub(r'\sdata-points="[^"]*"', "", svg)
    return re.sub(r"(\d+\.\d)\d+", r"\1", svg)


def prerender(chrome, data, tmpdir):
    """Render light and dark SVGs once in headless Chrome so the output needs no runtime library."""
    p = os.path.join(tmpdir, "prerender.html")
    write(p, build_html(data, with_lib=True))
    dom, diag = dump_dom(chrome, file_uri(p) + "#prerender")
    attrs, err = status(dom)
    if attrs.get("render") != "ok":
        return None, err or diag or "prerender did not finish"
    svgs = {}
    for t in ("light", "dark"):
        m = re.search(rf'<textarea id="pre-{t}"[^>]*>(.*?)</textarea>', dom, re.S)
        if m:
            svgs[t] = minify_svg(html.unescape(m.group(1)))
    return (svgs, "") if len(svgs) == 2 else (None, "prerender produced no SVG")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("graph", nargs="?", help="path to graph.json")
    ap.add_argument("--check-browser", action="store_true", help="only report which headless browser would be used; exit 3 if none")
    ap.add_argument("--root", help="repo root (default: parent of the enclosing .repo-diagram dir, else git toplevel)")
    ap.add_argument("--out", help="output HTML (default: diagram.html next to graph.json)")
    ap.add_argument("--editor", choices=sorted(EDITORS), help="link scheme for 'Open in' (default: $REPO_DIAGRAM_EDITOR or vscode)")
    ap.add_argument("--remote-host", help="VS Code/Cursor Remote-SSH host alias for editor links; implies --links remote. $REPO_DIAGRAM_REMOTE_HOST supplies the alias but only applies once remote mode is detected")
    ap.add_argument("--links", choices=["auto", "local", "remote"], default="auto", help="remote: no file:// links, editor links only via --remote-host (auto: remote over SSH or on Linux without a display)")
    a = ap.parse_args()
    if a.check_browser:
        chrome, why = find_chrome()
        print(f"OK    browser: {chrome}" if chrome else f"ERROR {why}")
        return 0 if chrome else 3
    if not a.graph:
        ap.error("graph is required")
    if not a.editor:
        a.editor = os.environ.get("REPO_DIAGRAM_EDITOR", "vscode")
        if a.editor not in EDITORS:
            print(f"WARN  REPO_DIAGRAM_EDITOR={a.editor!r} not in {sorted(EDITORS)}; using vscode")
            a.editor = "vscode"
    remote_mode = a.links == "remote" or (a.links == "auto" and (bool(a.remote_host) or is_headless()))
    host = a.remote_host if a.remote_host is not None else os.environ.get("REPO_DIAGRAM_REMOTE_HOST", "")
    if not remote_mode:
        if a.remote_host:
            print("WARN  --remote-host ignored with --links local")
        host = ""
    elif host and not HOST_RE.match(host):
        print(f"ERROR remote host {host!r}: use the alias from your ssh config, e.g. my-ec2 or ec2-user@my-ec2")
        return 2
    elif a.editor != "none" and not (host and a.editor in REMOTE_EDITORS):
        why = f"{a.editor} has no Remote-SSH links" if host else "pass --remote-host <your Remote-SSH alias> to enable them"
        print(f"WARN  remote session: editor links off ({why})")
        a.editor = "none"
    ed_host = host if a.editor in REMOTE_EDITORS else ""

    gpath = os.path.realpath(a.graph)
    if a.root:
        root = os.path.realpath(a.root)
    else:
        anc = next((p for p in pathlib.Path(gpath).parents if p.name == ".repo-diagram"), None)
        root = str(anc.parent) if anc else git(os.path.dirname(gpath), "rev-parse", "--show-toplevel")
        if not root:
            print("ERROR cannot infer repo root; pass --root")
            return 2
    try:
        g = json.loads(read(gpath))
    except (OSError, ValueError) as ex:
        print(f"ERROR graph.json unreadable: {ex}")
        return 2
    rd = os.path.join(root, ".repo-diagram")
    if os.path.realpath(gpath).startswith(rd + os.sep) and not os.path.exists(os.path.join(rd, ".gitignore")):
        write(os.path.join(rd, ".gitignore"), "*\n")
    errs, warns = validate(g, root)
    for w in warns:
        print(f"WARN  {w}")
    if errs:
        for e in errs:
            print(f"ERROR {e}")
        print(f"{len(errs)} error(s); nothing written")
        return 1

    out = os.path.realpath(a.out) if a.out else os.path.join(os.path.dirname(gpath), "diagram.html")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    remote = remote_info(root)
    mmd = compile_mermaid(g)
    mmd_path, tmp_out = os.path.splitext(out)[0] + ".mmd", None
    data = build_data(g, mmd, root, remote, a.editor, ed_host or None, not remote_mode)
    if remote and not remote["pushed"]:
        print(f"WARN  HEAD is not on origin; remote links use '{remote['ref']}' and may 404 for new files")

    chrome, why = find_chrome()
    if not chrome:
        print(f"ERROR {why}; nothing written")
        return 3
    try:
        fd, tmp_out = tempfile.mkstemp(prefix="." + os.path.basename(os.path.splitext(out)[0]) + ".", suffix=".tmp.html", dir=os.path.dirname(out))
        os.close(fd)
        if os.path.exists(out):
            shutil.copymode(out, tmp_out)
        else:
            umask = os.umask(0)
            os.umask(umask)
            os.chmod(tmp_out, 0o666 & ~umask)
    except OSError as ex:
        print(f"ERROR cannot write next to {out}: {ex}")
        if tmp_out and os.path.exists(tmp_out):
            os.remove(tmp_out)
        return 2
    for sig in ("SIGHUP", "SIGTERM"):
        if hasattr(signal, sig):
            signal.signal(getattr(signal, sig), lambda n, _: sys.exit(128 + n))
    try:
        with tempfile.TemporaryDirectory(prefix="repo-diagram-", **TMP_KW) as tmp:
            svgs, err = prerender(chrome, data, tmp)
        if not svgs:
            print(f"ERROR Mermaid render failed: {err}")
            return 3
        data["svg"] = svgs
        write(tmp_out, build_html(data, with_lib=False))
        dom, diag = dump_dom(chrome, file_uri(tmp_out))
        attrs, err = status(dom)
        bound = attrs.get("nodes-bound", "")
        if attrs.get("render") != "ok" or bound != str(len(g["nodes"])):
            print(f"ERROR final page check failed: render={attrs.get('render')} nodes bound={bound}/{len(g['nodes'])} {err or diag}; previous outputs left untouched")
            return 3
        os.replace(tmp_out, out)
    except (subprocess.TimeoutExpired, OSError) as ex:
        print(f"ERROR headless Chrome failed: {ex or 'timed out'}; previous outputs left untouched")
        return 3
    finally:
        if tmp_out and os.path.exists(tmp_out):
            os.remove(tmp_out)
    write(mmd_path, mmd)
    print(f"wrote {out} ({os.path.getsize(out) // 1024} KB, {len(g['nodes'])} nodes, {len(g['edges'])} edges) and {mmd_path}")
    print("OK    rendered and every node is clickable (headless Chrome)")
    if remote_mode:
        print(f"REMOTE no local display: do not open it here. Copy it to the machine with the browser and open it there: scp {host or '<host>'}:{shlex.quote(out)} .")
    return 0


if __name__ == "__main__":
    sys.exit(main())
