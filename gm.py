#!/usr/bin/env python3
"""GitHub Repository Manager v4.0 - a colorful terminal front-end for git + gh.

Runs on Termux, Linux, macOS and Windows. Standard library only.
"""
from __future__ import annotations

import contextlib
import datetime
import getpass
import itertools
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from pathlib import Path

APP = "GITHUB REPOSITORY MANAGER"
VERSION = "4.0"
CONFIG_FILE = Path.home() / ".gm_config.json"
LOG_FILE = Path.home() / ".gm_history.log"

DEFAULTS = {
    "theme": "neon",
    "fancy_text": True,
    "default_visibility": "private",
    "commit_message": "Update via GitHub Repository Manager",
    "skip_junk": True,
    "animations": True,
}

JUNK_DIRS = {"__pycache__", "node_modules", ".venv", "venv", ".mypy_cache",
             ".pytest_cache", ".idea"}
JUNK_FILES = {".DS_Store", "Thumbs.db"}
SECRET_NAMES = {".env", "id_rsa", "id_ed25519", "credentials.json",
                "token.json", ".npmrc", ".pypirc", ".netrc"}
SECRET_SUFFIXES = (".pem", ".key", ".session", ".p12", ".pfx", ".keystore")
SECRET_PATTERNS = {
    "GitHub token": r"gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{50,}",
    "Telegram bot token": r"\b\d{8,10}:[A-Za-z0-9_-]{35}\b",
    "AWS access key": r"\bAKIA[0-9A-Z]{16}\b",
    "Private key": r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
    "Database URL with password":
        r"(mongodb(\+srv)?|postgres(ql)?|mysql|redis)://[^\s:/'\"]*:[^\s@'\"<>{}$]+@",
}
MAX_FILE = 100 * 1024 * 1024  # GitHub rejects bigger files

GITIGNORES = {
    "python": "__pycache__/\n*.py[cod]\n.venv/\nvenv/\n.env\n*.session\n*.log\n",
    "node": "node_modules/\ndist/\n.env\n*.log\n",
    "web": "node_modules/\ndist/\n.cache/\n.env\n.DS_Store\n",
    "general": ".env\n*.log\n*.tmp\n.DS_Store\nThumbs.db\n",
}


class Cancel(Exception):
    """User backed out of the current action."""


def load_settings():
    data = dict(DEFAULTS)
    try:
        saved = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        data.update({k: v for k, v in saved.items()
                     if k in DEFAULTS and type(v) is type(DEFAULTS[k])})
    except (OSError, ValueError, AttributeError):
        pass
    return data


SETTINGS = load_settings()


def save_settings():
    try:
        CONFIG_FILE.write_text(json.dumps(SETTINGS, indent=2), encoding="utf-8")
    except OSError as e:
        err(f"Could not save settings: {e}")


def log_action(text):
    try:
        stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
        with LOG_FILE.open("a", encoding="utf-8") as f:
            f.write(f"{stamp}  {text}\n")
    except OSError:
        pass


# ------------------------------ COLORS ------------------------------

THEMES = {
    "neon":   [(0, 255, 255), (130, 120, 255), (255, 60, 200)],
    "sunset": [(255, 200, 60), (255, 110, 80), (200, 60, 180)],
    "matrix": [(180, 255, 120), (40, 220, 100), (0, 150, 110)],
    "ocean":  [(120, 240, 220), (40, 160, 255), (90, 90, 230)],
}
CODES = {"bold": "1", "dim": "2", "red": "91", "green": "92",
         "yellow": "93", "blue": "94", "magenta": "95", "cyan": "96",
         "white": "97"}


def _enable_colors():
    if os.environ.get("NO_COLOR") or "--no-color" in sys.argv:
        return False
    if not sys.stdout.isatty():
        return False
    if os.name == "nt":
        os.system("")  # turns on ANSI processing in Windows 10+
    return True


COLOR = _enable_colors()
TRUECOLOR = os.environ.get("COLORTERM", "").lower() in ("truecolor", "24bit") \
    or "com.termux" in os.environ.get("PREFIX", "")


def paint(text, *styles):
    if not COLOR:
        return str(text)
    seq = ";".join(CODES[s] for s in styles)
    return f"\033[{seq}m{text}\033[0m"


def gradient(text):
    if not COLOR:
        return text
    stops = THEMES.get(SETTINGS["theme"], THEMES["neon"])
    out = []
    span = max(len(text) - 1, 1)
    for i, ch in enumerate(text):
        pos = i / span * (len(stops) - 1)
        a = min(int(pos), len(stops) - 2)
        t = pos - a
        r, g, b = (round(x + (y - x) * t) for x, y in zip(stops[a], stops[a + 1]))
        if TRUECOLOR:
            out.append(f"\033[38;2;{r};{g};{b}m{ch}")
        else:  # 256-color fallback
            idx = 16 + 36 * round(r / 51) + 6 * round(g / 51) + round(b / 51)
            out.append(f"\033[38;5;{idx}m{ch}")
    return "".join(out) + "\033[0m"


def fancy(text):
    """Unicode bold sans-serif letters for headings."""
    if not SETTINGS["fancy_text"]:
        return text
    out = []
    for ch in text:
        if "A" <= ch <= "Z":
            ch = chr(0x1D5D4 + ord(ch) - ord("A"))
        elif "a" <= ch <= "z":
            ch = chr(0x1D5EE + ord(ch) - ord("a"))
        elif "0" <= ch <= "9":
            ch = chr(0x1D7EC + ord(ch) - ord("0"))
        out.append(ch)
    return "".join(out)


def width():
    return max(36, min(shutil.get_terminal_size((60, 20)).columns, 64))


SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"


def animated():
    return COLOR and SETTINGS["animations"] and "--no-anim" not in sys.argv


