"""Add an MT5 account from the dashboard ("+ Add account" in the account drop-down).

One MT5 terminal can only be logged into one account, so a new account gets its OWN terminal:
a portable copy of the broker's installed terminal (Exness: "MetaTrader 5 EXNESS", Vantage:
"Vantage Markets MT5 Terminal") in <home>\\MT5-<Broker>-<n>. "MT5" is MetaQuotes' own plain
"MetaTrader 5": it logs into ANY broker (FundingPips, BlueGuardian, IC Markets ...) and is copied to
<home>\\MT5-Terminal-<n>. Then:

  * this PC (trading-desk): a desk is created for it -- start_<name>.bat, an accounts.json entry
    (the drop-down), a line in start_all_desks.bat (starts at login), its own data<id> folder --
    and started right away. MONITOR-ONLY (DESK_READ_ONLY=1) unless the user asked for trading,
    and ALLOW_LIVE_TRADING is always false: nothing can trade real money from a new desk.
  * a Trading Desk Kit PC (deskctl.py next to app\\): only the terminal copy; the kit's watcher
    adds and starts the desk itself within a minute of the first login.

The terminal is opened (/portable) so the user can log in. The desk never sees or stores the MT5
password: the user types it into MT5's own login window.
"""
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent          # trading-desk (or the kit's app folder)
KIT_MODE = (ROOT.parent / "deskctl.py").is_file()
BROKERS = {"Exness": "exness", "Vantage": "vantage"}
GENERIC = "MT5"            # plain MetaQuotes MetaTrader 5 (Program Files\MetaTrader 5): any broker
COPY_PREFIX = {"Exness": "Exness", "Vantage": "Vantage", GENERIC: "Terminal"}   # <home>\MT5-<prefix>-<n>
RESERVED_PORTS = {8821}                                  # the Futures Desk
FIRST_PORT = 8819
_lock = threading.Lock()


def _program_dirs():
    roots = {os.environ.get("ProgramFiles", r"C:\Program Files"), os.environ.get("ProgramW6432", ""),
             os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")}
    out = []
    for r in filter(None, roots):
        p = Path(r)
        if p.is_dir():
            out += [d for d in p.iterdir() if (d / "terminal64.exe").is_file()]
    return out


def templates():
    """{broker: installed terminal folder} for the brokers whose terminal is installed here.
    Only clean installs (Program Files): their logins live in AppData, never in the folder."""
    dirs = _program_dirs()
    out = {}
    for name, key in BROKERS.items():
        hit = [d for d in dirs if key in d.name.lower()]
        if hit:
            out[name] = str(sorted(hit, key=lambda d: len(d.name))[0])
    # exactly "MetaTrader 5" -- not "MetaTrader 5 EXNESS" or another broker's branded build
    gen = [d for d in dirs if re.fullmatch(r"meta\s*trader\s*5", d.name.strip().lower())]
    if gen:
        out[GENERIC] = str(gen[0])
    return out


def _safe_name(name, broker):
    n = re.sub(r"\s+", " ", re.sub(r"[^A-Za-z0-9 #._-]", "", (name or "").strip()))[:30].strip()
    return n or f"{broker} #2"


def _accounts_file():
    return ROOT / "accounts.json"


def _accounts():
    try:
        return json.loads(_accounts_file().read_text(encoding="utf-8-sig"))
    except Exception:  # noqa: BLE001
        return []


def _port_free(p):
    with socket.socket() as s:
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", p)) != 0


def _next_port(used):
    p = FIRST_PORT
    while p in used or p in RESERVED_PORTS or not _port_free(p):
        p += 1
    return p


def _copy_terminal(src, broker):
    home = Path.home()
    tag = COPY_PREFIX.get(broker, broker)
    n = 2
    while (home / f"MT5-{tag}-{n}").exists():
        n += 1
    dst = home / f"MT5-{tag}-{n}"
    # program files only: no price history (Bases), logs or tester data -- MT5 rebuilds them
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns("Bases", "logs", "Tester", "*.log"))
    return dst / "terminal64.exe"


