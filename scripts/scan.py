#!/usr/bin/env python3
"""Collect repo context for diagramming: metadata, README, manifests, and a budgeted file tree."""
import argparse, os, re, subprocess, sys
from collections import defaultdict

# Walk mode only (git mode trusts .gitignore). Skipped at any depth / only at the top level.
WALK_SKIP_ANY = {".git", "node_modules", "__pycache__", ".venv", "venv", ".idea", ".sfdx", ".sf", ".gradle", ".terraform", ".repo-diagram",
                 ".cache", ".next", ".nuxt", ".vscode", ".hg", ".svn", ".tox", ".mypy_cache",
                 ".pytest_cache", ".ruff_cache", ".DS_Store"}
WALK_SKIP_TOP = {"dist", "build", "out", "target", "obj", "coverage"}
# Both modes: tracked-but-generated trees (SF CLI Apex stubs, committed deps) that drown the tree.
NOISE_DIRS = {".sfdx", ".sf", "node_modules", ".repo-diagram"}
NOISE_EXT = (".png", ".jpg", ".jpeg", ".gif", ".ico", ".svg", ".webp", ".pdf", ".zip", ".gz", ".tgz", ".jar", ".class", ".so", ".dylib",
             ".dll", ".exe", ".woff", ".woff2", ".ttf", ".eot", ".mp4", ".mp3", ".mov", ".lock", ".map", ".min.js", ".min.css", ".pyc")
NOISE_FILES = {"package-lock.json", "yarn.lock", "pnpm-lock.yaml", "poetry.lock", "Cargo.lock", "go.sum", "composer.lock", ".DS_Store"}
MANIFESTS = {"package.json", "pyproject.toml", "setup.py", "requirements.txt", "Cargo.toml", "go.mod", "pom.xml", "build.gradle",
             "build.gradle.kts", "Gemfile", "composer.json", "sfdx-project.json", "Dockerfile", "docker-compose.yml", "docker-compose.yaml",
             "Makefile", "tsconfig.json", "angular.json", "next.config.js", "next.config.mjs", "vite.config.ts", "serverless.yml",
             "appsscript.json", ".clasp.json", "CLAUDE.md", "AGENTS.md"}


def git(root, *args):
    try:
        r = subprocess.run(["git", "-C", root, *args], capture_output=True, timeout=60)
        return r.stdout.decode("utf-8", "replace").strip() if r.returncode == 0 else ""
    except Exception:
        return ""


def repo_files(root, in_git, noise=True, tracked_only=False):
    """Repo files (noise-filtered unless noise=False), repo-relative with forward slashes, exact case."""
    if in_git:
        out = git(root, "ls-files", "-z", "--cached", *([] if tracked_only else ["--others", "--exclude-standard"]))
        files = [f for f in out.split("\0") if f and not f.startswith(".repo-diagram/") and os.path.lexists(os.path.join(root, f))]
    else:
        files = []
        for d, dirs, names in os.walk(root):
            dirs[:] = sorted(x for x in dirs if x not in WALK_SKIP_ANY and not (d == root and x in WALK_SKIP_TOP))
            files += [os.path.relpath(os.path.join(d, n), root).replace(os.sep, "/") for n in names]
    return sorted({f for f in files if not (noise and is_noise(f))})


def is_noise(rel):
    parts = rel.split("/")
    return parts[-1] in NOISE_FILES or parts[-1].lower().endswith(NOISE_EXT) or any(p in NOISE_DIRS for p in parts[:-1])


def web_remote(root):
    """origin as a browsable https URL with any credentials stripped, or ''."""
    url = git(root, "remote", "get-url", "origin")
    if not url:
        return ""
    url = url.strip().rstrip("/")
    m = re.match(r"^(?:[^@/]+@)?(?:ssh\.dev\.azure\.com|vs-ssh\.visualstudio\.com):v3/([^/]+)/([^/]+)/(.+)$", url)
    if m:
        return f"https://dev.azure.com/{m[1]}/{m[2]}/_git/{m[3]}"
    if re.match(r"^[A-Za-z]:[\\/]|^/|^\.|^file:", url):
        return ""  # local path remote
    url = re.sub(r"^([a-z][a-z0-9+.-]*)://[^@/]*@", r"\1://", url, flags=re.I)  # strip userinfo, any scheme
    m = re.match(r"^(?:ssh|git)://([^/:]+)(?::\d+)?/(.*)$", url, flags=re.I) or re.match(r"^(?:[^@/:]+@)?([^/:]+):(?!//)(.*)$", url)
    if m:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*|\[[0-9A-Fa-f:]+\]", m[1]):
            return ""
        url = f"https://{ssh_hostname(m[1])}/{m[2].lstrip('/')}"
    return re.sub(r"\.git$", "", url) if re.match(r"^https?://", url, flags=re.I) else ""


SSH_WEB_HOSTS = {"ssh.github.com": "github.com", "altssh.gitlab.com": "gitlab.com", "altssh.bitbucket.org": "bitbucket.org"}