@contextlib.contextmanager
def spinner(label):
    """Spin while the block runs. Appears only if it takes a moment."""
    if not animated():
        yield
        return
    done = threading.Event()

    def spin():
        if done.wait(0.12):
            return
        for i, frame in enumerate(itertools.cycle(SPINNER)):
            dots = "." * (i // 4 % 4)
            text = f"{label}{dots}"[:width() - 4]
            print(f"\r{gradient(frame)} {paint(text, 'cyan')}\033[K",
                  end="", flush=True)
            if done.wait(0.08):
                break
        print("\r\033[K", end="", flush=True)

    thread = threading.Thread(target=spin, daemon=True)
    thread.start()
    try:
        yield
    finally:
        done.set()
        thread.join()


def mark(frames, final, msg, color):
    """Short animation that settles on a final symbol."""
    if animated():
        for frame in frames:
            print(f"\r{paint(frame, color)}", end="", flush=True)
            time.sleep(0.05)
        print("\r\033[K", end="")
    print(paint(f"{final} {msg}", color, "bold"))


def clean(text):
    """Strip control characters from text that came from GitHub."""
    return re.sub(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]", "", str(text))


def ok(msg):
    mark("·∘○◎◉", "✓", msg, "green")


def err(msg):
    mark("×+×+", "✗", msg, "red")


def warn(msg):
    mark("△▲△", "▲", msg, "yellow")


def info(msg):
    print(paint(f"» {msg}", "cyan"))


def rule():
    print(gradient("─" * width()))


def heading(title):
    print()
    print(gradient("▌ " + fancy(title)))
    rule()


def clear():
    if sys.stdout.isatty():
        os.system("cls" if os.name == "nt" else "clear")


def banner(intro=False):
    w = width()
    lines = ["╔" + "═" * (w - 2) + "╗"]
    for text in ("◆ " + APP + " ◆", f"version {VERSION}  •  git + GitHub CLI"):
        lines.append("║" + text.center(w - 2)[:w - 2] + "║")
    lines.append("╚" + "═" * (w - 2) + "╝")
    if intro and animated():
        print("\n" * len(lines), end="")
        for col in list(range(2, w, 3)) + [w]:
            print(f"\033[{len(lines)}A", end="")
            for line in lines:
                print(gradient_part(line, col) + "\033[K")
            time.sleep(0.02)
        for i in range(21):
            bar = "▰" * i + "▱" * (20 - i)
            print(f"\r {gradient(bar)} {i * 5:>3}%", end="", flush=True)
            time.sleep(0.015)
        print("\r\033[K", end="")
        return
    for line in lines:
        print(gradient(line))


def gradient_part(line, col):
    """Reveal the first col characters of a line."""
    return gradient(line[:col] + " " * (len(line) - col))


# ------------------------------ INPUT ------------------------------

def ask(question, default=""):
    hint = paint(f" [{default}]", "dim") if default else ""
    answer = input(paint("➤ ", "magenta", "bold") + question + hint + ": ").strip()
    return answer or default


def require(question, default=""):
    answer = ask(question, default)
    if not answer:
        raise Cancel
    return answer


def ask_yes_no(question, default=False):
    answer = ask(f"{question} ({'Y/n' if default else 'y/N'})").lower()
    return default if not answer else answer in ("y", "yes")


def pause():
    input(paint("\n↵ Press Enter to continue...", "dim"))


def choose(title, options, back="Back"):
    """Numbered menu. options = [(label, value), ...]. Returns value or None."""
    print("\n" + paint(title, "white", "bold"))
    for i, (label, _) in enumerate(options, 1):
        print(f"  {paint(f'{i:>2}', 'cyan', 'bold')}  {label}")
    print(f"  {paint(' 0', 'red', 'bold')}  {back}")
    while True:
        raw = ask("Select")
        if raw in ("", "0"):
            return None
        if raw.isdigit() and 1 <= int(raw) <= len(options):
            return options[int(raw) - 1][1]
        err("Invalid option.")


# ------------------------------ COMMANDS ------------------------------

def command_exists(name):
    return shutil.which(name) is not None


def describe(cmd):
    words = [w for w in cmd if not w.startswith("-") and "=" not in w]
    verbs = {"clone": "Cloning", "create": "Creating", "delete": "Deleting",
             "list": "Loading", "view": "Loading", "api": "Talking to GitHub",
             "add": "Staging files", "diff": "Comparing", "commit": "Committing",
             "status": "Checking login", "search": "Searching", "rm": "Removing"}
    return next((verbs[w] for w in words[1:4] if w in verbs), "Working")


def execute(cmd, cwd=None, check=True, capture=True, timeout=600, stdin=None):
    wait = spinner(describe(cmd)) if capture else contextlib.nullcontext()
    try:
        with wait:
            return subprocess.run(
            cmd, cwd=str(cwd) if cwd else None, text=True,
            encoding="utf-8", errors="replace",
            capture_output=capture, check=check,
            timeout=timeout if capture else None, input=stdin,
        )
    except subprocess.TimeoutExpired:
        raise RuntimeError("Operation timed out. Check your internet connection.")
    except FileNotFoundError:
        raise RuntimeError(f"Required command not found: {cmd[0]}")
    except subprocess.CalledProcessError as e:
        message = (e.stderr or e.stdout or "").strip()
        raise RuntimeError(message or f"Command failed: {' '.join(cmd[:3])}")


def gh_json(args):
    out = execute(["gh"] + args).stdout
    try:
        return json.loads(out)
    except ValueError:
        raise RuntimeError("Unexpected response from GitHub CLI.")


def git(workspace, *args, **kw):
    # Let gh supply credentials for HTTPS push without changing global config.
    helper = ["-c", "credential.helper=", "-c",
              "credential.helper=!gh auth git-credential",
              "-c", "core.quotepath=false"]
    return execute(["git"] + helper + list(args), cwd=workspace, **kw)


# ------------------------------ SETUP ------------------------------

def install_dependencies():
    missing = [n for n in ("git", "gh") if not command_exists(n)]
    if not missing:
        return True
    warn("Missing dependencies: " + ", ".join(missing))

    sudo = [] if not hasattr(os, "geteuid") or os.geteuid() == 0 else ["sudo"]
    system = platform.system().lower()
    commands = []
    if "com.termux" in os.environ.get("PREFIX", ""):
        commands = [["pkg", "install", "-y"] + missing]
    elif system == "windows" and command_exists("winget"):
        ids = {"git": "Git.Git", "gh": "GitHub.cli"}
        commands = [["winget", "install", "--id", ids[n], "--exact",
                     "--accept-package-agreements",
                     "--accept-source-agreements"] for n in missing]
    elif system == "windows" and command_exists("choco"):
        commands = [["choco", "install", "-y"] + missing]
    elif command_exists("brew"):
        commands = [["brew", "install"] + missing]
    else:
        for tool, args in (("apt-get", ["install", "-y"]),
                           ("dnf", ["install", "-y"]),
                           ("pacman", ["-S", "--noconfirm"]),
                           ("zypper", ["--non-interactive", "install"])):
            if command_exists(tool):
                names = ["github-cli" if tool == "pacman" and n == "gh" else n
                         for n in missing]
                commands = [sudo + [tool] + args + names]
                break

    manual = "Git: https://git-scm.com/  •  GitHub CLI: https://cli.github.com/"
    if not commands or not ask_yes_no("Install them now?"):
        info(manual)
        return False
    try:
        for cmd in commands:
            execute(cmd, capture=False)
    except RuntimeError as e:
        err(f"Installation failed: {e}")
        info(manual)
        return False

    still = [n for n in ("git", "gh") if not command_exists(n)]
    if still:
        warn("Still missing: " + ", ".join(still) + ". Restart the terminal.")
        return False
    ok("Dependencies installed.")
    return True


# ------------------------------ AUTH ------------------------------

def get_username():
    return execute(["gh", "api", "user", "--jq", ".login"]).stdout.strip()


def login():
    if execute(["gh", "auth", "status"], check=False).returncode == 0:
        try:
            return get_username()
        except RuntimeError as e:
            warn(str(e))
    info("GitHub login required. A browser/device-code flow will start.")
    info("Pick: GitHub.com → HTTPS → Login with a web browser.")
    try:
        execute(["gh", "auth", "login"], capture=False)
        return get_username()
    except RuntimeError as e:
        err(f"Login failed: {e}")
        return None


# ------------------------------ PICKERS ------------------------------

NAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,100}$")


def valid_name(name):
    return bool(NAME_RE.match(name)) and name not in (".", "..")


def fetch_repos(user, limit=200):
    return gh_json(["repo", "list", user, "--limit", str(limit), "--json",
                    "name,visibility,description,stargazerCount,"
                    "isArchived,isFork,primaryLanguage"])


def show_repos(repos):
    for i, r in enumerate(repos, 1):
        vis = r.get("visibility", "").upper()
        badge = paint("● public", "green") if vis == "PUBLIC" \
            else paint("● private", "yellow")
        lang = (r.get("primaryLanguage") or {}).get("name", "")
        tags = paint(" [archived]", "red") if r.get("isArchived") else ""
        tags += paint(" [fork]", "blue") if r.get("isFork") else ""
        print(f"{paint(f'{i:>3}', 'cyan', 'bold')}  "
              f"{paint(r['name'], 'white', 'bold')}{tags}")
        print(f"     {badge}  ★ {r.get('stargazerCount', 0)}  "
              f"{paint(lang, 'magenta')}")
        if r.get("description"):
            print(paint(f"     {clean(r['description'])[:width() - 6]}", "dim"))


