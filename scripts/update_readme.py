#!/usr/bin/env python3
"""Regenerate the auto-updated blocks in README.md.

Runs in two places with the same code:
  - GitHub Actions    -> fills NEOFETCH / PROJECTS / NOW from the GitHub API
  - the Mac (launchd) -> additionally fills USAGE from local `syrtis-usage`
                         and Proxmox uptime over LAN SSH (CI cannot reach the
                         homelab)

How often each runs is stated in .github/workflows/readme.yml and
scripts/com.nanako.readme-sync.plist, and nowhere else. cadence_report() below
reconciles the two against every sentence in README.md that claims a frequency.

Blocks it does not have data for are left untouched, so a CI run never wipes
the usage panel / last-known Proxmox uptime and a local run never needs
network beyond `gh` (plus optional LAN SSH for the homelab line).
"""

import json
from html import escape
import os
import platform
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

USER = "Nanako0129"
# Which repos appear in the table, and how each is described. NOT the order:
# the heading above the table says --sort=stars, so render_projects() sorts by
# star count and this list only decides membership.
#
# Third field: the repository's GitHub description as it read when the blurb
# beside it was last written. Nothing renders it — it exists so drift_report()
# can tell when upstream has moved on and the blurb has not. The blurb said
# "SOCKS5 proxy for iOS" for weeks after the repo shipped an Android client,
# and nothing on this page had any way to notice; recording what the blurb was
# written from is what turns that into a message instead of a silence.
#
# When a mismatch is reported: read the new description, decide whether the
# change is material to the blurb, edit the blurb if it is — then paste the new
# description in here either way, because that is what closes the report.
FEATURED = [
    (
        "pilotfish",
        "Multi-model orchestration for Claude Code",
        "Multi-model orchestration layer for Claude Code — the frontier model plans, "
        "cheaper models execute, verification guards quality. One-prompt install.",
    ),
    (
        "coralline",
        "Powerlevel10k-inspired statusline for Claude Code",
        "🪸 Powerlevel10k-inspired statusline for Claude Code — paste one prompt and "
        "your AI interviews you, then installs it",
    ),
    (
        "Syrtis",
        "Native macOS menu-bar monitor for AI token usage",
        "AI token usage & quota monitor for the macOS menu bar — native Swift, Liquid "
        "Glass, 3D contribution graph. Tracks Claude Code, Codex, Cursor, OpenCode & "
        "25+ agents locally.",
    ),
    (
        "sepia",
        "De-AI writing skill for coding agents",
        "De-AI writing skill for any Agent Skills-compatible agent (77+ via the "
        "Skills CLI), with native plugins for Claude Code, Codex, Grok Build, and "
        "Antigravity. Narrative-architecture repair for fiction, venue-matched "
        "rules for professional prose. Based on StoryScope (arXiv:2604.03136).",
    ),
    (
        "remora-cc",
        "Session-scoped GPT-5.6 agent routing",
        "Session-scoped GPT-5.6 agent routing for Claude Code",
    ),
    (
        "lorenzini",
        "PR-reviewer gates that decide whether a verdict means pass",
        "Claude Code skills that wait for a third-party PR reviewer and decide "
        "whether its verdict actually means pass",
    ),
    (
        "SocksBypass",
        "SOCKS5 proxy for iOS and Android, built to defeat tethering limits",
        "A SOCKS5 proxy that runs on your iPhone or Android phone, so a tethered "
        "laptop's traffic leaves the radio as the phone's own. Swift + "
        "Network.framework on iOS; Kotlin with every upstream socket bound to "
        "cellular on Android.",
    ),
    (
        "postmortem-prose",
        "zh-TW tech longform in a postmortem voice",
        "Write zh-TW tech longform in a postmortem voice: a personal, battle-tested "
        "style guide for de-AI-flavored engineering writing (Claude Code skill)",
    ),
    (
        "Syrtis-Windows",
        "Syrtis for Windows: WinUI 3 tray app on the same Rust core",
        "Windows port of TokenBar — a tray monitor for AI coding-agent token usage, "
        "cost, and subscription quota. WinUI 3 shell on the same Rust parsing core.",
    ),
    (
        "calico-claude",
        "Display-patched Claude Code builds with a verified supply chain",
        "Calico Claude — display-patched Claude Code native builds with verified "
        "supply chain (fork of a-connoisseur/patch-claude-code)",
    ),
    (
        "computer-use-fast",
        "macOS GUI tasks for coding agents in one or two turns",
        "Agent skill for macOS GUI tasks in one or two turns: a shell command when "
        "one answers, else a single cu.py call that opens the app, clicks by visible "
        "text, types, reads the screen and screenshots.",
    ),
    (
        "stingray",
        "Stop hook that catches the turn that ends half-done",
        "A Stop hook for Claude Code, Codex and Grok Build, for the turn that ends "
        "half-done — nothing done, an announced action never carried out, a promise "
        "to watch CI with nothing running — or in the wrong language. Every "
        "judgement is made by TypeSafe Jev.",
    ),
    (
        "NyanCogs",
        "Cogs for Red Discord Bot",
        "Cogs for Red Discord Bot",
    ),
    (
        "tokscale-core",
        "Rust session-parsing engine behind Syrtis",
        "Shared Rust session parsing, scanning, caching, and aggregation engine for "
        "TokenBar.",
    ),
    (
        "syrtis-film",
        "Syrtis intro film, every frame generated in code",
        "The Syrtis intro film, generated entirely in code: every frame a pure "
        "function of time, NASA data, a score synthesized in NumPy.",
    ),
    (
        "nacre",
        "LuCI theme for OpenWrt in coralline's palette",
        "A soft, layered LuCI theme for OpenWrt 25.12 — coralline's morning-haze "
        "palette, a sidebar, and a login page you can dress in your own photo.",
    ),
    (
        "limpet",
        "Menu-bar realtime one-way mirror, built on rclone",
        "One-way realtime local→remote mirror in your macOS menu bar, built on "
        "rclone. Derived from SyncTray.",
    ),
    (
        "pilotfish-grok",
        "pilotfish, native to Grok Build",
        "Grok Build–native multi-model orchestration, inspired by pilotfish. Frontier "
        "main session plans; role agents execute; verification guards quality.",
    ),
    (
        "BopoMola",
        "善解輸入法 · macOS Zhuyin input method that gets the homophone right",
        "善解輸入法（BopoMola）：以選對同音字為第一優先的開源 macOS 注音輸入法",
    ),
]
BAR_WIDTH = 22