def ssh_hostname(alias):
    """Resolve ~/.ssh/config Host aliases (e.g. github.com-work) to the real HostName via `ssh -G` (no connection;
    evaluates the user's own ssh config, including any Match exec rules)."""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", alias):
        return alias
    try:
        out = subprocess.run(["ssh", "-G", "--", alias], capture_output=True, text=True, timeout=5).stdout
        m = re.search(r"^hostname (\S+)$", out, re.M)
        host = m[1] if m else alias
        return SSH_WEB_HOSTS.get(host.lower(), host)
    except Exception:
        return alias


def collapse_meta(files):
    """Hide Salesforce X-meta.xml when X itself is listed; the pair is one artifact."""
    s = set(files)
    return [f for f in files if not (f.endswith("-meta.xml") and f[: -len("-meta.xml")] in s)]


def render_tree(files, budget):
    """Expand directories smallest-first until the line budget is spent; unexpanded dirs show a file count."""
    children, total = defaultdict(set), defaultdict(int)
    for f in files:
        parts = f.split("/")
        for i in range(len(parts)):
            children["/".join(parts[:i])].add("/".join(parts[: i + 1]) + ("/" if i < len(parts) - 1 else ""))
        for i in range(1, len(parts)):
            total["/".join(parts[:i])] += 1
    expanded, used = {""}, len(children[""])
    frontier = [c[:-1] for c in children[""] if c.endswith("/")]
    while frontier:
        frontier.sort(key=lambda d: (len(children[d]), d))
        d = frontier.pop(0)
        if used + len(children[d]) > budget:
            continue
        expanded.add(d)
        used += len(children[d])
        frontier += [c[:-1] for c in children[d] if c.endswith("/")]
    out = []

    def walk(d, depth):
        for c in sorted(children[d], key=lambda x: (not x.endswith("/"), x.lower())):
            if c.endswith("/"):
                p = c[:-1]
                out.append(f"{'  ' * depth}{p.rsplit('/', 1)[-1]}/" + ("" if p in expanded else f"  [{total[p]} files, collapsed]"))
                if p in expanded:
                    walk(p, depth + 1)
            else:
                out.append(f"{'  ' * depth}{c.rsplit('/', 1)[-1]}")

    walk("", 0)
    return out, len(expanded) - 1 < len(total)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("path", nargs="?", default=".")
    ap.add_argument("--budget", type=int, default=1200, help="max tree lines")
    ap.add_argument("--readme-lines", type=int, default=250)
    a = ap.parse_args()

    start = os.path.realpath(a.path)
    if not os.path.isdir(start):
        print(f"ERROR not a directory: {start}")
        return 2
    top = git(start, "rev-parse", "--show-toplevel")
    in_git = bool(top)
    root = os.path.realpath(top) if in_git else start
    scope = os.path.relpath(start, root).replace(os.sep, "/")
    if scope.startswith(".."):
        print(f"ERROR scope {start} is outside repo root {root}")
        return 2
    files = repo_files(root, in_git)
    if scope != ".":
        files = [f for f in files if f.startswith(scope + "/")]
    shown = collapse_meta(files)

    print("## repo")
    print(f"root: {root}")
    print(f"scope: {scope}")
    print(f"git: {'yes' if in_git else 'no'}")
    if in_git:
        print(f"remote: {web_remote(root) or '(none)'}")
        print(f"branch: {git(root, 'rev-parse', '--abbrev-ref', 'HEAD')}")
        print(f"head: {git(root, 'rev-parse', '--short', 'HEAD')}")
    print(f"files: {len(files)} (noise filtered; {len(files) - len(shown)} Salesforce -meta.xml companions hidden from the tree)")

    base = 0 if scope == "." else scope.count("/") + 1
    mans = [f for f in files if f.rsplit("/", 1)[-1] in MANIFESTS and f.count("/") <= base + 2]
    print("\n## manifests / config (up to 2 levels below scope)")
    print("\n".join(mans) or "(none)")

    readmes = [f for f in files if re.fullmatch(r"(?i)readme(\.[a-z]+)?", f.rsplit("/", 1)[-1])]
    readme = next((f for f in readmes if f.count("/") == base), readmes[0] if readmes else None)
    print(f"\n## readme: {readme or '(none)'}")
    if readme:
        with open(os.path.join(root, readme), encoding="utf-8", errors="replace") as fh:
            lines = fh.read().splitlines()
        print("\n".join(lines[: a.readme_lines]))
        if len(lines) > a.readme_lines:
            print(f"... ({len(lines) - a.readme_lines} more lines)")

    tree, collapsed = render_tree(shown, a.budget)
    hint = "git ls-files <dir>" if in_git else "find <dir> -type f"
    print("\n## tree" + (f" (some dirs collapsed; list one with `{hint}` if it matters)" if collapsed else ""))
    print("\n".join(tree))
    return 0


if __name__ == "__main__":
    sys.exit(main())