def repo_exists(full):
    return execute(["gh", "repo", "view", full, "--json", "name"],
                   check=False).returncode == 0


def pick_repo(user):
    """Return 'owner/name'. Accepts a list number, a name, or owner/name."""
    info("Type a name or owner/name, 'l' to list, '?text' to filter.")
    listed = []
    while True:
        value = require("Repository (Enter = back)")
        if value == "l" or value.startswith("?"):
            term = value[1:].lower() if value.startswith("?") else ""
            listed = [r for r in fetch_repos(user) if term in r["name"].lower()]
            show_repos(listed) if listed else warn("No matches.")
            continue
        if value.isdigit() and 1 <= int(value) <= len(listed):
            return f"{user}/{listed[int(value) - 1]['name']}"
        full = value if "/" in value else f"{user}/{value}"
        parts = full.split("/")
        if len(parts) != 2 or not all(valid_name(p) for p in parts):
            err("Invalid repository name.")
        elif not repo_exists(full):
            err("Repository not found or inaccessible.")
        else:
            return full


def directory_path(question="Source folder"):
    raw = require(question + " (. = current folder)", ".").strip("'\"")
    try:
        path = Path(raw).expanduser().resolve(strict=True)
    except (OSError, RuntimeError):
        err("Folder does not exist.")
        raise Cancel
    if not path.is_dir():
        err("That is not a folder.")
        raise Cancel
    if path == Path(path.anchor) or path == Path.home().resolve():
        err("Refusing to upload your whole home or root folder.")
        raise Cancel
    return path


# ------------------------------ FILE ENGINE ------------------------------

def collect_files(source, roots=None):
    """Relative file paths under source; symlinks, .git and junk skipped."""
    found, skipped_links = set(), 0
    skip_junk = SETTINGS["skip_junk"]
    for start in roots or [source]:
        if start.is_file():
            found.add(start.relative_to(source))
            continue
        for root, dirs, files in os.walk(start, followlinks=False):
            keep = []
            for d in dirs:
                if d == ".git" or (skip_junk and d in JUNK_DIRS):
                    continue
                if (Path(root) / d).is_symlink():
                    skipped_links += 1
                    continue
                keep.append(d)
            dirs[:] = keep
            for name in files:
                item = Path(root) / name
                if name == ".git" or (skip_junk and name in JUNK_FILES):
                    continue
                if item.is_symlink() or not item.is_file():
                    skipped_links += 1
                    continue
                found.add(item.relative_to(source))
    if skipped_links:
        warn(f"Skipped {skipped_links} symlink/special item(s).")
    return sorted(found)


def select_paths(source):
    print()
    info("Paths relative to the source folder, separated by commas.")
    print(paint("   Example: index.html, assets, src/app.py", "dim"))
    entries = sorted(p.name + ("/" if p.is_dir() else "")
                     for p in source.iterdir() if p.name != ".git")
    print(paint("   Here: " + ", ".join(entries[:30]), "dim"))
    roots = []
    for value in require("Paths").split(","):
        value = value.strip().strip("'\"")
        if not value:
            continue
        rel = Path(value)
        item = source / rel
        inside = (not rel.is_absolute() and ".." not in rel.parts
                  and ".git" not in rel.parts and item.exists()
                  and item.resolve() == item)  # no symlink on the way
        if not inside:
            err(f"Invalid or missing path: {value}")
            raise Cancel
        roots.append(item)
    if not roots:
        raise Cancel
    return roots


def find_secrets(source, files):
    hits = {}
    for rel in files:
        name = rel.name.lower()
        example = name.endswith((".example", ".sample", ".template"))
        if not example and (name in SECRET_NAMES or name.startswith(".env.")
                            or name.endswith(SECRET_SUFFIXES)):
            hits[rel] = "sensitive file name"
            continue
        path = source / rel
        try:
            if path.stat().st_size > 1024 * 1024:
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for label, pattern in SECRET_PATTERNS.items():
            if re.search(pattern, text):
                hits[rel] = label
                break
    return hits


def screen_files(source, files):
    """Filter oversized and secret files. Returns (upload, protected)."""
    protected = set()
    big = [f for f in files if (source / f).stat().st_size > MAX_FILE]
    for f in big:
        warn(f"Over 100 MB, skipped: {f}")
    protected.update(big)
    secrets = find_secrets(source, [f for f in files if f not in protected])
    if secrets:
        print()
        warn("Possible secrets found:")
        for rel, why in secrets.items():
            print(f"   {paint(str(rel), 'red', 'bold')}  ({why})")
        if ask_yes_no("Leave these files out? (recommended)", True):
            protected.update(secrets)
        elif require("Type UPLOAD SECRETS to include them") != "UPLOAD SECRETS":
            raise Cancel
    return [f for f in files if f not in protected], protected


def clear_way(workspace, rel):
    """Remove symlinks/type conflicts so a copy can never leave the workspace."""
    current = workspace
    for part in rel.parts[:-1]:
        current = current / part
        if current.is_symlink() or current.is_file():
            current.unlink()
    target = workspace / rel
    if target.is_symlink():
        target.unlink()
    elif target.is_dir():
        shutil.rmtree(target)


def copy_files(source, workspace, files):
    total = len(files)
    for n, rel in enumerate(files, 1):
        clear_way(workspace, rel)
        target = workspace / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source / rel, target)
        if COLOR and (n == total or n % 10 == 0):
            done = int(n / total * 24)
            bar = "█" * done + "░" * (24 - done)
            print(f"\r{gradient(bar)} {n}/{total}", end="", flush=True)
    if COLOR and total:
        print()
    else:
        print(f"Copied {total} file(s).")


def wipe_workspace(workspace, protected):
    """Delete everything except .git and protected (locally excluded) files."""
    for root, dirs, files in os.walk(workspace, topdown=False):
        here = Path(root)
        rel_root = here.relative_to(workspace)
        if ".git" in rel_root.parts:
            continue
        links = [d for d in dirs if (here / d).is_symlink()]
        for name in files + links:
            rel = rel_root / name
            if name != ".git" and rel not in protected:
                (here / name).unlink()
        for d in dirs:
            path = here / d
            if d != ".git" and path.is_dir() and not path.is_symlink() \
                    and not any(path.iterdir()):
                path.rmdir()


def apply_files(source, workspace):
    """Ask for an upload mode and copy files into the workspace."""
    mode = choose("Upload mode", [
        ("Add + update   (keeps other remote files)  " + paint("safe", "green"), "merge"),
        ("Selected files/folders only", "select"),
        ("Exact sync     (remote becomes a mirror)   " + paint("deletes", "red"), "exact"),
    ], back="Cancel")
    if mode is None:
        raise Cancel
    roots = select_paths(source) if mode == "select" else None
    files, protected = screen_files(source, collect_files(source, roots))
    if not files:
        err("No files to upload.")
        raise Cancel
    if mode == "exact":
        warn("Remote files that are not in your folder will be deleted.")
        info("Git history is kept, so you can undo later.")
        if not ask_yes_no("Continue with exact sync?"):
            raise Cancel
        wipe_workspace(workspace, protected)
    copy_files(source, workspace, files)


# ------------------------------ GIT FLOW ------------------------------