ROOT = Path(__file__).resolve().parent.parent
README = ROOT / "README.md"

# The studio site (nyanako.com, source in ~/side-project/nyanako-site) fills its
# star, version and download figures from this file at page load, so the site
# and the table here are always the same numbers. Keys the site reads: stars,
# repos, updated, projects.<FEATURED name>.{stars,latest,downloads}. Renaming
# one leaves the site on the fallback numbers written into its HTML, silently.
STATS_JSON = ROOT / "assets" / "stats.json"
STATS = {}


def gh(path, paginate=False):
    if not shutil.which("gh"):
        return None
    cmd = ["gh", "api"]
    if paginate:
        cmd.append("--paginate")
    cmd.append(path)
    r = subprocess.run(cmd, capture_output=True, text=True)
    return json.loads(r.stdout) if r.returncode == 0 else None


# download_count on a release asset is not an install. Sparkle (and the old
# updater) polls latest.json on every check; those hits are not people who
# fetched the app. TokenBar's badge already sums only installer archives
# (\.(tar.gz|dmg|zip|pkg)$) and drops the metadata. This table used to add
# every asset, so TokenBar's cell was the badge plus the feed traffic.
# checksums.txt is the same class. apk is included because SocksBypass ships
# one, and TokenBar's allow-list would zero it.
INSTALL_ASSET = re.compile(
    r"\.(tar\.gz|tgz|dmg|zip|pkg|apk|ipa|exe|msi|appimage|deb|rpm)$",
    re.I,
)


def installer_downloads(releases):
    return sum(
        a["download_count"]
        for r in releases
        for a in r.get("assets", [])
        if INSTALL_ASSET.search(a.get("name") or "")
    )


def replace_block(text, name, body):
    pat = re.compile(rf"<!-- {name}:START -->.*?<!-- {name}:END -->", re.S)
    new, n = pat.subn(lambda _: f"<!-- {name}:START -->\n{body}\n<!-- {name}:END -->", text)
    if n != 1:
        sys.exit(f"marker {name} not found in README.md")
    return new


def human(n):
    return f"{n/1000:.1f}k" if n >= 1000 else str(n)


def ago(iso):
    d = (datetime.now(timezone.utc) - datetime.fromisoformat(iso.replace("Z", "+00:00"))).days
    if d == 0:
        return "today"
    if d < 30:
        return f"{d}d ago"
    return f"{d//30}mo ago"


def bar(frac):
    filled = round(frac * BAR_WIDTH)
    return "█" * filled + "░" * (BAR_WIDTH - filled)


def render_projects():
    """The project table, plus any blurb whose upstream description has moved on.

    Returns (body, drift). Drift is reported, never repaired: only a person can
    judge whether a description change is material to a nine-word blurb, and a
    machine paraphrase of an upstream sentence is precisely the prose this page
    is written to avoid. The check is free — the description arrives in the same
    API response the star count does.
    """
    rows, drift, unreadable = [], [], []
    for name, blurb, recorded in FEATURED:
        repo = gh(f"repos/{USER}/{name}")
        if not repo:
            unreadable.append(name)
            continue
        live = (repo.get("description") or "").strip()
        if live != recorded.strip():
            drift.append(
                f"{name}: its GitHub description changed after this blurb was written\n"
                f"      blurb: {blurb}\n"
                f"    written from: {recorded.strip()}\n"
                f"             now: {live or '(no description)'}"
            )
        releases = gh(f"repos/{USER}/{name}/releases?per_page=100", paginate=True) or []
        dl = installer_downloads(releases)
        # A repo may also publish data releases (BopoMola's model-v5, classes-v3); the
        # newest of those is not the app's version, so prefer the newest v-tag.
        tags = [r["tag_name"] for r in releases]
        tag = next((t for t in tags if re.match(r"v\d", t)), tags[0] if tags else "—")
        STATS.setdefault("projects", {})[name] = {
            "stars": repo["stargazers_count"], "latest": tag, "downloads": dl,
        }
        rows.append((
            repo["stargazers_count"],
            f"| **[{name}](https://github.com/{USER}/{name})** | {blurb} | "
            f"★ {repo['stargazers_count']} | `{tag}` | "
            f"{human(dl) if dl else '—'} | {ago(repo['pushed_at'])} |",
        ))
    # A repo that could not be read is a blurb that was not checked, and exiting
    # 0 would imply it was. Silent only when there is no `gh` at all — then the
    # whole script is a deliberate no-op and must not start failing. `gh` present
    # but answering for nothing is a different thing (an expired token, a rate
    # limit) and used to look identical from the outside.
    if unreadable and (rows or shutil.which("gh")):
        drift.append(
            f"could not read {', '.join(unreadable)} from the API, so "
            f"{'those blurbs were' if len(unreadable) > 1 else 'that blurb was'} "
            "not checked this run"
        )
    if not rows:
        return None, drift
    rows.sort(key=lambda r: -r[0])
    head = (
        "| Project | What it is | Stars | Latest | Downloads | Updated |\n"
        "| :-- | :-- | --: | :-- | --: | :-- |"
    )
    return head + "\n" + "\n".join(row for _, row in rows), drift


def render_now():
    """Latest commits across the repos pushed to most recently.

    Not from /users/{user}/events/public: that endpoint no longer carries
    commit details at all — a PushEvent payload is down to before, head,
    push_id, ref and repository_id, with `commits` null — so anything wanting a
    commit message from it silently gets nothing. Asking each repository
    directly costs a handful of calls and actually returns messages.

    This repo is skipped. Its history is mostly the scheduled sync rewriting this
    very block, which would leave the section reporting on itself.
    """
    repos = gh(f"users/{USER}/repos?per_page=100&type=owner") or []
    active = [
        r["name"]
        for r in sorted(repos, key=lambda r: r["pushed_at"], reverse=True)
        if not r["fork"] and r["name"] != USER
    ][:6]

    commits = []
    for name in active:
        for c in gh(f"repos/{USER}/{name}/commits?per_page=8&author={USER}") or []:
            msg = c["commit"]["message"].splitlines()[0]
            if msg.startswith(("Merge pull request", "Merge branch", "Merge remote")):
                continue  # says who pressed the button, not what changed
            commits.append((c["commit"]["author"]["date"], name, msg))
    if not commits:
        return None

    commits.sort(reverse=True)
    lines = [f"{d[:10]}  {r:<18.18}  {m[:58]}" for d, r, m in commits[:5]]
    return "```console\n" + "\n".join(lines) + "\n```"