def open_terminal(exe):
    """Show the new terminal (portable) so the user can log in."""
    si = subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    si.wShowWindow = 1
    subprocess.Popen([str(exe), "/portable"], cwd=str(Path(exe).parent), startupinfo=si,
                     creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP,
                     close_fds=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _crlf(text):
    return text.strip("\n").replace("\r\n", "\n").replace("\n", "\r\n") + "\r\n"


def _make_desk(name, exe, read_only):
    accs = _accounts()
    ids = [int(a["id"]) for a in accs if str(a.get("id", "")).isdigit()]
    aid = max(ids or [1]) + 1
    port = _next_port({int(a.get("port", 0)) for a in accs})
    slug = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_") or f"desk{aid}"
    bat = ROOT / f"start_{slug}.bat"
    if bat.exists():
        bat = ROOT / f"start_{slug}_{aid}.bat"
    data = ROOT / f"data{aid}"
    env = {"DESK_READ_ONLY": "1" if read_only else "0", "ALLOW_LIVE_TRADING": "false",
           "DESK_PORT": str(port), "DESK_DATA_DIR": str(data), "DESK_NAME": name,
           "MT5_TERMINAL_PATH": str(exe), "MT5_PORTABLE": "1", "TUNNEL": "false"}
    bat.write_bytes(_crlf(f"""
@echo off
rem Desk "{name}", added from the dashboard (+ Add account). Its own portable terminal:
rem {exe}
rem {"MONITOR-ONLY: DESK_READ_ONLY=1 blocks every order / close / modify." if read_only else "Trading from the desk allowed (demo); ALLOW_LIVE_TRADING=false still blocks real money."}
cd /d "%~dp0"
set DESK_READ_ONLY={env["DESK_READ_ONLY"]}
set ALLOW_LIVE_TRADING=false
set DESK_PORT={port}
set DESK_DATA_DIR=%~dp0data{aid}
set DESK_NAME={name}
set MT5_TERMINAL_PATH={exe}
set MT5_PORTABLE=1
set TUNNEL=false
echo Starting {name} desk on http://127.0.0.1:{port} ...
python -m uvicorn backend.main:app --host 127.0.0.1 --port {port}
pause
""").encode("utf-8"))
    accs.append({"id": str(aid), "name": name, "port": port})
    tmp = _accounts_file().with_suffix(".tmp")
    tmp.write_text(json.dumps(accs, indent=2), encoding="utf-8")
    os.replace(tmp, _accounts_file())
    allf = ROOT / "start_all_desks.bat"
    if allf.is_file():
        line = (f'netstat -ano | findstr /R /C:":{port} .*LISTENING" >nul || '
                f'start "{name} desk" /min cmd /c {bat.name}')
        txt = allf.read_bytes().decode("utf-8", "replace")
        if bat.name not in txt:
            allf.write_bytes((txt.rstrip("\r\n") + "\r\n" + line + "\r\n").encode("utf-8"))
    # start it now, detached from this desk (it keeps running if this desk restarts)
    data.mkdir(parents=True, exist_ok=True)
    penv = dict(os.environ)
    penv.update(env)
    for k in ("HOTNEWS_ALERTS",):
        penv.pop(k, None)
    log = open(data / "desk.log", "ab")
    subprocess.Popen([sys.executable, "-m", "uvicorn", "backend.main:app", "--host", "127.0.0.1", "--port", str(port)],
                     cwd=str(ROOT), env=penv, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                     creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP | 0x08000000)
    return {"id": str(aid), "port": port, "bat": bat.name}


# ---------------- remove an account ("- Remove an account" in the drop-down) ----------------
# Takes a desk out of the list and stops it. Nothing happens to the trading account itself (open
# trades stay open at the broker). Its start .bat and data folder (journal, reports) are MOVED to
# removed\<time>-<id>-<name>\, not deleted. Its MT5 terminal is deleted only when asked AND it is
# a copy this button made (<home>\MT5-Exness-<n> / MT5-Vantage-<n> / MT5-Terminal-<n>): never an
# installed terminal.
COPY_RE = re.compile(r"^MT5-(Exness|Vantage|Terminal)-\d+$", re.I)
NO_WINDOW = 0x08000000


def _read(p):
    try:
        return Path(p).read_bytes().decode("utf-8", "replace")
    except OSError:
        return ""


def _kit_desks():
    try:
        return json.loads((ROOT.parent / "desks.json").read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {"desks": []}


def _bat_for(port):
    """The start_*.bat that runs the desk on `port` (this PC's layout; the kit has none)."""
    for b in sorted(ROOT.glob("start_*.bat")):
        if b.name.lower() == "start_all_desks.bat":
            continue
        t = _read(b)
        if re.search(rf"--port\s+{port}\b", t) or re.search(rf"^\s*set\s+DESK_PORT={port}\s*$", t, re.M | re.I):
            return b
    return None


def _console_title(bat_name, fallback):
    """The window title start_all_desks.bat gives this .bat ("Trading desk #3"), so a desk started from
    the page looks the same in the taskbar as one started by start_all."""
    m = re.search(rf'start\s+"([^"]+)"\s+/min\s+cmd\s+/c\s+"?[^"\r\n]*?{re.escape(bat_name)}"?', _read(ROOT / "start_all_desks.bat"),
                  re.I)
    return m.group(1) if m else fallback


def _launch_bat(bat, title):
    """start "<title>" /min cmd /c <bat>: its own minimised console window, exactly like
    start_all_desks.bat. Not a child of this desk: it keeps running if this desk stops."""
    # ".\name.bat" from its own folder (as start_all does, but explicit): no quoting of a path with spaces,
    # and it runs even where NoDefaultCurrentDirectoryInExePath stops cmd finding a bare name in its folder
    env = {k: v for k, v in os.environ.items() if k.upper() != "NODEFAULTCURRENTDIRECTORYINEXEPATH"}
    subprocess.Popen(["cmd.exe", "/c", "start", title, "/min", "cmd", "/c", ".\\" + Path(bat).name],
                     cwd=str(Path(bat).parent), env=env, creationflags=NO_WINDOW, stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)


def start_desk(port, name):
    """Start the desk of an account in the list ("Start desk" on the page) with its own start_*.bat,
    when nothing answers on its port yet."""
    if KIT_MODE:
        raise ValueError("On a Trading Desk Kit computer the kit starts its desks itself: start the kit "
                         "(Start Trading Desk) instead.")
    if not _port_free(port):
        return {"ok": True, "already": True, "port": port, "msg": f"The {name} desk is already running."}
    bat = _bat_for(port)
    if not bat:
        raise ValueError(f"No start_*.bat for port {port} in {ROOT}, so it can't be started from here.")
    title = _console_title(bat.name, f"{name} desk")
    _launch_bat(bat, title)
    return {"ok": True, "port": port, "bat": bat.name, "title": title,
            "msg": f"Starting the {name} desk ({bat.name}) in its own window on the PC…"}


def start_futures_desk(port):
    """The Futures Desk (../futures-desk/start_futures_desk.bat), when it isn't running."""
    if not _port_free(port):
        return {"ok": True, "already": True, "msg": "The Futures Desk is already running."}
    bat = ROOT.parent / "futures-desk" / "start_futures_desk.bat"
    if not bat.is_file():
        raise ValueError(f"start_futures_desk.bat not found next to this desk ({bat.parent}).")
    _launch_bat(bat, _console_title(bat.name, "Futures desk"))
    return {"ok": True, "bat": bat.name, "msg": "Starting the Futures Desk in its own window on the PC…"}


def _bat_var(text, var):
    m = re.search(rf'^\s*set\s+"?{var}=([^\r\n"]*)', text, re.M | re.I)
    return m.group(1).strip() if m else None


def is_copy(terminal):
    """True only for a terminal this button copied: <home>\\MT5-<Exness|Vantage|Terminal>-<n>\\terminal64.exe."""
    if not terminal:
        return False
    p = Path(terminal)
    try:
        return (p.name.lower() == "terminal64.exe" and COPY_RE.match(p.parent.name) is not None
                and p.parent.parent.resolve() == Path.home().resolve())
    except OSError:
        return False


def _dir_mb(d):
    tot = 0
    for r, _dirs, files in os.walk(d):
        for f in files:
            try:
                tot += os.path.getsize(os.path.join(r, f))
            except OSError:
                pass
    return round(tot / 1e6)


def desk_info(a):
    """Where an account's desk lives: its .bat, data folder and MT5 terminal."""
    port = int(a.get("port", 0))
    info = {"bat": None, "data": None, "terminal": None}
    if KIT_MODE:
        d = next((x for x in _kit_desks().get("desks", []) if int(x.get("port", 0)) == port), None)
        if d:
            info["terminal"] = d.get("terminal")
            info["data"] = str(ROOT.parent / "data" / f"desk{d['id']}")
    else:
        bat = _bat_for(port)
        if bat:
            t = _read(bat)
            info["bat"] = bat.name
            info["terminal"] = _bat_var(t, "MT5_TERMINAL_PATH")
            dd = (_bat_var(t, "DESK_DATA_DIR") or "").replace("%~dp0", str(ROOT) + os.sep)
            # only a desk's own data<n> folder inside trading-desk -- never Main's data\
            if dd and re.fullmatch(r"data\d+", Path(dd).name) and Path(dd).parent.resolve() == ROOT.resolve():
                info["data"] = dd
    info["terminal_copy"] = is_copy(info["terminal"])
    info["terminal_mb"] = _dir_mb(Path(info["terminal"]).parent) if info["terminal_copy"] \
        and Path(info["terminal"]).is_file() else 0
    return info


def _listen_pids(port):
    try:
        import psutil
        return {c.pid for c in psutil.net_connections("tcp")
                if c.status == psutil.CONN_LISTEN and c.laddr and c.laddr.port == port and c.pid}
    except Exception:  # noqa: BLE001 -- no psutil: netstat
        out = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True, text=True,
                             creationflags=NO_WINDOW).stdout
        return {int(p[4]) for p in (ln.split() for ln in out.splitlines())
                if len(p) >= 5 and p[3].upper() == "LISTENING" and p[1].endswith(f":{port}") and p[4].isdigit()}


def _kill(pid, force=True):
    subprocess.run(["taskkill", "/PID", str(pid)] + (["/F"] if force else []),
                   capture_output=True, creationflags=NO_WINDOW)


def _stop_desk(port, bat):
    """Stop the desk on `port`, plus the console window that runs its .bat (it would sit on
    "Press any key"). Only processes that are provably that desk: never this desk or its parents."""
    me = {os.getpid()}
    try:
        import psutil
        p = psutil.Process()
        me |= {x.pid for x in p.parents()}
    except Exception:  # noqa: BLE001
        psutil = None
    pids = _listen_pids(port) - me
    victims = list(pids)
    if psutil:
        for pid in pids:
            try:
                for par in psutil.Process(pid).parents():
                    cmd = " ".join(par.cmdline()).lower()
                    nm = par.name().lower()
                    ours = (nm.startswith("python") and f"--port {port}" in cmd) or \
                           (nm == "cmd.exe" and bat and bat.lower() in cmd)
                    if not ours or par.pid in me:
                        break
                    victims.append(par.pid)
            except Exception:  # noqa: BLE001
                pass
    for pid in victims:
        _kill(pid)
    for _ in range(40):                       # wait until it lets go of the port (and its files)
        if not _listen_pids(port):
            break
        threading.Event().wait(0.25)
    return bool(pids)


def _close_terminal(exe):
    """Close MT5 started from exactly `exe`: politely first (it saves its settings), then forced."""
    want = os.path.normcase(os.path.abspath(exe))
    try:
        import psutil

        def pids():
            return [p.pid for p in psutil.process_iter(["name", "exe"])
                    if (p.info.get("name") or "").lower() == "terminal64.exe" and p.info.get("exe")
                    and os.path.normcase(os.path.abspath(p.info["exe"])) == want]
    except Exception:  # noqa: BLE001 -- no psutil: the folder delete below fails if it is open
        return
    for pid in pids():
        _kill(pid, force=False)
    for i in range(60):
        left = pids()
        if not left:
            return
        if i == 40:
            for pid in left:
                _kill(pid)
        threading.Event().wait(0.25)


def _rmtree(d):
    def onerr(func, path, _exc):
        try:
            os.chmod(path, 0o666)
            func(path)
        except OSError:
            pass
    kw = {"onexc": onerr} if sys.version_info >= (3, 12) else {"onerror": onerr}
    for _ in range(8):
        shutil.rmtree(d, **kw)
        if not Path(d).exists():
            return True
        threading.Event().wait(0.5)
    return not Path(d).exists()


def _move(src, dst_dir):
    src = Path(src)
    if not src.exists():
        return None
    for _ in range(12):                       # a desk that was just stopped may still hold its db a moment
        try:
            return str(shutil.move(str(src), str(dst_dir / src.name)))
        except OSError:
            threading.Event().wait(0.5)
    return None


def _kit_unlist(port, drop):
    """Kit: the watcher re-adds any logged-in terminal it doesn't know, so a removed desk stays in
    desks.json switched off -- unless its terminal is deleted too, then the entry goes."""
    f = ROOT.parent / "desks.json"
    cfg = _kit_desks()
    keep = []
    for d in cfg.get("desks", []):
        if int(d.get("port", 0)) == port:
            if drop:
                continue
            d["enabled"] = False
            d["note"] = "removed from the dashboard " + time.strftime("%Y-%m-%d %H:%M")
        keep.append(d)
    cfg["desks"] = keep
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    os.replace(tmp, f)
    return [{"id": d["id"], "name": d["name"], "port": d["port"]} for d in keep if d.get("enabled")]


def remove(aid, delete_terminal=False, host_port=None):
    accs = _accounts()
    a = next((x for x in accs if str(x.get("id")) == str(aid)), None)
    if not a:
        raise ValueError("That account is not in the list any more. Reload the page.")
    port = int(a.get("port", 0))
    if host_port and port == int(host_port):
        raise ValueError(f'"{a.get("name")}" is the desk serving this page, so it can\'t remove itself.')
    info = desk_info(a)
    if delete_terminal and not info["terminal_copy"]:
        raise ValueError("Its MT5 terminal is not a copy made by + Add account, so it is never deleted from here.")
    if not _lock.acquire(blocking=False):
        raise ValueError("Another account is being added or removed right now. Wait a moment.")
    try:
        name = a.get("name") or f"Account {aid}"
        slug = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_") or "desk"
        arch = ROOT / "removed" / f"{time.strftime('%Y%m%d-%H%M%S')}-{aid}-{slug}"
        arch.mkdir(parents=True, exist_ok=True)
        # 1. out of the drop-down (and, in the kit, out of the watcher's restart list)
        rest = [x for x in accs if x is not a]
        if KIT_MODE:
            rest = _kit_unlist(port, drop=delete_terminal)
        tmp = _accounts_file().with_suffix(".tmp")
        tmp.write_text(json.dumps(rest, indent=2), encoding="utf-8")
        os.replace(tmp, _accounts_file())
        # 2. out of start_all_desks.bat (this PC)
        allf = ROOT / "start_all_desks.bat"
        if info["bat"] and allf.is_file():
            lines = _read(allf).splitlines()
            pat = re.compile(rf'cmd /c "?{re.escape(info["bat"])}"?\s*$', re.I)
            kept = [ln for ln in lines if not pat.search(ln)]
            if len(kept) != len(lines):
                allf.write_bytes(("\r\n".join(kept) + "\r\n").encode("utf-8"))
        # 3. stop the desk
        was_running = _stop_desk(port, info["bat"])
        # 4. keep its .bat and data (journal, reports) in removed\, with a note of what it was
        moved = {"bat": _move(ROOT / info["bat"], arch) if info["bat"] else None,
                 "data": _move(info["data"], arch) if info["data"] else None}
        # 5. its own terminal copy, only when asked
        term_deleted = False
        if delete_terminal and is_copy(info["terminal"]):
            _close_terminal(info["terminal"])
            term_deleted = _rmtree(Path(info["terminal"]).parent)
        (arch / "account.json").write_text(json.dumps(
            {"account": a, **info, "removed_at": time.strftime("%Y-%m-%d %H:%M:%S"), "moved": moved,
             "terminal_deleted": term_deleted}, indent=2), encoding="utf-8")
    finally:
        _lock.release()
    return {"ok": True, "name": name, "port": port, "was_running": was_running, "archive": str(arch),
            "data_kept": bool(moved["data"]), "terminal": info["terminal"],
            "terminal_deleted": term_deleted,
            "terminal_left": bool(delete_terminal and not term_deleted)}


def add(broker, name, read_only=True):
    tpl = templates()
    if broker not in tpl:
        if broker == GENERIC:
            raise ValueError("MetaTrader 5 (MetaQuotes' own, any broker) is not installed on this computer. "
                             "Install it from metatrader5.com first (it goes into Program Files\\MetaTrader 5), "
                             "then try again.")
        raise ValueError(f"No {broker} MT5 terminal is installed on this computer. Install it from {broker}'s "
                         f"website first (it goes into Program Files), then try again.")
    name = _safe_name(name, broker)
    if any((a.get("name") or "").lower() == name.lower() for a in _accounts()):
        raise ValueError(f'There is already an account called "{name}". Pick another name.')
    if not _lock.acquire(blocking=False):
        raise ValueError("Another account is being added right now. Wait a moment.")
    try:
        exe = _copy_terminal(tpl[broker], broker)
        desk = None if KIT_MODE else _make_desk(name, exe, read_only)
        open_terminal(exe)
    finally:
        _lock.release()
    return {"ok": True, "name": name, "broker": broker, "terminal": str(exe), "kit": KIT_MODE,
            "read_only": read_only, **(desk or {})}