def set_identity(workspace, user):
    git(workspace, "config", "user.name", user)
    git(workspace, "config", "user.email", f"{user}@users.noreply.github.com")


def clone(full, temp, *extra):
    workspace = Path(temp) / "repository"
    info(f"Cloning {full} ...")
    cmd = ["gh", "repo", "clone", full, str(workspace)]
    if extra:
        cmd += ["--"] + list(extra)
    execute(cmd)
    return workspace


def current_branch(workspace):
    return git(workspace, "branch", "--show-current").stdout.strip() or "main"


def preview(workspace):
    """Stage everything and show a colored summary. False if nothing changed."""
    git(workspace, "add", "-A")
    raw = git(workspace, "diff", "--cached", "--name-status",
              "--no-renames").stdout.splitlines()
    if not raw:
        return False
    style = {"A": ("+", "green"), "M": ("~", "yellow"), "D": ("-", "red")}
    counts = {"A": 0, "M": 0, "D": 0}
    heading("Changes")
    for i, line in enumerate(raw):
        status, path = line.split("\t", 1)
        key = status[0] if status[0] in style else "M"
        counts[key] += 1
        if i < 60:
            symbol, color = style[key]
            print(paint(f"  {symbol} {path}", color))
    if len(raw) > 60:
        print(paint(f"  ... and {len(raw) - 60} more", "dim"))
    print(f"\n  {paint(str(counts['A']) + ' added', 'green')}  "
          f"{paint(str(counts['M']) + ' modified', 'yellow')}  "
          f"{paint(str(counts['D']) + ' deleted', 'red')}")
    return True


def push(workspace, branch):
    info("Uploading to GitHub ...")
    try:
        git(workspace, "push", "-u", "origin", f"HEAD:refs/heads/{branch}",
            capture=False)
    except RuntimeError:
        raise RuntimeError("Push failed. See the git message above; the branch "
                           "may be protected or have newer commits.")


def commit_and_push(workspace, full, branch):
    message = ask("Commit message", SETTINGS["commit_message"])
    if not ask_yes_no(f"Commit and upload to '{branch}'?"):
        raise Cancel
    git(workspace, "commit", "-m", message)
    push(workspace, branch)
    ok("Repository updated.")
    print(paint(f"  https://github.com/{full}/tree/{branch}", "blue", "bold"))
    log_action(f"PUSH {full}@{branch}: {message}")


def update_repository(user):
    heading("Update repository")
    full = pick_repo(user)
    source = directory_path()
    with tempfile.TemporaryDirectory(prefix="gh_manager_") as temp:
        workspace = clone(full, temp)
        branch = require("Branch (new name creates it)", current_branch(workspace))
        if git(workspace, "check-ref-format", "--branch", branch,
               check=False).returncode != 0:
            err("Invalid branch name.")
            raise Cancel
        if branch != current_branch(workspace):
            if git(workspace, "checkout", branch, check=False).returncode != 0:
                git(workspace, "checkout", "-b", branch)
                info(f"New branch: {branch}")
        set_identity(workspace, user)
        apply_files(source, workspace)
        if not preview(workspace):
            ok("No changes. Repository is already up to date.")
            return
        commit_and_push(workspace, full, branch)


def add_starter_files(workspace, user, name):
    if not (workspace / "README.md").exists() and \
            ask_yes_no("Add a README.md?", True):
        (workspace / "README.md").write_text(
            f"# {name}\n\n## Setup\n\n## Usage\n", encoding="utf-8")
    if not (workspace / ".gitignore").exists():
        kind = choose("Add a .gitignore?",
                      [(k.title(), k) for k in GITIGNORES], back="No")
        if kind:
            (workspace / ".gitignore").write_text(GITIGNORES[kind],
                                                  encoding="utf-8")
    if not (workspace / "LICENSE").exists():
        key = choose("Add a license?", [
            ("MIT", "mit"), ("Apache 2.0", "apache-2.0"),
            ("GPL 3.0", "gpl-3.0")], back="No")
        if key:
            try:
                body = execute(["gh", "api", f"licenses/{key}",
                                "--jq", ".body"]).stdout
                body = body.replace("[year]", str(datetime.date.today().year))
                body = body.replace("[fullname]", user)
                (workspace / "LICENSE").write_text(body, encoding="utf-8")
            except RuntimeError as e:
                warn(f"License skipped: {e}")


def create_repository(user):
    heading("Create repository")
    name = require("New repository name")
    if not valid_name(name):
        err("Use letters, digits, '.', '_' or '-' only.")
        return
    full = f"{user}/{name}"
    if repo_exists(full):
        err("Repository already exists.")
        return
    source = directory_path()
    description = ask("Description (optional)")
    default = SETTINGS["default_visibility"]
    visibility = choose("Visibility", [("Private", "private"), ("Public", "public")],
                        back=f"Use default ({default})") or default

    # Everything is prepared locally first: cancelling leaves nothing on GitHub.
    with tempfile.TemporaryDirectory(prefix="gh_manager_") as temp:
        workspace = Path(temp) / "repository"
        workspace.mkdir()
        git(workspace, "init")
        git(workspace, "symbolic-ref", "HEAD", "refs/heads/main")
        git(workspace, "remote", "add", "origin",
            f"https://github.com/{full}.git")
        set_identity(workspace, user)

        files, _ = screen_files(source, collect_files(source))
        copy_files(source, workspace, files)
        add_starter_files(workspace, user, name)
        starters = [n for n in ("README.md", ".gitignore", "LICENSE")
                    if (workspace / n).exists() and not os.path.lexists(source / n)]
        if not preview(workspace):
            err("Nothing to upload. Add a file or a README.")
            return
        message = ask("Commit message", "Initial commit")
        print(f"\n  {paint(full, 'white', 'bold')}  ({visibility})")
        if not ask_yes_no("Create and upload?"):
            raise Cancel
        git(workspace, "commit", "-m", message)
        # Keep generated files locally too, so Exact sync won't delete them.
        for n in starters:
            shutil.copy2(workspace / n, source / n)
            info(f"Also saved {n} to your folder.")

        cmd = ["gh", "repo", "create", full, f"--{visibility}"]
        if description:
            cmd += ["--description", description]
        execute(cmd)
        log_action(f"CREATE {full} ({visibility})")
        ok("Repository created.")
        try:
            push(workspace, "main")
        except RuntimeError:
            warn("The repository exists but is empty. Retry with 'Update'.")
            raise
        ok("Upload complete.")
        print(paint(f"  https://github.com/{full}", "blue", "bold"))


# ------------------------------ REMOTE TOOLS ------------------------------

def show_history(full):
    commits = gh_json(["api", f"repos/{full}/commits?per_page=15"])
    for c in commits:
        meta = c["commit"]
        title = clean(meta["message"]).splitlines()[0][:width() - 12]
        print(f"{paint(c['sha'][:7], 'yellow')}  {title}")
        print(paint(f"         {meta['author']['name']} • "
                    f"{meta['author']['date'][:10]}", "dim"))


def undo_last_commit(user, full):
    with tempfile.TemporaryDirectory(prefix="gh_manager_") as temp:
        workspace = clone(full, temp)
        set_identity(workspace, user)
        last = git(workspace, "log", "-1", "--format=%h %s").stdout.strip()
        count = git(workspace, "rev-list", "--count", "HEAD").stdout.strip()
        parents = git(workspace, "log", "-1", "--format=%P").stdout.split()
        if count == "1" or len(parents) > 1:
            err("Cannot auto-undo the first commit or a merge commit.")
            return
        info(f"Last commit: {last}")
        warn("A new 'revert' commit will undo it. History is not erased.")
        if not ask_yes_no("Undo this commit?"):
            raise Cancel
        git(workspace, "revert", "--no-edit", "HEAD")
        push(workspace, current_branch(workspace))
        ok("Commit reverted.")
        log_action(f"REVERT {full}: {last}")