def render_usage():
    """Weekly token usage per model.

    Grouped by model, not by client, because the client says almost nothing
    here: Claude Code is wired to GPT models, so a "claude" row would be mostly
    OpenAI tokens. The model is the thing that is actually true.

    Local-only: CI has no syrtis-usage, so there this returns None and the
    block keeps whatever the Mac last pushed. Only the aggregate lands in the
    README; the raw export, which carries per-model spend, never leaves the
    machine.

    syrtis-usage (tools/syrtis-usage) is built from Syrtis's own engine pin, so
    these are the numbers Syrtis computes. It runs on a throwaway copy of
    Syrtis's cache: the copy is warm, and nothing here writes the real
    ~/.config/tokscale. The upstream CLI this replaced (`bunx tokscale@latest`)
    wrote its own cache format into that directory, so each run and Syrtis
    rewrote each other's shards, and an engine that does not know Syrtis's
    Claude cache format drops turns that exist only in the cache.
    """
    tool = shutil.which("syrtis-usage")
    if not tool:
        # CI has no such tool and must stay quiet; on the Mac a missing
        # binary would freeze the panel without a word.
        if sys.platform == "darwin":
            print("usage: syrtis-usage not on PATH; USAGE keeps its last value "
                  "(cargo install --locked --path tools/syrtis-usage --root ~/.local)",
                  file=sys.stderr)
        return None

    def copy_present(s, d):
        # Syrtis replaces shards by rename while this copies; a shard that
        # vanished mid-copy is just cold-parsed inside the copy.
        try:
            shutil.copy2(s, d)
        except FileNotFoundError:
            pass

    src = Path.home() / ".config" / "tokscale"
    with tempfile.TemporaryDirectory(prefix="readme-usage-") as tmp:
        # Cache, settings and the Antigravity cache only: credential files
        # stay out of the copy. Cursor's CLI cache is read in place, the
        # engine resolves it without TOKSCALE_CONFIG_DIR.
        try:
            for name in ("cache", "antigravity-cache"):
                if (src / name).is_dir():
                    # Skipped: backups, locks, the engine's leftover temp
                    # shards, and caches a model report never reads (the
                    # subscription cache holds account quota data).
                    shutil.copytree(src / name, Path(tmp) / name,
                                    ignore=shutil.ignore_patterns(
                                        "*.bak-*", "*.lock", "*.tmp", "images", "fonts",
                                        "tui-data-cache.json", "subscription-usage-cache.json"),
                                    copy_function=copy_present)
            if (src / "settings.json").is_file():
                shutil.copy2(src / "settings.json", Path(tmp) / "settings.json")
        except OSError as e:
            print(f"usage: copying the Syrtis cache failed: {e}", file=sys.stderr)
            return None
        env = dict(os.environ, TOKSCALE_CONFIG_DIR=tmp, TOKSCALE_PRICING_CACHE_ONLY="1")
        try:
            # Syrtis measured 25-27 s to re-parse every Claude transcript
            # (TokenBar-Native docs/knowledge/vendor-tokscale.md, D3); this
            # run took 6 s warm. Ten minutes is far past both, and a stuck
            # engine would hold up every block.
            r = subprocess.run([tool], capture_output=True, text=True, env=env, timeout=600)
        except subprocess.TimeoutExpired:
            print("usage: syrtis-usage timed out after 600 s", file=sys.stderr)
            return None
    if r.stderr.strip():
        print(f"usage: syrtis-usage stderr: {r.stderr.strip()}", file=sys.stderr)
    if r.returncode != 0:
        print(f"usage: syrtis-usage exited {r.returncode}", file=sys.stderr)
        return None
    # A report this code cannot read must cost the USAGE block only, never
    # the rest of the page; an empty one would publish a zero panel.
    try:
        data = json.loads(r.stdout)
        by_model = {}
        for e in data["entries"]:
            tok = e["input"] + e["output"] + e["cache_read"] + e["cache_write"]
            by_model[e["model"]] = by_model.get(e["model"], 0) + tok
        messages = data["total_messages"]
    except (ValueError, KeyError, TypeError) as e:
        print(f"usage: unreadable syrtis-usage report: {e!r}", file=sys.stderr)
        return None
    total = sum(by_model.values())
    if not total:
        print("usage: syrtis-usage reported no usage; USAGE keeps its last value", file=sys.stderr)
        return None
    top = sorted(by_model.items(), key=lambda kv: -kv[1])[:6]

    lines = [f"last 7 days · {total/1e9:.1f}B tokens · {messages:,} messages", ""]
    for model, tok in top:
        lines.append(f"  {model:<18.18}  {bar(tok/total)}  {tok/total*100:4.1f}%  {tok/1e6:>7.0f}M")
    return "```console\n" + "\n".join(lines) + "\n```"


JOINED = "2018-11-04"

# Never hardcoded: a full date of birth is an identity-verification field, and
# this repository is public. CI reads it from the BIRTH_DATE secret, the Mac
# from ~/.config/nanako-readme.env (outside the repo, see scripts/sync-local.sh).
# Without it the Uptime row is simply left out — both environments have the
# value, so the rendered page does not flip back and forth.
BIRTH = os.environ.get("BIRTH_DATE")


