"""Opt-in Windows VPS maintenance. No database writes or Telegram menu changes."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

BOT_TASK = "TG-Index-Bot-VPS"
APP_TASK = "TG-SOUSOU-MiniApp-VPS"
PORT = 8766
ROOT = Path(__file__).resolve().parent.parent
RETENTION = 14
BACKUP_RE = re.compile(r"daily_\d{8}T\d{12}Z")
PG_KEYS = {"host":"PGHOST", "hostaddr":"PGHOSTADDR", "port":"PGPORT",
           "dbname":"PGDATABASE", "user":"PGUSER", "password":"PGPASSWORD",
           "sslmode":"PGSSLMODE", "sslrootcert":"PGSSLROOTCERT",
           "sslcert":"PGSSLCERT", "sslkey":"PGSSLKEY",
           "connect_timeout":"PGCONNECT_TIMEOUT", "application_name":"PGAPPNAME"}
PROGRAM_FILES = ("bot.py", "database.py", "data.json", "requirements.txt",
                 "start_bot.ps1", "start_miniapp.ps1", "directory_navigation.py",
                 "group_auto_moderation.py", "group_moderation.py", "link_checker.py",
                 "resource_approval.py", "resource_approval_github_store.py", "resource_approval_store.py",
                 "resource_catalog.py", "resource_approvals.json")
MINIAPP_FILES = ("server.py", "commerce.py", "operations.py", "resources_workflow.py",
                 "app.js", "index.html", "style.css", "README.md", "maintenance.py",
                 "install_maintenance.ps1", "test_miniapp.py", "test_maintenance.py")


def utc_stamp():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def safe_json(path, value):
    """Replace state atomically; not used for the database itself."""
    path = Path(path)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                     delete=False) as f:
        tmp = Path(f.name)
        json.dump(value, f, ensure_ascii=True)
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def append_log(directory, operation, record):
    path = directory / (operation + "-" + datetime.now(timezone.utc).strftime("%Y%m%d") + ".jsonl")
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"time":utc_stamp(), **record}, ensure_ascii=True) + "\n")


def ps(command):
    r = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],
                       text=True, encoding="utf-8", errors="replace", capture_output=True, timeout=30)
    if r.returncode:
        raise RuntimeError("Windows task query failed")
    return r.stdout.strip()


def windows_state():
    script = ("$ErrorActionPreference='Stop'; "
              "$b=Get-ScheduledTask -TaskName '" + BOT_TASK + "'; "
              "$a=Get-ScheduledTask -TaskName '" + APP_TASK + "'; "
              "if (@($b).Count -ne 1 -or @($a).Count -ne 1) {throw 'Ambiguous tasks'}; "
              "$t=[bool](Get-Process cloudflared -ErrorAction SilentlyContinue); "
              "@{bot=[string]$b.State;miniapp=[string]$a.State;tunnel_running=$t}|ConvertTo-Json -Compress")
    data = json.loads(ps(script))
    if not isinstance(data, dict):
        raise ValueError("Invalid task status")
    return data


def validated_https(url):
    u = urlsplit(url)
    if (u.scheme != "https" or not u.hostname or u.username or u.password
            or u.port not in (None,443) or u.path not in ("", "/") or u.query or u.fragment):
        raise ValueError("HTTPS origin only")
    # Only explicit operator-provided Quick Tunnel origins are accepted here.
    if not re.fullmatch(r"[a-z0-9-]+\.trycloudflare\.com", u.hostname):
        raise ValueError("Expected a Quick Tunnel hostname")
    return "https://" + u.hostname


def health(url, expected="beta"):
    try:
        with urlopen(Request(url + "/health", headers={"Accept":"application/json"}), timeout=8) as r:
            if r.geturl() != url + "/health":
                return None
            data = json.loads(r.read(8192))
        if (data.get("status") == "ok" and data.get("demo") is False
            and data.get("access_mode") == expected and data.get("version") == "2.4"):
            return data
    except Exception:
        pass
    return None


def port_in_use():
    # Bind probe is conservative: any error blocks a recovery attempt.
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", PORT))
        return False
    except OSError:
        return True


def recover_app():
    # Recheck task and port. Never stop/kill any process or touch Bot/Tunnel tasks.
    if windows_state()["miniapp"] != "Ready" or port_in_use():
        return False
    ps("$ErrorActionPreference='Stop'; Start-ScheduledTask -TaskName '" + APP_TASK + "'")
    return True


def send_admin(message):
    token = os.getenv("BOT_TOKEN", "").strip()
    admin = os.getenv("ADMIN_USER_ID", "").strip()
    if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", token) or not re.fullmatch(r"[1-9][0-9]{0,18}",admin):
        return False
    try:
        req = Request("https://api.telegram.org/bot" + token + "/sendMessage",
                      data=json.dumps({"chat_id":int(admin),"text":message}).encode(),
                      headers={"Content-Type":"application/json"},method="POST")
        with urlopen(req,timeout=10) as r:
            return json.loads(r.read(8192)).get("ok") is True
    except Exception:
        return False


def monitor(directory, *, public_url="", recover=False, notify=False, expected="beta"):
    path=directory/"monitor-state.json"
    if path.exists():
        state=json.loads(path.read_text(encoding="utf-8"))
    else:
        state={}
    # Failure to read/write state is intentionally fatal, not a reset of cooldowns.
    try:
        tasks=windows_state()
    except Exception:
        tasks={"bot":"unknown","miniapp":"unknown","tunnel_running":None}
    local=bool(health("http://127.0.0.1:8766",expected))
    remote=bool(health(public_url,expected)) if public_url else None
    issues=[]
    if tasks["bot"]!="Running": issues.append("Bot task not Running")
    if tasks["miniapp"]!="Running": issues.append("Mini App task not Running")
    if not local: issues.append("Local Mini App health failed")
    if tasks["tunnel_running"] is False: issues.append("cloudflared process absent")
    if tasks["tunnel_running"] is None: issues.append("Windows task query unavailable")
    if remote is False: issues.append("Temporary HTTPS check failed")
    now=time.time()
    state["local_failures"]=0 if local else int(state.get("local_failures",0))+1
    state["failures"]=int(state.get("failures",0))+1 if issues else 0
    recovery="not_requested"
    if (recover and state["local_failures"]>=2 and tasks["miniapp"]=="Ready"
            and not local and now-float(state.get("last_recovery",0))>=900):
        # Persist cooldown BEFORE executing a potentially successful side effect.
        state["last_recovery"]=now
        safe_json(path,state)
        try: recovery="requested" if recover_app() else "blocked"
        except Exception: recovery="failed"
    sent="not_requested"
    if notify:
        # Alert only after two consecutive unhealthy checks; once per 30 min.
        # Notify recovery if an earlier alert was delivered.
        alert=bool(issues and state["failures"]>=2 and now-float(state.get("last_attempt",0))>=1800)
        resolved=bool(not issues and state.get("alert_open") and now-float(state.get("last_attempt",0))>=60)
        if alert or resolved:
            state["last_attempt"]=now
            safe_json(path,state)
            message=("SOUSOU V2.4 maintenance: " + "; ".join(issues)) if alert else "SOUSOU V2.4 maintenance: checks recovered"
            ok=send_admin(message)
            sent="sent" if ok else "failed"
            if ok: state["alert_open"]=alert
    safe_json(path,state)
    record={**tasks,"local_health":local,"https_health":remote,"expected_access":expected,
            "recovery":recovery,"notification":sent,"issues":issues,"overall":"CHECK" if issues else "OK"}
    append_log(directory,"monitor",record)
    print(json.dumps(record))
    return 0 if not issues else 1


def pg_environment():
    # DSN is never placed in a command line, output or backup file.
    from psycopg.conninfo import conninfo_to_dict
    values=conninfo_to_dict(os.environ["DATABASE_URL"])
    unknown=set(values)-PG_KEYS.keys()
    if unknown:
        raise ValueError("Unsupported database connection option; manual review needed")
    if not values.get("dbname"):
        raise ValueError("Database name required")
    env={k:v for k,v in os.environ.items() if not k.upper().startswith("PG")}
    env.pop("DATABASE_URL",None)
    for k,v in values.items():
        env[PG_KEYS[k]]=str(v)
    env.setdefault("PGCONNECT_TIMEOUT","10")
    env["PGSSLMODE"]=os.getenv("DB_SSLMODE","require")
    return env


def run_pg(args, env, timeout=900):
    r=subprocess.run([str(x) for x in args],env=env,stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=timeout)
    if r.returncode:
        raise RuntimeError("PostgreSQL backup or archive verification failed")


def copy_sqlite(source, dest):
    if not source.is_file() or not source.stat().st_size:
        raise ValueError("Statistics database missing")
    with closing(sqlite3.connect(source.resolve().as_uri()+"?mode=ro",uri=True,timeout=10)) as src:
        with closing(sqlite3.connect(dest)) as dst:
            src.backup(dst)
            if dst.execute("PRAGMA quick_check").fetchall()!=[("ok",)]:
                raise ValueError("SQLite verification failed")


def safe_copy_program(root, dest):
    for name in PROGRAM_FILES+tuple("miniapp/"+x for x in MINIAPP_FILES):
        source=root/name
        if source.is_symlink() or not source.is_file():
            if name in {"bot.py","data.json","start_bot.ps1","start_miniapp.ps1","miniapp/server.py"}:
                raise ValueError("Required program file missing")
            continue
        target=dest/name
        target.parent.mkdir(parents=True,exist_ok=True)
        shutil.copy2(source,target)


def manifest(directory):
    files={}
    for p in sorted(directory.rglob("*")):
        if p.is_file() and p.name!="manifest.json":
            digest=hashlib.sha256()
            with p.open("rb") as f:
                for chunk in iter(lambda:f.read(1024*1024),b""):
                    digest.update(chunk)
            files[p.relative_to(directory).as_posix()]={"bytes":p.stat().st_size,"sha256":digest.hexdigest()}
    return files


def complete_backup(path):
    if path.is_symlink() or not path.is_dir() or not BACKUP_RE.fullmatch(path.name):
        return False
    try:
        m=json.loads((path/"manifest.json").read_text(encoding="utf-8"))
        return m["complete"] is True and all(x in m["files"] and (path/x).is_file() and (path/x).stat().st_size > 0 for x in ("production.dump","trends.sqlite3","program/bot.py"))
    except (OSError,ValueError,KeyError,TypeError):
        return False


def rotate(directory):
    # Only our own completed daily backup folders; never touch before_public backups.
    backups=sorted((p for p in directory.iterdir() if complete_backup(p)),key=lambda p:p.name,reverse=True)
    for p in backups[RETENTION:]:
        shutil.rmtree(p)
    return min(len(backups),RETENTION)


def backup(directory, pg_bin, stats, root=ROOT):
    directory.mkdir(exist_ok=True)
    stamp=datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    final=directory/("daily_"+stamp)
    stage=directory/(".partial_"+stamp)
    stage.mkdir()
    try:
        env=pg_environment()
        dump=stage/"production.dump"
        run_pg([pg_bin/"pg_dump.exe","-Fc","--no-password","-f",dump],env)
        if not dump.is_file() or dump.stat().st_size<100:
            raise ValueError("Empty PostgreSQL archive")
        run_pg([pg_bin/"pg_restore.exe","--list",dump],env)
        # Full archive decode to the OS null device; no live database restore.
        run_pg([pg_bin/"pg_restore.exe","-f",os.devnull,dump],env)
        copy_sqlite(stats,stage/"trends.sqlite3")
        safe_copy_program(root,stage/"program")
        safe_json(stage/"manifest.json",{"complete":True,"time":utc_stamp(),"files":manifest(stage)})
        stage.rename(final)
    except Exception:
        shutil.rmtree(stage,ignore_errors=True)
        raise
    count=rotate(directory)
    return {"overall":"OK","backup":final.name,"retained":count}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action",choices=["monitor","backup"])
    parser.add_argument("--directory",type=Path,required=True)
    parser.add_argument("--https",default="")
    parser.add_argument("--expected",choices=["admin","beta"],default="beta")
    parser.add_argument("--recover",action="store_true")
    parser.add_argument("--notify",action="store_true")
    parser.add_argument("--pg-bin",type=Path,default=Path(r"C:\tools\PostgreSQL18\pgsql\bin"))
    parser.add_argument("--stats",type=Path,default=Path(r"C:\ProgramData\SOUSOU\miniapp\trends.sqlite3"))
    args=parser.parse_args()
    from dotenv import load_dotenv
    load_dotenv(ROOT/".env")
    try:
        if not args.directory.is_dir() or args.directory.is_symlink():
            raise ValueError("Prepare a restricted maintenance directory first")
        if args.action=="monitor":
            return monitor(args.directory,public_url=validated_https(args.https) if args.https else "",
                           expected=args.expected,recover=args.recover,notify=args.notify)
        result=backup(args.directory/"daily-backups",args.pg_bin,args.stats)
        append_log(args.directory,"backup",result)
        print(json.dumps(result))
        return 0
    except Exception as exc:
        # Never print exception values, connection strings, token URLs or command output.
        record={"overall":"CHECK","error_type":type(exc).__name__}
        if args.directory.is_dir():
            append_log(args.directory,args.action,record)
        print(json.dumps(record))
        if args.action=="backup" and args.notify:
            send_admin("SOUSOU V2.4 daily backup failed; check maintenance log on VPS.")
        return 1


if __name__=="__main__":
    sys.exit(main())