def delete_files(user, full):
    with tempfile.TemporaryDirectory(prefix="gh_manager_") as temp:
        workspace = clone(full, temp)
        set_identity(workspace, user)
        tracked = [p for p in git(workspace, "ls-files", "-z").stdout.split("\0") if p]
        term = ask("Filter by text (optional)").lower()
        shown = [p for p in tracked if term in p.lower()][:100]
        if not shown:
            warn("No files found.")
            return
        for i, p in enumerate(shown, 1):
            print(f"{paint(f'{i:>3}', 'cyan', 'bold')}  {p}")
        picks = set()
        for token in require("Numbers to delete (e.g. 1,3,5-8)").split(","):
            match = re.fullmatch(r"\s*(\d+)(?:\s*-\s*(\d+))?\s*", token)
            if not match:
                err("Invalid selection.")
                raise Cancel
            a, b = int(match[1]), int(match[2] or match[1])
            if not 1 <= a <= b <= len(shown):
                err("Number out of range.")
                raise Cancel
            picks.update(shown[a - 1:b])
        git(workspace, "--literal-pathspecs", "rm", "-q", "--", *sorted(picks))
        if preview(workspace):
            commit_and_push(workspace, full, current_branch(workspace))


def save_zip(full, target):
    with target.open("wb") as f, spinner(f"Downloading {full}"):
        done = subprocess.run(["gh", "api", f"repos/{full}/zipball"],
                              stdout=f, stderr=subprocess.PIPE)
    if done.returncode != 0:
        target.unlink()
        raise RuntimeError(done.stderr.decode(errors="replace").strip()
                           or "Download failed.")


def download_repository(full):
    kind = choose("Download as", [("Git clone (with history)", "clone"),
                                  ("ZIP of latest files", "zip")])
    if not kind:
        return
    parent = Path(ask("Save into folder", ".").strip("'\"")).expanduser()
    parent.mkdir(parents=True, exist_ok=True)
    name = full.split("/")[1]
    target = parent / (name if kind == "clone" else f"{name}.zip")
    if target.exists():
        err(f"Already exists: {target}")
        return
    if kind == "clone":
        execute(["gh", "repo", "clone", full, str(target)], capture=False)
    else:
        save_zip(full, target)
    ok(f"Saved to {target.resolve()}")
    log_action(f"DOWNLOAD {full} -> {target}")


def repository_information(full):
    d = gh_json(["repo", "view", full, "--json",
                 "nameWithOwner,url,visibility,description,defaultBranchRef,"
                 "stargazerCount,forkCount,diskUsage,isArchived,pushedAt,"
                 "primaryLanguage,repositoryTopics,licenseInfo"])
    rows = [
        ("Name", d.get("nameWithOwner")),
        ("URL", d.get("url")),
        ("Visibility", d.get("visibility")),
        ("Description", d.get("description") or "—"),
        ("Branch", (d.get("defaultBranchRef") or {}).get("name") or "—"),
        ("Language", (d.get("primaryLanguage") or {}).get("name") or "—"),
        ("License", (d.get("licenseInfo") or {}).get("name") or "—"),
        ("Topics", ", ".join(t["name"] for t in d.get("repositoryTopics") or []) or "—"),
        ("Stars / Forks", f"★ {d.get('stargazerCount')}  ⑂ {d.get('forkCount')}"),
        ("Size", f"{(d.get('diskUsage') or 0) / 1024:.1f} MB"),
        ("Last push", (d.get("pushedAt") or "—")[:10]),
        ("Archived", "yes" if d.get("isArchived") else "no"),
    ]
    for key, value in rows:
        print(f"{paint(f'{key:<14}', 'cyan', 'bold')}{clean(value)}")


def repo_settings(full):
    """Returns the new full name if renamed."""
    while True:
        heading(f"Settings: {full.split('/')[1]}")
        action = choose("Change", [
            ("Description", "desc"), ("Visibility", "vis"), ("Add topics", "topics"),
            ("Rename", "rename"), ("Archive / unarchive", "archive")])
        if action is None:
            return full
        try:
            if action == "desc":
                execute(["gh", "repo", "edit", full, "--description",
                         require("New description")])
            elif action == "vis":
                value = choose("Visibility", [("Private", "private"),
                                              ("Public", "public")])
                if not value:
                    continue
                if value == "public":
                    warn("Everyone will see the code AND its history.")
                if not ask_yes_no(f"Make {full} {value}?"):
                    continue
                execute(["gh", "repo", "edit", full, "--visibility", value,
                         "--accept-visibility-change-consequences"])
            elif action == "topics":
                topics = [t.strip().lower() for t in
                          require("Topics (comma separated)").split(",") if t.strip()]
                execute(["gh", "repo", "edit", full]
                        + [f"--add-topic={t}" for t in topics])
            elif action == "rename":
                new = require("New name")
                if not valid_name(new):
                    err("Invalid name.")
                    continue
                if not ask_yes_no(f"Rename to {new}?"):
                    continue
                execute(["gh", "repo", "rename", new, "-R", full, "--yes"])
                full = f"{full.split('/')[0]}/{new}"
            else:
                archived = gh_json(["repo", "view", full, "--json",
                                    "isArchived"])["isArchived"]
                verb = "unarchive" if archived else "archive"
                if not ask_yes_no(f"{verb.title()} {full}?"):
                    continue
                execute(["gh", "repo", verb, full, "--yes"])
            ok("Saved.")
            log_action(f"SETTINGS {action} {full}")
        except Cancel:
            info("Cancelled.")
        except RuntimeError as e:
            err(str(e))


def releases_and_issues(full):
    action = choose("Releases & issues", [
        ("List releases", "rl"), ("Create release", "rc"),
        ("List open issues", "il"), ("Create issue", "ic")])
    if action in ("rl", "il"):
        kind = "release" if action == "rl" else "issue"
        out = execute(["gh", kind, "list", "-R", full]).stdout.strip()
        print(out or paint("Nothing yet.", "dim"))
    elif action == "rc":
        tag = require("Tag (e.g. v1.0.0)")
        title = ask("Title", tag)
        notes = ask("Notes", "Release " + tag)
        asset = ask("File to attach (optional)").strip("'\"")
        cmd = ["gh", "release", "create", tag, "-R", full,
               "--title", title, "--notes", notes]
        if asset:
            path = Path(asset).expanduser()
            if not path.is_file():
                err("Attachment not found.")
                return
            cmd.append(str(path))
        if ask_yes_no(f"Publish release {tag}?"):
            execute(cmd, capture=False)
            log_action(f"RELEASE {full} {tag}")
    elif action == "ic":
        title = require("Issue title")
        body = ask("Details (optional)")
        execute(["gh", "issue", "create", "-R", full, "--title", title,
                 "--body", body], capture=False)
        log_action(f"ISSUE {full}: {title}")