def fetch_proxmox_uptime_days():
    """Days since boot on the Proxmox host, via SSH to /proc/uptime.

    Local-only. Target comes only from HOMELAB_SSH (set in
    ~/.config/nanako-readme.env by sync-local.sh) — never hardcoded in the
    public repo. CI has no route to the LAN and no env, so this returns None
    and the caller keeps the last value already in README.md (same contract
    as USAGE / syrtis-usage).
    """
    host = os.environ.get("HOMELAB_SSH")
    if not host or not shutil.which("ssh"):
        return None
    r = subprocess.run(
        [
            "ssh",
            "-o",
            "BatchMode=yes",
            "-o",
            "ConnectTimeout=5",
            "-o",
            "StrictHostKeyChecking=accept-new",
            host,
            "cat /proc/uptime",
        ],
        capture_output=True,
        text=True,
    )
    if r.returncode != 0:
        return None
    try:
        seconds = float(r.stdout.split()[0])
    except (IndexError, ValueError):
        return None
    return int(seconds // 86400)


def http(url, headers, body=None, timeout=15):
    """Small GET/POST helper. Returns decoded text, or None on any failure.

    Every homelab reader below is best-effort by design: CI has no route to the
    LAN and no tokens, and a Mac run with the VPN down should leave the page
    alone rather than publish a zero. Callers turn None into "keep whatever
    README.md already says".
    """
    req = urllib.request.Request(
        url,
        data=body.encode() if body else None,
        headers=headers,
        method="POST" if body else "GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read().decode()
    except (urllib.error.URLError, OSError, TimeoutError):
        return None


# One render pass returns both counts, so the 377-entity state dump is not
# downloaded merely to call len() on it.
HA_TEMPLATE = (
    "{{ states|count }}|"
    "{{ states|map(attribute='entity_id')|map('device_id')|reject('none')|unique|list|count }}"
)


def fetch_homeassistant_counts():
    """(integrations, entities, devices) from Home Assistant, or None.

    The three numbers were hand-typed and nobody wrote down what they counted,
    which is how 141/369/53 sat there while the instance moved on. Pinned here:

    integrations  top-level names in /api/config `components`. That list also
                  carries platform rows (cast.media_player, backup.sensor);
                  they are not integrations, so anything with a dot is dropped.
    entities      everything in the state machine.
    devices       distinct devices reachable from an entity. The device
                  registry is WebSocket-only — /api/config/device_registry/list
                  is a 404 — and one number on a profile page does not justify
                  hand-rolling an RFC 6455 client, so this counts device_id
                  across all entities via the template API instead. A device
                  with no entities at all would be missed; on this instance the
                  two definitions agree exactly (53).
    """
    url, token = os.environ.get("HA_URL"), os.environ.get("HA_TOKEN")
    if not url or not token:
        return None
    auth = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

    cfg = http(f"{url.rstrip('/')}/api/config", auth)
    rendered = http(
        f"{url.rstrip('/')}/api/template", auth, json.dumps({"template": HA_TEMPLATE})
    )
    if not cfg or not rendered or "|" not in rendered:
        return None
    try:
        components = json.loads(cfg)["components"]
        entities, devices = (int(x) for x in rendered.split("|", 1))
    except (ValueError, KeyError, TypeError):
        return None
    return len([c for c in components if "." not in c]), entities, devices


def fetch_cloudflare_counts():
    """(tunnels, ztna_apps) from the Cloudflare API, or None.

    Same archaeology as above — both numbers turned out to be right, but only
    because they encoded a definition that lived nowhere:

    tunnels   healthy ones only. A down or inactive tunnel is a retired
              machine, not a route into the homelab, and counting it would
              overstate what is actually reachable.
    apps      Access applications minus app_launcher and warp. The launcher is
              the index page listing the others, warp is the device enrolment
              policy; neither is an application anyone opens.
    """
    token, account = os.environ.get("CF_API_TOKEN"), os.environ.get("CF_ACCOUNT_ID")
    if not token or not account:
        return None
    base = f"https://api.cloudflare.com/client/v4/accounts/{account}"
    auth = {"Authorization": f"Bearer {token}"}

    def result(path):
        raw = http(f"{base}/{path}", auth)
        if not raw:
            return None
        try:
            payload = json.loads(raw)
        except ValueError:
            return None
        return payload["result"] if payload.get("success") else None

    tunnels = result("cfd_tunnel?is_deleted=false&per_page=100")
    apps = result("access/apps?per_page=100")
    if tunnels is None or apps is None:
        return None
    return (
        sum(t.get("status") == "healthy" for t in tunnels),
        sum(a.get("type") not in ("app_launcher", "warp") for a in apps),
    )


# --- Cadence: the page's own claim about how often it rebuilds -------------
#
# "nightly" sat in three sentences while both schedulers ran four times a day,
# and it survived because the claim and the schedule live in different files and
# nobody reads a cron to check a sentence. Both schedules are machine-readable,
# so the sentence does not have to be taken on trust. This reports; it does not
# rewrite the prose, because one of the three sentences is inside a hand-padded
# ASCII box and a renderer that silently re-flows a drawing is worse than a
# message saying which line to edit.

WORKFLOW = ROOT / ".github" / "workflows" / "readme.yml"
PLIST = ROOT / "scripts" / "com.nanako.readme-sync.plist"
NUMBER_WORDS = {1: "one", 2: "two", 3: "three", 4: "four", 6: "six", 8: "eight", 12: "twelve"}
# Any phrase that asserts a rebuild frequency, right or wrong. This has to be at
# least as wide as everything cadence_phrases() can emit: a phrase the check
# calls correct but cannot find would leave the backstop firing on true prose.
CADENCE_CLAIM = re.compile(
    r"\bnightly\b|\bdaily\b|\bevery night\b|\bevery day\b"
    r"|\bhourly\b|\bevery hour\b|\bevery [a-z0-9-]+ hours\b",
    re.I,
)
# ...but only where the surrounding paragraph is talking about this page being
# rebuilt. "TokenBar is my daily driver" is not a claim about the schedule, and a
# check that fails the run over it would be edited out rather than obeyed. Whole
# paragraphs, not lines: the sentences that do make the claim wrap across several.
# `refresh` and `regenerat` are here because a fresh reviewer showed that
# rewording "rebuilds itself nightly" to "is refreshed nightly" walked straight
# past the filter. That is the standing cost of narrowing the scan to cut false
# alarms, and it is not fully closable: a synonym nobody listed will escape.
# Widening it further starts catching ordinary prose again, which is the failure
# that gets a check deleted rather than obeyed.
REBUILD_CONTEXT = re.compile(r"rebuild|refresh|regenerat|sync|push|cron|schedul|CI run", re.I)


def cadence_phrases(hours):
    """Every spelling of one interval that should count as correct.

    Both the word and the digit are right — "every six hours" and "every 6
    hours" — and only one of them was accepted until a reviewer pointed out that
    writing the other would fail a run for no reason. At the ends of the range
    English has its own words: a once-a-day schedule is "daily", an hourly one
    is "hourly", and a check accepting only "every 24 hours" would reject prose
    that was true.

    "nightly" is deliberately absent even from the 24-hour set. It says *when*,
    not only how often, and this reconciliation measures the interval alone — it
    cannot tell whether a daily run happens at night. Every phrase returned here
    must also be matchable by CADENCE_CLAIM, or the backstop fires on true
    prose; test_accepted_phrases_are_all_matchable holds the two together.
    """
    if hours == 1:
        return {"hourly", "every hour"}
    if hours == 24:
        return {"daily", "every day", "every twenty-four hours", "every 24 hours"}
    return {f"every {NUMBER_WORDS.get(hours, hours)} hours", f"every {hours} hours"}


# Everything between a START/END marker pair is written by this script from a
# source, every run. It cannot be stale, and it must not be read as if a person
# had written it: render_now() copies commit subjects out of other repositories
# verbatim, so one of them saying "daily backup" beside another saying
# "scheduled sync" is enough to look like a claim about this page's cadence.
# Every sync would then exit non-zero over someone else's commit message.
GENERATED_BLOCK = re.compile(r"<!-- (\w+):START -->.*?<!-- \1:END -->", re.S)


def prose_only(text):
    """README with the generated blocks removed. Only the hand-written half can
    go stale, so only the hand-written half is checked."""
    return GENERATED_BLOCK.sub("", text)


def flatten(paragraph):
    """One paragraph as a single line, with the markdown and box-drawing
    prefixes that start its continuation lines removed.

    A claim that wraps is still a claim. This README wraps at about ninety
    columns and its cadence sentences sit inside a blockquote, so reflowing one
    into "every six\\n> hours" is an ordinary edit — and it used to make the
    phrase invisible to the scan, which then either reported correct prose as
    missing or read straight past a wrong claim. CADENCE_CLAIM matches on single
    spaces and relies on this; the normalisation lives here and only here.
    """
    lines = (re.sub(r"^[\s>#│]+|[\s│]+$", "", line) for line in paragraph.splitlines())
    return " ".join(" ".join(lines).split())


def cadence_claims(body):
    """Cadence phrases from paragraphs that are about rebuilding this page."""
    claims = set()
    for para in re.split(r"\n\s*\n", prose_only(body)):
        para = flatten(para)
        if REBUILD_CONTEXT.search(para):
            claims |= {m.group(0).lower() for m in CADENCE_CLAIM.finditer(para)}
    return claims


def _read(path):
    """File text, or None. A schedule this cannot read is reported as unchecked
    rather than crashing a sync that had nothing else wrong with it."""
    try:
        return path.read_text()
    except OSError:
        return None


def _interval_hours(times):
    """The even gap between run times, in whole hours, or None.

    Takes minutes past midnight, because a schedule is a set of times and not a
    set of hours. 05:30, 11:00, 17:30, 23:30 is not six-hourly however evenly its
    hour numbers are spaced; reading only the hour certified exactly that until a
    reviewer pointed at the minute field.

    Counting runs and dividing 24 gets it wrong a second way: `*/7` fires at 0,
    7, 14 and 21 — four times a day, so that arithmetic says "every six hours",
    while the real gaps are 7, 7, 7 and 3. The page can only state one interval,
    so anything uneven, or even but not a whole number of hours, has no honest
    number and comes back unchecked. Gaps wrap around the clock, which is why
    02:00,08:00,14:00,20:00 is even and 05:00,09:00,13:00,17:00 is not.
    """
    if not times:
        return None
    ordered = sorted(times)
    if len(ordered) == 1:
        return 24
    gaps = {(b - a) % (24 * 60) for a, b in zip(ordered, ordered[1:] + ordered[:1])}
    if len(gaps) != 1:
        return None
    gap = gaps.pop()
    return gap // 60 if gap and not gap % 60 else None


def _cron_field(field, highest):
    """The distinct values a cron field selects, or None for any shape this does
    not recognise.

    Every spelling of the same schedule has to give the same answer. `2,8,14,20`,
    `*/6` and `0-23/6` are all six-hourly, and rewriting one as another is a
    legitimate edit — a checker that answered 24 for the third would turn that
    edit into a red CI run and a claim the page was wrong when it was not.
    Unrecognised shapes surface as "unchecked" rather than as a confident wrong
    number.
    """
    values = set()
    for part in field.split(","):
        base, sep, step_text = part.strip().partition("/")
        if sep and not (step_text.isdigit() and int(step_text)):
            return None
        step = int(step_text) if sep else 1
        if base == "*":
            lo, hi = 0, highest
        elif re.fullmatch(r"\d{1,2}", base):
            # `0/6` means 0,6,12,18 in Vixie cron and a single run at 00:00 in a
            # strict reading. Which one GitHub's parser takes has not been
            # measured here, so neither is asserted: an ambiguous field is
            # unchecked, not guessed.
            if sep:
                return None
            lo = hi = int(base)
        elif re.fullmatch(r"\d{1,2}-\d{1,2}", base):
            lo, hi = (int(x) for x in base.split("-"))
        else:
            return None
        if not 0 <= lo <= hi <= highest:
            return None
        values |= set(range(lo, hi + 1, step))
    return values or None


def _cron_times(expr):
    """Minutes past midnight a cron expression fires at, or None.

    Only a schedule that runs every day can be described by an interval at all.
    `23 2,8,14,20 * * 1-5` is six-hourly within a weekday and 54 hours from
    Friday evening to Monday morning, so any restriction on day-of-month, month
    or day-of-week makes the interval unchecked rather than confirmed. Reading
    the minute and hour and calling that the schedule is the same mistake as
    reading the hour and calling that the time.
    """
    fields = expr.split()
    if len(fields) != 5 or any(f != "*" for f in fields[2:]):
        return None
    minutes = _cron_field(fields[0], 59)
    hours = _cron_field(fields[1], 23)
    if minutes is None or hours is None:
        return None
    return {h * 60 + m for h in hours for m in minutes}


def ci_interval_hours(text=None):
    """From readme.yml. Takes the text so the parsing can be tested without the
    file.

    Every `- cron:` entry counts, not just the first. A workflow may carry
    several triggers, and their union is the real schedule: adding a lone daily
    cron beside the six-hourly one makes the gaps uneven, and reading only the
    first entry would have gone on certifying "every six hours".
    """
    text = _read(WORKFLOW) if text is None else text
    if text is None:
        return None
    exprs = re.findall(r'^\s*-\s*cron:\s*["\']([^"\']+)["\']', text, re.M)
    if not exprs:
        return None
    times = set()
    for expr in exprs:
        fired = _cron_times(expr)
        if fired is None:
            return None
        times |= fired
    return _interval_hours(times)


def agent_times(text=None):
    """Minutes past midnight the launchd agent fires at, or None.

    Parsed with plistlib rather than a regex: the hour and the minute of one
    entry have to stay paired, and matching them separately is how the minute
    got dropped in the first place.

    Only Hour and Minute are modelled. A StartCalendarInterval entry may also
    carry Day, Weekday or Month, and any of those turns the schedule into
    something no interval describes: adding Weekday=1 to the four entries here
    makes it Monday-only while the hours go on reading as six-hourly. Such an
    entry is refused rather than approximated — the same refusal _cron_times()
    makes for a day-restricted expression, and the symmetry is the point. This
    check has now twice mistaken part of a schedule for the whole of one.

    An entry missing either Hour or Minute is refused. launchd.plist(5) says a
    missing calendar argument is a wildcard, so {Hour: 5} is every minute of the
    hour and {Minute: 30} is every hour at half past — neither is a single daily
    time, and neither reading has been measured here. This half was being guessed
    at until a reviewer cited the man page: the Hour-less case was already
    refused for exactly this reason while the Minute-less case quietly defaulted
    to :00, which is the same unmeasured assertion the refusal exists to avoid.
    """
    text = _read(PLIST) if text is None else text
    if text is None:
        return None
    try:
        entries = plistlib.loads(text.encode())["StartCalendarInterval"]
    except (plistlib.InvalidFileException, KeyError, ValueError, TypeError):
        return None
    if isinstance(entries, dict):  # launchd accepts a single entry unwrapped
        entries = [entries]
    if not isinstance(entries, list) or not entries:
        return None
    times = set()
    for entry in entries:
        # Exactly Hour and Minute: no key missing (a wildcard) and none extra (a
        # calendar restriction). One statement rather than two, so there is one
        # place for it to be wrong.
        if not isinstance(entry, dict) or set(entry) != {"Hour", "Minute"}:
            return None
        hour, minute = entry["Hour"], entry["Minute"]
        # plistlib maps <real> to float, <string> to str and <true/> to bool, and
        # int() takes all three: 5.9 would truncate to 5 and <true/> to 1, each
        # certifying a schedule launchd does not read that way. Coercion is the
        # wrong verb here — the value either is an integer or the plist is not
        # describing the times this claims to check. bool is excluded explicitly
        # because it is a subclass of int.
        if any(not isinstance(v, int) or isinstance(v, bool) for v in (hour, minute)):
            return None
        # The cron side has bounds-checked its fields since it was written; this
        # side had not, which let Hour=25 through and certified a cadence from an
        # agent that cannot be running it. Same contract, both parsers —
        # test_both_schedulers_refuse_the_same_things holds them together.
        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            return None
        times.add(hour * 60 + minute)
    return times or None


def agent_interval_hours(text=None):
    return _interval_hours(agent_times(text))


def cadence_report(readme_text):
    """Every stated cadence, reconciled against both schedulers and each other."""
    ci, agent = ci_interval_hours(), agent_interval_hours()
    if ci is None or agent is None:
        return [
            f"cadence: could not read a schedule — {WORKFLOW.name} gave {ci}, "
            f"{PLIST.name} gave {agent}. Every sentence about how often this page "
            "rebuilds is therefore unchecked, not confirmed."
        ]
    if ci != agent:
        return [
            f"cadence: {WORKFLOW.name} runs every {ci}h but {PLIST.name} every "
            f"{agent}h. The page states one number; the two schedules have to agree "
            "before it can be the right one."
        ]
    accepted = cadence_phrases(ci)
    # Every file that states the cadence in words, including the workflow's own
    # comment. That one was left out deliberately at first, on the argument that
    # it sits two lines from the cron it describes and any diff touching the cron
    # would show it. The argument was about likelihood; a reviewer pointed out
    # the check costs nothing here, because the workflow carries no prose beyond
    # its schedule comments and so brings no false-alarm surface with it. A free
    # certainty beats a good probability.
    sources = {"README.md": readme_text}
    for path in (PLIST, WORKFLOW):
        body = _read(path)
        if body is not None:
            sources[path.name] = body
    problems = []
    for where, body in sources.items():
        wrong = sorted(cadence_claims(body) - accepted)
        if wrong:
            problems.append(
                f"cadence: {where} says {', '.join(repr(w) for w in wrong)} but both "
                f"schedulers run {' / '.join(sorted(accepted))}"
            )
    if not problems and not (cadence_claims(readme_text) & accepted):
        problems.append(
            "cadence: README.md no longer states how often it rebuilds; both "
            f"schedulers run {' / '.join(sorted(accepted))}"
        )
    return problems


def substitute(text, pattern, replacement, what):
    """Rewrite exactly one line, or fail the build.

    A silent no-op here is the failure mode that already cost 19 days of stale
    uptime: the renderer ran, matched nothing, wrote the file back unchanged
    and exited 0.
    """
    text, n = re.subn(pattern, replacement, text, count=1)
    if n != 1:
        sys.exit(f"{what}: no line matched {pattern!r} in README.md")
    return text


def resolve_os_line(readme_text):
    """The `OS:` row, read off the running Mac — or kept as-is.

    render_neofetch() also runs on the CI runner, where platform.mac_ver() is
    empty and platform.machine() answers x86_64, so deriving this
    unconditionally would let ubuntu overwrite the row with its own identity on
    every scheduled run. Same contract as USAGE and the Proxmox uptime: only the
    environment that can actually observe a value may write it, everywhere
    else the last observed one stands. Read from the neofetch image's alt text,
    where rows are joined by ALT_SEP.
    """
    if sys.platform == "darwin":
        ver = platform.mac_ver()[0]
        if ver:
            return f"OS: macOS {ver} {platform.machine()}"
    m = re.search(r"(OS: [^·\"]*?)\s*(?:·|\")", readme_text)
    return m.group(1) if m else None


def resolve_proxmox_uptime_days(readme_text):
    """Live days from the host, else the last number already rendered."""
    live = fetch_proxmox_uptime_days()
    if live is not None:
        return live
    # Prefer the neofetch line; fall back to the homelab section.
    for pat in (
        r"Homelab: Proxmox, (\d+)d up",
        r"Proxmox VE\s+(\d+)d uptime",
    ):
        m = re.search(pat, readme_text)
        if m:
            return int(m.group(1))
    return None

# Traced from the reference plush photo. The silhouette comes from a flood fill
# of the white background, so light features *inside* the cat are kept rather
# than mistaken for background; each cell then takes the 82nd percentile of its
# pixels rather than the mean, which is what makes the eyes legible — they are
# bright yellow (luminance ~225) against near-black fur, and averaging buried
# them. The whiskers are the three `-` strokes on each cheek and they are drawn
# by hand: a few pixels of white stitching inside a 28-pixel cell cannot move
# that cell's statistic far enough to change a glyph, so no sampling parameter
# recovers them. Placed one column inside the silhouette on each side so the
# outline stays closed, and mirrored about column 21.5.
# Kept as ASCII by choice now that it is drawn into an SVG rather than a code
# block: the art is the point, and the SVG only adds colour to it.
CAT = r"""
         w*aw
        m8BB8Mk              Za8BB%*
        *%B@@#akwwqpdbkkbqwmdh*@@@B&
        8%*ooo#MWWWWWWWWWWMM#oahaaB%Z
       Za*##MWWWWWW&&&&88&&&&WW#*oaaw
      q*MWWWW&&88888888888%8888&WMMMop
     oW&8WWM/M/)&%%%%%%%%%%*)&rC&888WMa
    h---*W&<>|<<(%B%%%%%%%8+<|+<(8W#---k
    #----M&&&88%%%%%%%%%%%%%%%8888M----*
    h---8bW&&&&888%%%%%%%%%888888*&8---h
     oW&fW&8&888888888888888888&&&oM8&o
      daM&&&888888888888888888888&&M#op
       h**MMW&&&&8&8&888&8&&&&&&WM#M&8M
      mhM8%%BB%%88&88&&&888%BBBBB%8%h8#
       dW88%%%88&&&8$$$$W8%88%%88&M*h&
       mM&8%BB%8&W&&$@$MW8BBB%B88&Mk
        b*&8%%%8%%8  $$BM&8888%88Ma
           M88%%%         &88%%8
""".strip("\n").splitlines()

# Glyph classes of CAT. `<>|(+` occur only in the two eye runs of row 7 and `-`
# only in the whiskers, so colouring by glyph needs no coordinates that a
# retrace would silently invalidate. The `|` in each eye is the pupil.
CAT_EYE = set("<>(+")
CAT_PUPIL = set("|")
CAT_WHISKER = set("-")

# Colours, light / dark. Sampled from the reference photo where it has one:
# the embroidered eyes average rgb(227,194,104) over the yellow pixels, the fur
# rgb(11,11,14), the whisker stitching pure white.
EYE = ("#e3c268", "#e3c268")        # photo eye yellow, both themes
PUPIL = ("#7c5cff", "#7c5cff")      # the violet slit pupil of the nyanako.com mark
FUR = ("#1f2328", "#6e7681")        # light: near the photo's black; dark: lifted
                                    # to grey, or a black cat vanishes on #0d1117
WHISKER = ("#8c959f", "#ffffff")    # dark: the photo's white stitching; light:
                                    # grey, since white on white is invisible
ACCENT = ("#8250df", "#d2a8ff")     # labels and user@host
# The row of colour blocks under a real neofetch, ANSI order.
SWATCHES = ["#1f2328", "#cf222e", "#1a7f37", "#e3c268",
            "#0969da", "#8250df", "#1b7c83", "#d0d7de"]

NEOFETCH_SVG = Path(__file__).resolve().parent.parent / "assets" / "neofetch.svg"
# Separates rows in the image's alt text, which is also where CI reads the
# last observed OS and Proxmox values back from (see resolve_*).
ALT_SEP = " · "


def _cat_row(line):
    """One CAT line as <tspan> runs, one per glyph class."""
    def cls(c):
        return ("eye" if c in CAT_EYE else "pupil" if c in CAT_PUPIL
                else "wh" if c in CAT_WHISKER else "fur")
    runs, cur, buf = [], None, ""
    for c in line:
        k = cls(c) if c != " " else cur
        if k != cur and buf:
            runs.append((cur, buf))
            buf = ""
        cur = k or "fur"
        buf += c
    if buf:
        runs.append((cur, buf))
    return "".join(f'<tspan class="{k}">{escape(s)}</tspan>' for k, s in runs)


def neofetch_svg(title, info):
    fs, lh = 14, 19                      # font size / line height, px
    cw = fs * 0.61                       # widest common monospace advance
    pad, top = 28, 44
    art_w = max(len(l) for l in CAT) * cw
    ix = pad + art_w + 3 * cw            # info column x
    rows = max(len(CAT), len(info) + 2)
    sw_y = top + (len(info) + 1) * lh
    width = round(ix + max(len(l) for l in info) * cw + pad)
    height = round(top + (rows - 1) * lh + pad)

    (el, ed), (pl, pd), (fl, fd), (wl, wd), (al, ad) = EYE, PUPIL, FUR, WHISKER, ACCENT
    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" role="img" aria-label="neofetch">',
        f"""<style>
  text {{ font: {fs}px ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
         fill: #1f2328; white-space: pre; }}
  .frame {{ fill: #ffffff; stroke: #d0d7de; }}
  .ttl {{ fill: #ffffff; }}
  .eye {{ fill: {el}; font-weight: 700; }} .pupil {{ fill: {pl}; font-weight: 700; }} .fur {{ fill: {fl}; }} .wh {{ fill: {wl}; }}
  .k, .u {{ fill: {al}; font-weight: 700; }}
  .m {{ fill: #59636e; }}
  @media (prefers-color-scheme: dark) {{
    text {{ fill: #f0f6fc; }}
    .frame {{ fill: #0d1117; stroke: #3d444d; }}
    .ttl {{ fill: #0d1117; }}
    .fur {{ fill: {fd}; }} .wh {{ fill: {wd}; }} .eye {{ fill: {ed}; }} .pupil {{ fill: {pd}; }}
    .k, .u {{ fill: {ad}; }}
    .m {{ fill: #9198a1; }}
  }}
</style>""",
        f'<rect class="frame" x="1" y="10" width="{width - 2}" height="{height - 11}" rx="10"/>',
    ]
    tw = (len(title) + 2) * cw
    out.append(f'<rect class="ttl" x="{pad - cw:g}" y="2" width="{tw:g}" height="16"/>')
    out.append(f'<text class="m" x="{pad:g}" y="15">{escape(title)}</text>')
    for i, line in enumerate(CAT):
        out.append(f'<text x="{pad:g}" y="{top + i * lh}" xml:space="preserve">{_cat_row(line)}</text>')
    for i, line in enumerate(info):
        y = top + i * lh
        if i == 0:
            u, _, h = line.partition("@")
            body = f'<tspan class="u">{escape(u)}</tspan>@<tspan class="u">{escape(h)}</tspan>'
        elif ": " in line:
            k, _, v = line.partition(": ")
            body = f'<tspan class="k">{escape(k)}</tspan>: {escape(v)}'
        else:
            body = f'<tspan class="m">{escape(line)}</tspan>'
        out.append(f'<text x="{ix:g}" y="{y}" xml:space="preserve">{body}</text>')
    for j, c in enumerate(SWATCHES):
        out.append(f'<rect x="{ix + j * 3 * cw:g}" y="{sw_y:g}" width="{3 * cw:g}" height="{lh - 3}" fill="{c}"/>')
    out.append("</svg>")
    return "\n".join(out) + "\n"


def render_neofetch(proxmox_days=None, os_line=None):
    all_repos = gh(f"users/{USER}/repos?per_page=100&type=owner") or []
    sources = [r for r in all_repos if not r["fork"]]
    stars = sum(r["stargazers_count"] for r in sources)
    if not stars:
        return None
    STATS.update(stars=stars, repos=len(sources))

    now = datetime.now(timezone.utc).date()
    title = "nanako@taiwan"

    uptime = []
    if BIRTH:
        born = datetime.fromisoformat(BIRTH).date()
        age = now.year - born.year - ((now.month, now.day) < (born.month, born.day))
        uptime = [f"Uptime: {age} years"]

    if proxmox_days is not None:
        homelab = f"Homelab: Proxmox, {proxmox_days}d up, 0 open ports"
    else:
        # No live read and nothing preserved — still true without a fake number.
        homelab = "Homelab: Proxmox, 0 open ports"

    info = [
        title,
        "─" * len(title),
        "Name: Nanako, or Nyanako",
        "Pronouns: she / her",
        *([os_line] if os_line else []),
        "Host: MacBook Pro (M6, 2026), 32GB / 1TB",
        "Kernel: SRE, platform & DevSecOps",
        *uptime,
        f"Install Date: {JOINED} (github.com)",
        f"Packages: {len(sources)} sources (git), {stars:,} stars",
        "Shell: zsh + powerlevel10k",
        "DE: coralline (Claude Code statusline)",
        homelab,
        "CPU: Rust, Swift, Python, Ansible, K8s",
        "Locale: zh_TW.UTF-8 (English via translator)",
        "",
        "Now: no roadmap. What I ship, I maintain.",
    ]

    NEOFETCH_SVG.parent.mkdir(exist_ok=True)
    NEOFETCH_SVG.write_text(neofetch_svg(title, info))
    alt = ALT_SEP.join(l for l in info if l and not l.startswith("─"))
    return (f'<p align="center"><img src="assets/neofetch.svg" '
            f'alt="{escape(alt)}" width="100%"></p>')


def main():
    text = README.read_text()
    proxmox_days = resolve_proxmox_uptime_days(text)
    os_line = resolve_os_line(text)
    projects, problems = render_projects()
    for name, body in (
        ("NEOFETCH", render_neofetch(proxmox_days, os_line)),
        ("PROJECTS", projects),
        ("NOW", render_now()),
        ("USAGE", render_usage()),
    ):
        if body:
            text = replace_block(text, name, body)
    # The homelab panel stays prose in README.md and only its numbers are
    # rewritten here. Generating the whole block would drag the curated service
    # lists into this file, where they are harder to read and to edit.
    if proxmox_days is not None:
        text = substitute(
            text,
            r"(Proxmox VE\s+)\d+d uptime",
            rf"\g<1>{proxmox_days}d uptime",
            "Proxmox uptime",
        )
    ha = fetch_homeassistant_counts()
    if ha:
        text = substitute(
            text,
            r"(Home Assistant\s+)\d+ integrations · \d+ entities · \d+ devices",
            rf"\g<1>{ha[0]} integrations · {ha[1]} entities · {ha[2]} devices",
            "Home Assistant counts",
        )
    cf = fetch_cloudflare_counts()
    if cf:
        text = substitute(
            text,
            r"(Cloudflare Tunnel \+ Access · )\d+ tunnels · \d+ ZTNA apps",
            rf"\g<1>{cf[0]} tunnels · {cf[1]} ZTNA apps",
            "Cloudflare counts",
        )
    text = re.sub(
        r"(last sync: )[\d-]+", lambda m: m.group(1) + datetime.now(timezone.utc).strftime("%Y-%m-%d"), text
    )
    README.write_text(text)
    # Only a run that read both the totals and the table writes the file; a
    # partial one keeps the last full set rather than publishing gaps.
    if "stars" in STATS and STATS.get("projects"):
        STATS["updated"] = datetime.now(ZoneInfo("Asia/Taipei")).date().isoformat()
        STATS_JSON.write_text(json.dumps(STATS, ensure_ascii=False, indent=1, sort_keys=True) + "\n")

    # Reported after the write, deliberately. These findings are about prose a
    # person has to edit, not about the generated blocks — freezing the star
    # counter until someone rewords a blurb would punish the wrong thing. So the
    # page still gets its fresh data and the run still ends non-zero, which is
    # the only channel here that actually reaches anyone: a red Actions run sends
    # mail. Both callers are set up to commit the fresh page anyway and then
    # carry the failure outward (readme.yml's commit step is `if: always()`,
    # sync-local.sh keeps the exit code and reports it at the end).
    problems += cadence_report(text)
    if problems:
        print(
            "\n".join(
                ["update_readme: the page says things its sources no longer say:", *problems]
            ),
            file=sys.stderr,
        )
        sys.exit(1)


if __name__ == "__main__":
    main()
