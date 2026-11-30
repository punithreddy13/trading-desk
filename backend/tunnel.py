"""Cloudflare quick tunnel: public URL on every start, posted to Slack/Discord.

Enabled with TUNNEL=true in .env. Spawns `cloudflared tunnel --url ...`,
parses the random trycloudflare.com URL, logs it to the audit trail, and posts
the tokenized link to every webhook that is set:

    SLACK_WEBHOOK_URL    Slack incoming webhook
    DISCORD_WEBHOOK_URL  Discord channel webhook (Server Settings > Integrations)

Set one or both. The link embeds DASH_TOKEN — anyone holding it has FULL
control of the dashboard, so treat the channel like a password vault. Rotate by
deleting DASH_TOKEN from .env.

Discord gets an embed rather than plain content on purpose: Discord does not
render markdown links in `content`, and a bare URL there is unfurled by
Discord's crawler — which would fetch the tokenized link. Embed descriptions
render the link and are not unfurled.
"""
import json
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.request

from . import database as db

URL_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com")
state = {"url": None, "proc": None}

MAX_STARTS = 4  # initial start + restarts if the tunnel drops


def _find_cloudflared():
    p = shutil.which("cloudflared")
    if p:
        return p
    for cand in (
        os.path.expandvars(r"%ProgramFiles%\cloudflared\cloudflared.exe"),
        os.path.expandvars(r"%ProgramFiles(x86)%\cloudflared\cloudflared.exe"),
        os.path.expandvars(r"%LocalAppData%\Microsoft\WinGet\Links\cloudflared.exe"),
    ):
        if os.path.exists(cand):
            return cand
    return None


DESK_NAME = os.environ.get("DESK_NAME", "Prop Desk")


def _post_json(hook, payload):
    req = urllib.request.Request(
        hook, data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json",
                 "User-Agent": "prop-desk-tunnel/1.0"})
    urllib.request.urlopen(req, timeout=10)


def _notify_slack(link):
    hook = os.environ.get("SLACK_WEBHOOK_URL", "").strip()
    if not hook:
        return False
    _post_json(hook, {"text": (
        f":shield: *{DESK_NAME} is up*\n"
        f"<{link}|Open dashboard>\n"
        "_Sign-in needs the dashboard password (DASH_PASSWORD in .env)._")})
    db.log_event("tunnel_slack_sent", "Public URL posted to Slack.", severity="info")
    return True


def _notify_discord(link):
    hook = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
    if not hook:
        return False
    _post_json(hook, {
        "username": DESK_NAME,
        "embeds": [{
            "title": f"\U0001f6e1️ {DESK_NAME} is up",
            "description": (f"[Open dashboard]({link})\n\n"
                            "*Sign-in needs the dashboard password "
                            "(DASH_PASSWORD in .env).*"),
            "color": 0x2F81F7,
        }],
    })
    db.log_event("tunnel_discord_sent", "Public URL posted to Discord.", severity="info")
    return True


def _notify(url):
    """Post the tokenized link to every configured channel. A failure on one
    must not stop the other -- and neither may stop the tunnel itself."""
    link = url      # no secret in the link: the dashboard asks for DASH_PASSWORD
    sent = []
    for name, fn in (("slack", _notify_slack), ("discord", _notify_discord)):
        try:
            if fn(link):
                sent.append(name)
        except Exception as e:
            db.log_event(f"tunnel_{name}_failed", f"{name} webhook failed: {e}",
                         severity="warning")
    if not sent:
        db.log_event("tunnel_notify_skipped",
                     "Neither SLACK_WEBHOOK_URL nor DISCORD_WEBHOOK_URL is set in "
                     ".env — public URL is only in this log and the server console.",
                     severity="info")


def _run(exe, port):
    for attempt in range(MAX_STARTS):
        try:
            proc = subprocess.Popen(
                [exe, "tunnel", "--url", f"http://127.0.0.1:{port}",
                 "--no-autoupdate"],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, bufsize=1,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            state["proc"] = proc
            for line in proc.stdout:
                m = URL_RE.search(line)
                if m and state["url"] != m.group(0):
                    state["url"] = m.group(0)
                    print(f"[tunnel] PUBLIC URL: {state['url']}", flush=True)
                    db.log_event(
                        "tunnel_up",
                        f"Public URL live: {state['url']} (password required for access)",
                        severity="warning", details={"url": state["url"]})
                    _notify(state["url"])   # handles its own errors per channel
            proc.wait()
        except Exception as e:
            db.log_event("tunnel_error", f"tunnel failed: {e}", severity="warning")
        state["url"] = None
        if attempt < MAX_STARTS - 1:
            db.log_event("tunnel_down",
                         f"Tunnel exited — restarting ({attempt + 1}/{MAX_STARTS - 1})",
                         severity="warning")
            time.sleep(5 * (attempt + 1))
    db.log_event("tunnel_down", "Tunnel stopped (restart budget exhausted). "
                 "Restart the dashboard for a new public URL.", severity="warning")


def _close_leftovers(port):
    """Close tunnels a previous run of this desk left behind.

    A desk that is killed (not shut down) never runs stop(), so its cloudflared keeps going
    and keeps an old public link to this port alive. 2026-11-11: eight of them had piled up
    on the main desk after a day of restarts. Nothing else can serve this port while we hold
    it, so any cloudflared pointing at it that we did not start is one of those."""
    try:
        import psutil
    except Exception:
        return 0
    target = re.compile(rf"--url\s+https?://(127\.0\.0\.1|localhost):{int(port)}(?!\d)")
    me, closed = os.getpid(), []
    for p in psutil.process_iter(["pid", "name", "ppid", "cmdline"]):
        try:
            if (p.info.get("name") or "").lower() != "cloudflared.exe" or p.info.get("ppid") == me:
                continue
            if not target.search(" ".join(p.info.get("cmdline") or [])):
                continue
            p.terminate()
            closed.append(p.info["pid"])
        except Exception:
            continue
    if closed:
        db.log_event("tunnel_cleanup", f"Closed {len(closed)} old tunnel(s) left by an earlier run "
                     f"of this desk (their old links stop working): pid {', '.join(map(str, closed))}",
                     severity="info")
    return len(closed)


def start(port=8808):
    if os.environ.get("TUNNEL", "false").strip().lower() != "true":
        return
    _close_leftovers(port)
    exe = _find_cloudflared()
    if not exe:
        db.log_event(
            "tunnel_error",
            "cloudflared not found. Install with: winget install Cloudflare.cloudflared "
            "— then restart the dashboard.", severity="warning")
        print("[tunnel] cloudflared not found — no public URL. "
              "Install: winget install Cloudflare.cloudflared", flush=True)
        return
    threading.Thread(target=_run, args=(exe, port), daemon=True,
                     name="cf-tunnel").start()


def stop():
    p = state.get("proc")
    if p and p.poll() is None:
        p.terminate()