def delete_repository(user):
    heading("Delete repository")
    full = pick_repo(user)
    name = full.split("/")[1]
    print()
    err("DANGER: PERMANENT DELETION")
    print(paint(f"  {full}: code, history, issues and releases.", "red"))
    if ask_yes_no("Download a ZIP backup first?", True):
        download_repository(full)
    if ask(f"Type DELETE {name} to confirm") != f"DELETE {name}":
        info("Deletion cancelled.")
        return
    try:
        execute(["gh", "repo", "delete", full, "--yes"])
    except RuntimeError as e:
        err(str(e))
        if "delete_repo" in str(e) and ask_yes_no("Grant delete permission now?"):
            execute(["gh", "auth", "refresh", "-h", "github.com",
                     "-s", "delete_repo"], capture=False)
            info("Permission updated. Run Delete again.")
        return
    ok("Repository deleted.")
    log_action(f"DELETE {full}")


# ------------------------------ EXTRA TOOLS ------------------------------

def quote(value):
    return urllib.parse.quote(value, safe="/")


def show_output(cmd, empty="Nothing yet."):
    out = execute(cmd).stdout.strip()
    print(clean(out) if out else paint(empty, "dim"))


def number(question):
    value = require(question)
    if not value.isdigit():
        err("Enter a number.")
        raise Cancel
    return value


def manage_branches(full):
    default = (gh_json(["repo", "view", full, "--json", "defaultBranchRef"])
               ["defaultBranchRef"] or {}).get("name")
    if not default:
        warn("Repository is empty.")
        return
    names = [b["name"] for b in
             gh_json(["api", f"repos/{full}/branches?per_page=100"])]
    for n in names:
        print(f"  {paint('◆', 'green') if n == default else '◇'} {clean(n)}")
    action = choose("Branches", [("Create", "new"), ("Delete", "del"),
                                 ("Set as default", "def")])
    if not action:
        return
    name = require("Branch name")
    if action == "new":
        sha = execute(["gh", "api", f"repos/{full}/git/ref/heads/{quote(default)}",
                       "--jq", ".object.sha"]).stdout.strip()
        execute(["gh", "api", f"repos/{full}/git/refs", "-f",
                 f"ref=refs/heads/{name}", "-f", f"sha={sha}"])
    elif name not in names:
        err("No such branch.")
        return
    elif action == "def":
        execute(["gh", "repo", "edit", full, "--default-branch", name])
    else:
        if name == default:
            err("Cannot delete the default branch.")
            return
        warn("Commits only on this branch will be lost.")
        if ask(f"Type {name} to confirm") != name:
            raise Cancel
        execute(["gh", "api", "-X", "DELETE",
                 f"repos/{full}/git/refs/heads/{quote(name)}"])
    ok("Done.")
    log_action(f"BRANCH {action} {full}: {name}")


def pull_requests(full):
    action = choose("Pull requests", [("List open", "list"), ("Create", "new"),
                                      ("Merge", "merge"), ("Close", "close")])
    if action == "list":
        show_output(["gh", "pr", "list", "-R", full])
    elif action == "new":
        head = require("From branch")
        base = require("Into branch", "main")
        title = require("Title")
        body = ask("Description (optional)")
        execute(["gh", "pr", "create", "-R", full, "--head", head, "--base", base,
                 "--title", title, "--body", body], capture=False)
        log_action(f"PR create {full}: {title}")
    elif action:
        show_output(["gh", "pr", "list", "-R", full])
        pr = number("Pull request number")
        if action == "merge":
            how = choose("Merge method", [("Merge commit", "--merge"),
                                          ("Squash", "--squash"),
                                          ("Rebase", "--rebase")])
            if not how or not ask_yes_no(f"Merge #{pr}?"):
                raise Cancel
            execute(["gh", "pr", "merge", pr, "-R", full, how], capture=False)
        else:
            if not ask_yes_no(f"Close #{pr}?"):
                raise Cancel
            execute(["gh", "pr", "close", pr, "-R", full], capture=False)
        log_action(f"PR {action} {full} #{pr}")


def github_actions(full):
    action = choose("GitHub Actions", [("Recent runs", "runs"),
                                       ("Start a workflow", "start"),
                                       ("Show failed log", "log")])
    if action == "runs":
        show_output(["gh", "run", "list", "-R", full, "--limit", "10"])
    elif action == "start":
        show_output(["gh", "workflow", "list", "-R", full], "No workflows.")
        name = require("Workflow name or ID")
        execute(["gh", "workflow", "run", name, "-R", full], capture=False)
        log_action(f"WORKFLOW {full}: {name}")
    elif action == "log":
        show_output(["gh", "run", "list", "-R", full, "--limit", "10"])
        run_id = number("Run ID")
        out = execute(["gh", "run", "view", run_id, "-R", full,
                       "--log-failed"]).stdout
        print(clean("\n".join(out.splitlines()[-40:])) or "No failed steps.")


def actions_secrets(full):
    action = choose("Actions secrets (encrypted on GitHub)", [
        ("List names", "list"), ("Add / update one", "set"),
        ("Import a .env file", "env"), ("Delete", "del")])
    if action == "list":
        show_output(["gh", "secret", "list", "-R", full], "No secrets.")
        return
    if action == "set":
        name = require("Secret name (e.g. BOT_TOKEN)")
        value = getpass.getpass("Value (hidden): ")
        if not value:
            raise Cancel
        execute(["gh", "secret", "set", name, "-R", full], stdin=value)
    elif action == "env":
        path = Path(require(".env file path", ".env").strip("'\"")).expanduser()
        if not path.is_file():
            err("File not found.")
            return
        if not ask_yes_no(f"Upload every value in {path.name} as a secret?"):
            raise Cancel
        execute(["gh", "secret", "set", "-f", str(path.resolve()), "-R", full])
        name = path.name
    elif action == "del":
        name = require("Secret name")
        if not ask_yes_no(f"Delete secret {name}?"):
            raise Cancel
        execute(["gh", "secret", "delete", name, "-R", full])
    else:
        return
    ok("Done.")
    log_action(f"SECRET {action} {full}: {name}")


def collaborators(full):
    action = choose("Collaborators", [("List", "list"), ("Invite", "add"),
                                      ("Remove", "del")])
    if action == "list":
        for person in gh_json(["api", f"repos/{full}/collaborators?per_page=100"]):
            print(f"  ◇ {clean(person['login'])}  "
                  f"{paint(person.get('role_name', ''), 'dim')}")
        return
    if not action:
        return
    user = require("GitHub username")
    if not re.fullmatch(r"[A-Za-z0-9-]{1,39}", user):
        err("Invalid username.")
        return
    url = f"repos/{full}/collaborators/{user}"
    if action == "add":
        cmd = ["gh", "api", "-X", "PUT", url]
        if ask_yes_no("Allow this person to push code?"):
            cmd += ["-f", "permission=push"]
        else:
            cmd += ["-f", "permission=pull"]
        if not ask_yes_no(f"Invite {user} to {full}?"):
            raise Cancel
    else:
        cmd = ["gh", "api", "-X", "DELETE", url]
        if not ask_yes_no(f"Remove {user} from {full}?"):
            raise Cancel
    execute(cmd)
    ok("Done.")
    log_action(f"COLLABORATOR {action} {full}: {user}")


def view_file(full):
    tree = gh_json(["api", f"repos/{full}/git/trees/HEAD?recursive=1"])["tree"]
    term = ask("Filter by text (optional)").lower()
    files = [t["path"] for t in tree
             if t["type"] == "blob" and term in t["path"].lower()][:60]
    if not files:
        warn("No files found.")
        return
    for i, p in enumerate(files, 1):
        print(f"{paint(f'{i:>3}', 'cyan', 'bold')}  {clean(p)}")
    pick = int(number("File number"))
    if not 1 <= pick <= len(files):
        err("Number out of range.")
        return
    text = execute(["gh", "api", "-H", "Accept: application/vnd.github.raw+json",
                    f"repos/{full}/contents/{quote(files[pick - 1])}"]).stdout
    heading(clean(files[pick - 1]))
    lines = text.splitlines()
    for i, line in enumerate(lines[:200], 1):
        print(f"{paint(f'{i:>4}', 'dim')}  {clean(line)}")
    if len(lines) > 200:
        print(paint(f"... {len(lines) - 200} more lines", "dim"))


def star_repository(full):
    action = choose("Star", [("Star", "PUT"), ("Unstar", "DELETE")])
    if action:
        execute(["gh", "api", "-X", action, f"user/starred/{full}"])
        ok("Done.")


def dashboard(user):
    heading("Dashboard")
    repos = fetch_repos(user, 1000)
    if not repos:
        warn("No repositories yet.")
        return
    public = sum(r.get("visibility", "").upper() == "PUBLIC" for r in repos)
    for label, value in (("Repositories", len(repos)), ("Public", public),
                         ("Private", len(repos) - public),
                         ("Total stars", sum(r.get("stargazerCount", 0) for r in repos)),
                         ("Archived", sum(bool(r.get("isArchived")) for r in repos))):
        print(f"{paint(f'{label:<14}', 'cyan', 'bold')}{value}")
    langs = {}
    for r in repos:
        name = (r.get("primaryLanguage") or {}).get("name", "Other")
        langs[name] = langs.get(name, 0) + 1
    print("\n" + paint("Languages", "white", "bold"))
    top = sorted(langs.items(), key=lambda kv: -kv[1])[:8]
    for name, count in top:
        size = max(1, round(count / top[0][1] * 20))
        label = f"  {name[:12]:<12} "
        for i in range(1 if animated() else size, size + 1):
            print(f"\r{label}{gradient('█' * i)}", end="", flush=True)
            if animated():
                time.sleep(0.012)
        print(f" {count}")


def backup_all(user):
    heading("Backup all repositories")
    repos = fetch_repos(user, 1000)
    if not repos:
        warn("No repositories found.")
        return
    parent = Path(ask("Save into folder", ".").strip("'\"")).expanduser()
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    folder = parent / f"github-backup-{stamp}"
    info(f"{len(repos)} repositories, latest files only (no history).")
    if not ask_yes_no("Start backup?", True):
        raise Cancel
    folder.mkdir(parents=True)
    failed = []
    for i, r in enumerate(repos, 1):
        print(paint(f"[{i}/{len(repos)}] {r['name']}", "dim"))
        try:
            save_zip(f"{user}/{r['name']}", folder / f"{r['name']}.zip")
        except RuntimeError:
            failed.append(r["name"])
    if failed:
        warn("Failed: " + ", ".join(failed))
    ok(f"Saved {len(repos) - len(failed)} to {folder.resolve()}")
    log_action(f"BACKUP ALL -> {folder}")


def gists():
    heading("Gists")
    action = choose("Action", [("List my gists", "list"), ("Create from a file", "new")])
    if action == "list":
        show_output(["gh", "gist", "list", "--limit", "20"])
    elif action == "new":
        path = Path(require("File path").strip("'\"")).expanduser()
        if not path.is_file():
            err("File not found.")
            return
        path = path.resolve()
        hits = find_secrets(path.parent, [Path(path.name)])
        if hits:
            err(f"Blocked, looks sensitive: {next(iter(hits.values()))}")
            return
        desc = ask("Description (optional)")
        public = ask_yes_no("Make it public?")
        if not ask_yes_no(f"Upload {path.name}?"):
            raise Cancel
        cmd = ["gh", "gist", "create", str(path), "--desc", desc]
        execute(cmd + (["--public"] if public else []), capture=False)
        log_action(f"GIST {path.name}")


def manage_repository(user):
    heading("Manage a repository")
    full = pick_repo(user)
    while True:
        heading(full)
        action = choose("Action", [
            ("Information", "info"), ("Commit history", "log"),
            ("Undo last commit", "undo"), ("Delete files", "rm"),
            ("Download / backup", "dl"), ("Settings", "set"),
            ("Releases & issues", "rel"), ("View a file", "view"),
            ("Branches", "branch"), ("Pull requests", "pr"),
            ("GitHub Actions", "ci"), ("Actions secrets", "secret"),
            ("Collaborators", "people"), ("Star / unstar", "star")])
        if action is None:
            return
        try:
            if action == "info":
                repository_information(full)
            elif action == "log":
                show_history(full)
            elif action == "undo":
                undo_last_commit(user, full)
            elif action == "rm":
                delete_files(user, full)
            elif action == "dl":
                download_repository(full)
            elif action == "set":
                full = repo_settings(full)
            else:
                {"rel": releases_and_issues, "view": view_file,
                 "branch": manage_branches, "pr": pull_requests,
                 "ci": github_actions, "secret": actions_secrets,
                 "people": collaborators, "star": star_repository}[action](full)
        except Cancel:
            info("Cancelled.")
        except (RuntimeError, OSError) as e:
            err(str(e))


def list_repositories(user):
    heading("My repositories")
    repos = fetch_repos(user)
    if not repos:
        warn("No repositories found.")
        return
    show_repos(repos)
    print(paint(f"\nTotal: {len(repos)}", "green", "bold"))


def search_and_fork():
    heading("Search GitHub")
    query = require("Search for")
    results = gh_json(["search", "repos", "--limit", "10", "--json",
                       "fullName,stargazersCount,description", "--", query])
    if not results:
        warn("No results.")
        return
    for i, r in enumerate(results, 1):
        print(f"{paint(f'{i:>3}', 'cyan', 'bold')}  "
              f"{paint(r['fullName'], 'white', 'bold')}  ★ {r['stargazersCount']}")
        if r.get("description"):
            print(paint(f"     {clean(r['description'])[:width() - 6]}", "dim"))
    raw = ask("Number to open (Enter = back)")
    if not (raw.isdigit() and 1 <= int(raw) <= len(results)):
        return
    full = results[int(raw) - 1]["fullName"]
    action = choose(full, [("Fork to my account", "fork"),
                           ("Download", "dl"), ("Information", "info")])
    if action == "fork":
        execute(["gh", "repo", "fork", full, "--clone=false"], capture=False)
        log_action(f"FORK {full}")
    elif action == "dl":
        download_repository(full)
    elif action == "info":
        repository_information(full)


def account_information():
    heading("Account")
    u = gh_json(["api", "user"])
    for label, key in (("Login", "login"), ("Name", "name"), ("Bio", "bio"),
                       ("Public repos", "public_repos"), ("Followers", "followers"),
                       ("Following", "following"), ("Joined", "created_at")):
        value = u.get(key)
        if key == "created_at" and value:
            value = value[:10]
        print(f"{paint(f'{label:<14}', 'cyan', 'bold')}"
              f"{'—' if value is None else clean(value)}")


def scan_folder():
    heading("Secret scanner")
    source = directory_path("Folder to scan")
    files = collect_files(source)
    hits = find_secrets(source, files)
    for rel, why in hits.items():
        print(f"  {paint(str(rel), 'red', 'bold')}  ({why})")
    if hits:
        warn(f"{len(hits)} of {len(files)} file(s) look sensitive.")
    else:
        ok(f"No common secrets found in {len(files)} file(s).")


def doctor():
    heading("Doctor")
    for tool in ("git", "gh"):
        if command_exists(tool):
            ok(execute([tool, "--version"]).stdout.splitlines()[0])
        else:
            err(f"{tool} is not installed")
    status = execute(["gh", "auth", "status"], check=False)
    ok("Logged in to GitHub") if status.returncode == 0 else err("Not logged in")
    info(f"Python {platform.python_version()} on {platform.system()}")
    info(f"Settings: {CONFIG_FILE}")
    info(f"Log: {LOG_FILE}")


def show_log():
    heading("Activity log")
    try:
        lines = LOG_FILE.read_text(encoding="utf-8").splitlines()[-25:]
        print("\n".join(lines) or "Empty.")
    except OSError:
        info("No activity yet.")


def settings_menu():
    while True:
        heading("Settings")
        key = choose("Change", [
            (f"Color theme: {SETTINGS['theme']}", "theme"),
            (f"Unicode headings: {'on' if SETTINGS['fancy_text'] else 'off'}", "fancy_text"),
            (f"Default visibility: {SETTINGS['default_visibility']}", "default_visibility"),
            (f"Commit message: {SETTINGS['commit_message']}", "commit_message"),
            (f"Skip junk folders: {'on' if SETTINGS['skip_junk'] else 'off'}", "skip_junk"),
            (f"Animations: {'on' if SETTINGS['animations'] else 'off'}", "animations")])
        if key is None:
            return
        if key == "theme":
            SETTINGS[key] = choose("Theme", [(t.title(), t) for t in THEMES]) \
                or SETTINGS[key]
        elif key in ("fancy_text", "skip_junk", "animations"):
            SETTINGS[key] = not SETTINGS[key]
        elif key == "default_visibility":
            SETTINGS[key] = "public" if SETTINGS[key] == "private" else "private"
        else:
            SETTINGS[key] = ask("Default commit message", SETTINGS[key])
        save_settings()
        ok("Saved.")


# ------------------------------ GUIDES ------------------------------

GUIDES = {
    "Quick start": """
1. Choose 'Create repository' for a new project.
2. Enter a name, then the folder that holds your code.
3. Review the green/yellow/red preview.
4. Confirm. Nothing reaches GitHub before that.

Later, use 'Update repository' to upload new changes.
Press Enter on an empty prompt, or Ctrl+C, to go back.""",
    "Upload modes": """
ADD + UPDATE  Adds new files and overwrites changed ones.
              Never deletes anything on GitHub. Start here.

SELECTED      Uploads only the paths you type.
              Example: main.py, plugins, README.md

EXACT SYNC    GitHub becomes a copy of your folder.
              Files you removed locally are deleted remotely.
              Excluded files (junk, secrets) are left alone.

Files matched by .gitignore are not added.""",
    "Secrets & safety": """
Never upload bot tokens, database URLs or private keys.
Keep them in a .env file and list .env in .gitignore.
Commit a .env.example with empty values instead.

The scanner catches common patterns only, not everything.

ALREADY LEAKED A SECRET?
Revoke it and create a new one right away. Deleting the
file or reverting does not remove it from history.""",
    "Login & permissions": """
Login uses GitHub CLI; this script never sees your password.
Pick GitHub.com > HTTPS > web browser.
On Termux, open the shown URL and type the one-time code.

Deleting a repository needs an extra permission:
  gh auth refresh -h github.com -s delete_repo""",
    "Termux setup": """
pkg update && pkg install python git gh
termux-setup-storage
python gm.py

Phone files are under ~/storage/shared/
If git reports 'dubious ownership' for shared storage, it
affects cloning there; download into your home folder.""",
    "Advanced tools": """
Under Manage repository:
  Branches         create, delete, set default
  Pull requests    create, merge, close
  GitHub Actions   runs, start, failed logs
                   (start needs workflow_dispatch)
  Actions secrets  for CI only; your own server or
                   host does not receive them
  Collaborators    invite or remove people""",
    "Troubleshooting": """
Push failed      Branch protected, or someone pushed first.
                 Run Update again, or use a new branch name.
Not found        Check spelling and the logged-in account.
No changes       Files match GitHub, or .gitignore hides them.
Odd characters   Turn off Unicode headings in Settings.
Screen flicker   Turn off Animations in Settings.
No colors        Unset NO_COLOR; use a modern terminal.
Anything else    Run Doctor from the main menu.""",
}


def guides():
    while True:
        heading("Guides")
        title = choose("Topics", [(t, t) for t in GUIDES])
        if title is None:
            return
        heading(title)
        print(GUIDES[title].strip("\n"))
        pause()


# ------------------------------ MAIN ------------------------------

def main_menu(user):
    print(f"\n{paint('●', 'green')} Signed in as {paint(user, 'white', 'bold')}")
    sections = [
        ("Repositories", [("1", "✚", "Create repository"), ("2", "▲", "Update repository"),
                          ("3", "◈", "Manage repository"), ("4", "≡", "List my repositories"),
                          ("5", "◎", "Search & fork"), ("6", "✗", "Delete repository")]),
        ("Tools", [("7", "▣", "Dashboard"), ("8", "▼", "Backup all"),
                   ("9", "❖", "Gists"), ("10", "◉", "Secret scanner"),
                   ("11", "○", "Account"), ("12", "☰", "Activity log"),
                   ("13", "✜", "Doctor")]),
        ("App", [("14", "✱", "Settings"), ("15", "?", "Guides"),
                 ("16", "↻", "Switch / logout"), ("0", "←", "Exit")]),
    ]
    for title, items in sections:
        print("\n" + gradient("▌ " + fancy(title)))
        for key, symbol, label in items:
            color = "red" if key in ("0", "6") else "cyan"
            print(f"  {paint(f'{key:>2}', color, 'bold')}  {gradient(symbol)}  {label}")
            if animated():
                time.sleep(0.012)
    rule()


def main():
    if "--version" in sys.argv:
        print(f"{APP} v{VERSION}")
        return
    if "--help" in sys.argv or "-h" in sys.argv:
        print("Usage: python gm.py [--no-color] [--no-anim] [--version] [--help]\n")
        for title, text in GUIDES.items():
            print(f"== {title} =={text}\n")
        return
    if not install_dependencies():
        return
    clear()
    banner(intro=True)
    user = login()
    if not user:
        return

    actions = {
        "1": lambda: create_repository(user), "2": lambda: update_repository(user),
        "3": lambda: manage_repository(user), "4": lambda: list_repositories(user),
        "5": search_and_fork, "6": lambda: delete_repository(user),
        "7": lambda: dashboard(user), "8": lambda: backup_all(user),
        "9": gists, "10": scan_folder, "11": account_information,
        "12": show_log, "13": doctor, "14": settings_menu, "15": guides,
    }
    while True:
        clear()
        banner()
        main_menu(user)
        choice = ask("Select an option")
        if choice == "0":
            print(gradient("Thanks for using GitHub Manager. Happy coding!"))
            return
        try:
            if choice == "16":
                if ask_yes_no("Log out of GitHub?"):
                    execute(["gh", "auth", "logout"], capture=False)
                    user = login()
                    if not user:
                        return
            elif choice in actions:
                actions[choice]()
            else:
                err("Invalid option.")
        except Cancel:
            info("Cancelled.")
        except KeyboardInterrupt:
            print()
            warn("Interrupted.")
        except (RuntimeError, OSError) as e:
            err(str(e))
        except EOFError:
            raise
        except Exception as e:
            err(f"Unexpected error: {type(e).__name__}: {e}")
        pause()


if __name__ == "__main__":
    try:
        main()
    except (KeyboardInterrupt, EOFError):
        print("\nProgram stopped safely.")
