#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""WorkBuddy 桌宠数据采集器。

只读 WorkBuddy 本地会话库（workbuddy.db），把「当前任务状态 + 用量」写到
%LOCALAPPDATA%\\WbPet\\state.json，供 WPF 前端每 400ms 读取。

设计上照抄 codex-white-dragon-pet 的分层：采集器（Python，无第三方包）+ 渲染层（WPF）。
不联网、不改 WorkBuddy 任何数据。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import socket
import sqlite3
import time
from datetime import datetime, timedelta
from pathlib import Path

HOME = Path(os.path.expanduser("~"))
DB_PATH = HOME / ".workbuddy" / "workbuddy.db"
OUT_DIR = Path(os.environ.get("LOCALAPPDATA", str(HOME / "AppData/Local"))) / "WbPet"
OUT_PATH = OUT_DIR / "state.json"
CACHE_PATH = OUT_DIR / "collector-cache.json"
CREDITS_PATH = OUT_DIR / "credits-day.json"
AUDIT_DIR = HOME / ".workbuddy" / "audit-log"
# 会话正文另存在 projects/<项目>/<session-id>.jsonl。只读最新一条用户提问，
# 不联网、不写回、不进诊断包；读不到就回退到会话标题。
PROJECTS_DIR = HOME / ".workbuddy" / "projects"
PROMPT_MAX_CHARS = 200
# 客户端每次切换登录都会刷新账号快照（带 savedAt），据此判断"当前登录账号"。
# sessions.user_id 把会话归属到账号，积分消耗按账号分开记账。
ACCOUNT_ROOT = HOME / ".workbuddy"
ACCOUNT_SNAPSHOT = ACCOUNT_ROOT / "storage" / "skeleton" / "account-snapshot.json"
PLUGIN_ACCOUNT_DIR = ACCOUNT_ROOT / "plugin-account-state"
# "等你确认"在审计日志里是成对落的：先一条待确认，用户点完再一条结果。
# 客户端各模块命名不统一，必须按后缀认，只认 .needs-approval 会漏掉两类：
#   file-safety.needs-approval / file-safety.bulk-delete.needs-approval
#   network.ask-matched（联网确认）
#   sensitive-protection.detected（敏感信息确认）
PENDING_SUFFIXES = (".needs-approval", ".ask-matched", ".detected")
# 对应的"已决定"事件。allowed 不是决策——allow-listed / sandbox-executed 只是放行记录，
# 拿它清挂起项会把真正还在等的确认误判成已处理。
DECIDED_SUFFIXES = (".approved", ".denied", ".rejected", ".expired",
                    ".approval-resolved", ".approval-timeout", ".protection-applied")
DECIDED_VALUES = {"approved", "denied", "rejected", "expired"}
# 会话已经结束，挂起的确认就没有意义了。历史日志里有 6 条审批因为客户端中途退出
# 而永远没有结果事件，靠这个判据收尾，而不是靠时间。
FINISHED_STATUSES = {"completed", "archived", "error", "deleted"}
# 旧版 15 分钟 TTL 会让"还挂着的请求"在界面上等待、桌宠却回落到待命；
# 跨零点由"连前一天的日志一起读"兜住。
APPROVAL_TTL_MS = 24 * 60 * 60 * 1000
# WorkBuddy 5.12 起主进程改名 WorkBuddy-app.exe，旧版是 WorkBuddy.exe。
# 两个都认，客户端自动更新后不再误判成"WorkBuddy 没打开"。
WORKBUDDY_PROCESS_NAMES = {"workbuddy.exe", "workbuddy-app.exe"}

# 审计日志增量读取状态：path -> {off, pending, decided}
_audit_state: dict[str, dict] = {}
_audit_day = ""
# 每个会话只在增量新行里更新一次正文，避免每轮重扫几十 KB 的 jsonl。
_prompt_state: dict[str, dict] = {}

# 只关心最近一段时间还在活动的会话，避免把一个月前的任务当成"刚刚完成"
WATCH_WINDOW = timedelta(hours=12)

STATUS_MAP = {
    "working": "working",
    "completed": "done",
    "error": "error",
    "pending": "pending",
    "idle": "idle",
}


def _ro_connect(path: Path) -> sqlite3.Connection:
    """始终以只读 URI 打开；失败就报告中断，不退回可写连接。"""
    conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2.0)
    try:
        conn.execute("PRAGMA query_only=ON")
        conn.execute("select 1 from sessions limit 1")
        return conn
    except BaseException:
        conn.close()
        raise


def _load_cache() -> dict:
    try:
        return json.loads(CACHE_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {"statuses": {}, "seq": 0}


def _save_cache(cache: dict) -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    content = json.dumps(cache, ensure_ascii=False)
    if CACHE_PATH.exists() and CACHE_PATH.read_text(encoding="utf-8") == content:
        return
    tmp = CACHE_PATH.with_suffix(".tmp")
    tmp.write_text(content, encoding="utf-8")
    os.replace(tmp, CACHE_PATH)


def _credits(raw: str | None) -> float:
    """credit_json 形如 {"<requestId>": 1.16, ...}，键是请求 ID，值是积分消耗。"""
    if not raw:
        return 0.0
    try:
        data = json.loads(raw)
        return round(sum(float(v) for v in data.values() if isinstance(v, (int, float))), 2)
    except Exception:
        return 0.0


def _audit_files(day) -> list[Path]:
    """某一天的审计日志：主文件 + 轮转分段（2026-11-30.1.jsonl）+ spool 新段。

    spool 文件名带进程号（audit-spool-15564-2026-11-30.jsonl），客户端重启后会换
    一个新段，按 *{day}*.jsonl 匹配才不会漏。
    """
    out = [p for p in sorted(AUDIT_DIR.glob(f"{day}*.jsonl"))
           if p.is_file() and p.name != "manifest.jsonl"]
    spool = AUDIT_DIR / "spool"
    if spool.is_dir():
        out.extend(p for p in sorted(spool.glob(f"*{day}*.jsonl")) if p.is_file())
    return out


def _pending_label(event_type: str, params: dict) -> tuple[str, str]:
    """给待确认项一个能读懂的名字：域名 / 文件名 / 命令片段。"""
    kind = event_type.split(".")[0]
    target = str(params.get("target") or "").strip()
    if target:
        return kind, target[:40]
    for key in ("paths", "targets"):
        raw = str(params.get(key) or "").strip()
        if raw:
            first = raw.split(",")[0].strip().replace("\\", "/")
            name = os.path.basename(first.rstrip("/"))
            if name:
                return kind, name[:40]
    command = str(params.get("command") or "").strip()
    if command:
        return kind, " ".join(command.split())[:40]
    preview = str(params.get("contentPreview") or "").strip()
    if preview:
        return kind, "敏感内容 " + preview[:24]
    return kind, kind


def pending_approvals(now_ms: int, session_status: dict[str, str] | None = None) -> list[dict]:
    """从审计日志里找"正等你点确认"的请求。

    WorkBuddy 不把待确认状态写进数据库，但会在 audit-log 里成对落两条：
      待确认（decision=info） → 已决定（approved / denied / resolved）
    同一个 toolCallId 只有前者没有后者，就是还挂着。用增量读文件的方式跟，避免整份重扫。

    session_status 传入全部会话的状态：会话已经结束的挂起项不再提醒，否则客户端崩溃
    留下的"孤儿确认"会一直挂在桌宠上。
    """
    from datetime import date

    global _audit_day
    today = date.today()
    day = today.isoformat()
    if day != _audit_day:
        _audit_state.clear()
        _audit_day = day

    files = _audit_files(today) + _audit_files(today - timedelta(days=1))
    alive = {str(p) for p in files}
    for key in list(_audit_state):         # 清掉已经不存在的文件
        if key not in alive:
            _audit_state.pop(key, None)

    for path in files:
        st = _audit_state.setdefault(str(path), {"off": 0, "pending": {}, "decided": set()})
        try:
            size = path.stat().st_size
            if size < st["off"]:                      # 文件被截断/轮转，重头读
                st["off"], st["pending"], st["decided"] = 0, {}, set()
            if size == st["off"]:
                continue
            with open(path, "rb") as fh:
                fh.seek(st["off"])
                data = fh.read()
            cut = data.rfind(b"\n")
            if cut < 0:
                continue                              # 还没写完一整行
            chunk = data[:cut + 1]
            st["off"] += len(chunk)
            for raw in chunk.splitlines():
                if not raw.strip():
                    continue
                try:
                    d = json.loads(raw.decode("utf-8", "ignore"))
                except Exception:
                    continue
                tid = d.get("toolCallId")
                et = str(d.get("eventType") or "")
                if not tid or not et:
                    continue                          # 无 ID 的事件无法配对，跳过
                if et.endswith(PENDING_SUFFIXES):
                    kind, label = _pending_label(et, d.get("messageParams") or {})
                    st["pending"][tid] = {
                        "ts": int(d.get("timestamp") or 0),
                        "kind": kind,
                        "label": label,
                        "session_id": str(d.get("sessionId") or ""),
                    }
                elif et.endswith(DECIDED_SUFFIXES) or \
                        str(d.get("decision") or "") in DECIDED_VALUES:
                    st["decided"].add(tid)
                    st["pending"].pop(tid, None)
        except Exception:
            continue

    merged: dict[str, dict] = {}
    decided: set[str] = set()
    for st in _audit_state.values():
        merged.update(st["pending"])
        decided |= st["decided"]
    for tid in decided:                        # 决策事件可能落在另一个文件里
        merged.pop(tid, None)

    out = []
    for v in merged.values():
        if now_ms - v["ts"] >= APPROVAL_TTL_MS:
            continue
        sid = v["session_id"]
        if sid and session_status is not None:
            status = str(session_status.get(sid) or "").lower()
            if not status or status in FINISHED_STATUSES:
                continue
        out.append(v)
    out.sort(key=lambda x: x["ts"], reverse=True)
    return out


def update_daily_credits(totals_by_account: dict[str, dict[str, float]],
                         current_id: str = "") -> tuple[float, str, dict]:
    """按账号、按日累计积分。

    workbuddy.db 里只有"每个会话累计消耗"，没有单条请求的时间，也没有账号维度。
    所以先按 sessions.user_id 分组，再对每组做增量记账：今天新增 = 本轮累计 - 上轮累计。
    各账号互不串账，跨天各自清零。credits-day.json 用 accounts 按 uid 存放；
    读到旧版单账本结构时整份重建，不把合并的 today 归到任何一个账号。
    """
    from datetime import date
    today = date.today().isoformat()
    now_iso = datetime.now().strftime("%m-%d %H:%M")

    state: dict = {}
    try:
        if CREDITS_PATH.exists():
            state = json.loads(CREDITS_PATH.read_text(encoding="utf-8"))
            if not isinstance(state, dict):
                state = {}
    except Exception:
        state = {}

    accounts = state.get("accounts")
    if state.get("date") != today or not isinstance(accounts, dict):
        accounts = {}
        state = {"date": today, "accounts": accounts}

    for uid, totals in totals_by_account.items():
        entry = accounts.get(uid)
        if not isinstance(entry, dict):
            entry = {"base": totals, "today": 0.0, "since": now_iso}
        else:
            base = entry.get("base") or {}
            added = 0.0
            for sid, tot in totals.items():
                prev = float(base.get(sid, 0) or 0)
                if tot > prev:           # 库被清理导致变小时不记负数，直接重设基线
                    added += tot - prev
            entry["today"] = round(float(entry.get("today", 0) or 0) + added, 2)
            entry["base"] = totals
            entry.setdefault("since", now_iso)
        accounts[uid] = entry

    state["accounts"] = accounts
    try:
        CREDITS_PATH.parent.mkdir(parents=True, exist_ok=True)
        content = json.dumps(state, ensure_ascii=False)
        if not CREDITS_PATH.exists() or CREDITS_PATH.read_text(encoding="utf-8") != content:
            tmp = CREDITS_PATH.with_suffix(".tmp")
            tmp.write_text(content, encoding="utf-8")
            os.replace(tmp, CREDITS_PATH)
    except Exception:
        pass

    summary = {uid: {"today": round(float(e.get("today", 0) or 0), 2),
                     "since": str(e.get("since", ""))} for uid, e in accounts.items()}
    cur = accounts.get(current_id) or {}
    return (round(float(cur.get("today", 0) or 0), 2),
            str(cur.get("since", "")), summary)


def _clean_prompt(text: str) -> str:
    """从一条 user message 里取出真正的问题正文，压成单行并截断。"""
    match = re.search(r"<user_query>(.*?)</user_query>", text, re.S)
    if match:
        text = match.group(1)
    else:
        text = re.sub(r"<system-reminder\b[^>]*>.*?</system-reminder>", "", text,
                      flags=re.S | re.I)
    return " ".join(text.split())[:PROMPT_MAX_CHARS]


def _find_session_file(session_id: str, cwd: str = "") -> Path | None:
    """按 cwd 推出的项目目录优先，找不到再在 projects 下按会话 ID 搜。"""
    if not session_id:
        return None
    if cwd:
        slug = cwd.replace("\\", "/").strip("/").lower().replace(":", "")
        candidate = PROJECTS_DIR / slug.replace("/", "-") / f"{session_id}.jsonl"
        if candidate.is_file():
            return candidate
    try:
        hits = sorted(PROJECTS_DIR.glob(f"*/{session_id}.jsonl"))
        if hits:
            return hits[0]
    except Exception:
        pass
    return None


def latest_user_prompt(session_id: str, cwd: str = "") -> str:
    """增量读会话 jsonl，返回最近一条用户提问的正文；失败时保留上次结果。"""
    if not session_id:
        return ""
    st = _prompt_state.setdefault(session_id, {"path": None, "offset": 0, "text": ""})
    path = st["path"]
    if path is None or not path.is_file():
        path = _find_session_file(session_id, cwd)
        st.update(path=path, offset=0, text="")
    if path is None:
        return ""
    try:
        size = path.stat().st_size
        if size < st["offset"]:                 # 文件被截断/轮转，重头读
            st.update(offset=0, text="")
        if size == st["offset"]:
            return st["text"]
        with open(path, "rb") as fh:
            fh.seek(st["offset"])
            data = fh.read()
        cut = data.rfind(b"\n")
        if cut < 0:                             # 最后一行还没写完
            return st["text"]
        st["offset"] += cut + 1
        for raw in data[:cut + 1].splitlines():
            try:
                entry = json.loads(raw.decode("utf-8", "ignore"))
            except Exception:
                continue
            if entry.get("type") != "message" or entry.get("role") != "user":
                continue
            for part in entry.get("content") or []:
                if isinstance(part, dict) and part.get("type") in ("input_text", "text"):
                    value = part.get("text")
                    if value:
                        st["text"] = _clean_prompt(value)
    except Exception:
        pass
    return st["text"]


def _read_account_snapshot() -> dict:
    try:
        data = json.loads(ACCOUNT_SNAPSHOT.read_text(encoding="utf-8"))
        primary = data.get("primary") if isinstance(data, dict) else None
        return primary if isinstance(primary, dict) else {}
    except Exception:
        return {}


def current_account(owners: dict[str, str], recent_ids: list[str]) -> tuple[str, dict]:
    """当前登录账号：优先账号快照的 uid，读不到再退回最近活动会话所属账号。"""
    snapshot = _read_account_snapshot()
    uid = str(snapshot.get("uid") or "")
    if not uid:
        try:
            files = sorted(PLUGIN_ACCOUNT_DIR.glob("*.json"),
                           key=lambda p: p.stat().st_mtime, reverse=True)
            if files:
                uid = files[0].stem
        except Exception:
            pass
    if uid:
        return uid, snapshot
    for sid in recent_ids:
        owner = owners.get(sid)
        if owner:
            return owner, {}
    return "", snapshot


def account_label(uid: str, snapshot: dict) -> str:
    """给账号一个可读短名：企业名 > user-<uid>-personal/企业后缀 > uid 前缀。"""
    if not uid:
        return ""
    if snapshot.get("uid") == uid:
        name = str(snapshot.get("enterpriseName") or "").strip()
        if name:
            return (name.replace("WorkBuddy", "").strip() or name)[:12]
    try:
        for d in ACCOUNT_ROOT.glob(f"user-{uid}-*"):
            suffix = d.name[len("user-") + len(uid) + 1:]
            return "个人版" if suffix.lower() == "personal" else "企业版"
    except Exception:
        pass
    return uid[:8]


def _ms(ts) -> int:
    try:
        return int(ts or 0)
    except Exception:
        return 0


def collect(pid_running: bool = True) -> dict:
    now = datetime.now()
    now_ms = int(now.timestamp() * 1000)
    today_start = datetime(now.year, now.month, now.day)
    today_ms = int(today_start.timestamp() * 1000)
    cache = _load_cache()
    prev_statuses: dict = cache.get("statuses", {})
    seq = int(cache.get("seq", 0))

    sessions: list[dict] = []
    usage_by_id: dict[str, dict] = {}
    owner_by_id: dict[str, str] = {}
    status_by_id: dict[str, str] = {}
    event = None

    if not DB_PATH.is_file():
        raise FileNotFoundError("WorkBuddy database is not available")
    if DB_PATH.exists():
        conn = _ro_connect(DB_PATH)
        try:
            conn.execute("BEGIN")  # sessions 与 usage 使用同一个只读快照。
            conn.row_factory = sqlite3.Row
            columns = {row[1].lower() for row in conn.execute("PRAGMA table_info(sessions)")}
            unread = "unread" if "unread" in columns else "0 AS unread"
            rows = conn.execute(
                f"""
                SELECT id, title, custom_title, status, {unread}, cwd, model,
                       created_at, updated_at, last_activity_at, deleted_at, is_playground
                FROM sessions
                WHERE deleted_at IS NULL
                ORDER BY COALESCE(last_activity_at, updated_at, created_at) DESC
                LIMIT 12
                """
            ).fetchall()
            for r in rows:
                sessions.append(
                    {
                        "id": r["id"],
                        "title": (r["custom_title"] or r["title"] or "未命名任务").strip(),
                        "status": STATUS_MAP.get(str(r["status"]).lower(), str(r["status"])),
                        "unread": int(r["unread"] or 0),
                        "cwd": r["cwd"] or "",
                        "model": r["model"] or "",
                        "created_at": _ms(r["created_at"]),
                        "updated_at": _ms(r["updated_at"]),
                        "last_activity_at": _ms(r["last_activity_at"]),
                    }
                )
            for u in conn.execute("SELECT session_id, used, size, updated_at, credit_json FROM session_usage"):
                usage_by_id[u["session_id"]] = {
                    "used": int(u["used"] or 0),
                    "size": int(u["size"] or 0),
                    "updated_at": _ms(u["updated_at"]),
                    "credits": _credits(u["credit_json"]),
                }
            # user_id 是较新版本才有的列；缺列时全部归入 unknown，不报错。
            # 顺手取全部会话的状态：判断"挂起的确认是否还有意义"要用完整清单，
            # 不能只看上面 LIMIT 12 的最近会话。
            if "user_id" in columns:
                for o in conn.execute("SELECT id, user_id, status FROM sessions"):
                    owner_by_id[o["id"]] = o["user_id"] or ""
                    status_by_id[o["id"]] = str(o["status"] or "")
            else:
                for o in conn.execute("SELECT id, status FROM sessions"):
                    status_by_id[o["id"]] = str(o["status"] or "")
        finally:
            conn.close()

    # ---- 事件检测：working -> done / error ----
    watch_after = now - WATCH_WINDOW
    for s in sessions:
        last = datetime.fromtimestamp(max(s["updated_at"], s["last_activity_at"]) / 1000)
        if last < watch_after:
            continue
        old = prev_statuses.get(s["id"])
        if old == "working" and s["status"] in ("done", "error"):
            cand = {
                "type": "done" if s["status"] == "done" else "error",
                "session_id": s["id"],
                "title": s["title"],
                "at": max(s["updated_at"], s["last_activity_at"]),
            }
            if event is None or cand["at"] > event["at"]:
                event = cand

    statuses = {s["id"]: s["status"] for s in sessions}
    # 首次运行只记基线，不补发历史"完成"事件
    first_run = not prev_statuses
    if event is not None and first_run:
        event = None
    if event is not None:
        seq += 1
        event["seq"] = seq
    cache["statuses"] = statuses
    cache["seq"] = seq
    if event is not None:
        cache["event"] = event
    else:
        event = cache.get("event")  # 保留序号，避免 UI 错过两次轮询之间的事件。
    try:
        _save_cache(cache)
    except Exception:
        pass

    active = next((s for s in sessions if s["status"] == "working"), None)
    if active is None:
        active = sessions[0] if sessions else None
    if active:
        active["prompt"] = latest_user_prompt(active["id"], active["cwd"])

    pend = pending_approvals(now_ms, status_by_id)
    totals_by_account: dict[str, dict[str, float]] = {}
    for sid, u in usage_by_id.items():
        uid = owner_by_id.get(sid) or "unknown"
        totals_by_account.setdefault(uid, {})[sid] = round(u["credits"], 2)
    current_id, snapshot = current_account(owner_by_id, [s["id"] for s in sessions])
    # Legacy databases cannot attribute usage to an account. Keep their observed
    # total visible without labelling it as the signed-in account's consumption.
    if not any(owner_by_id.values()):
        current_id, snapshot = "unknown", {}
    credits_today, credits_since, account_summary = update_daily_credits(totals_by_account, current_id)
    label = account_label(current_id, snapshot) if current_id != "unknown" else ""
    active_usage = usage_by_id.get(active["id"]) if active else None

    return {
        "ts": int(time.time() * 1000),
        "app_running": bool(pid_running),
        "active": active,
        "usage": {
            "session_used": (active_usage or {}).get("used", 0),
            "session_size": (active_usage or {}).get("size", 0),
            "session_credits": (active_usage or {}).get("credits", 0.0),
            "credits_today": credits_today,
            "credits_since": credits_since,
            "account_id": current_id,
            "account_label": label,
            "accounts": account_summary,
        },
        "recent": sessions[:5],
        "pending": {
            "count": len(pend),
            "label": pend[0]["label"] if pend else "",
            "kind": pend[0]["kind"] if pend else "",
            "since": datetime.fromtimestamp(pend[0]["ts"] / 1000).strftime("%H:%M") if pend else "",
        },
        "event": event,
        "db_ok": DB_PATH.exists(),
    }


def _processes() -> dict[int, str]:
    """纯 ctypes 枚举进程。绝不能用 tasklist：pythonw 没有控制台，
    启动控制台子进程会让 Windows 新开一个黑窗，每查一次闪一次。"""
    import ctypes
    from ctypes import wintypes

    TH32CS_SNAPPROCESS = 0x00000002

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]

    kernel32 = ctypes.windll.kernel32
    kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    kernel32.Process32FirstW.restype = wintypes.BOOL
    kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    kernel32.Process32NextW.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snap == wintypes.HANDLE(-1).value:
        return {}
    out: dict[int, str] = {}
    entry = PROCESSENTRY32W()
    entry.dwSize = ctypes.sizeof(entry)
    try:
        ok = kernel32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            out[int(entry.th32ProcessID)] = entry.szExeFile
            ok = kernel32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snap)
    return out


def _workbuddy_running() -> bool:
    try:
        return any(name.lower() in WORKBUDDY_PROCESS_NAMES for name in _processes().values())
    except Exception:
        return True


def _pid_alive(pid: int) -> bool:
    try:
        return pid in _processes()
    except Exception:
        return True


def _acquire_singleton() -> socket.socket | None:
    """占一个本地端口当互斥体：桌宠重复拉起采集器时，后来的直接退出。"""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", 51927))
        s.listen(1)
        return s
    except OSError:
        s.close()
        return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true", help="采一次就退出（自检用）")
    ap.add_argument("--out", default=None)
    ap.add_argument("--interval", type=float, default=0.8)
    ap.add_argument("--parent", type=int, default=0, help="桌宠进程 PID；它退出后采集器也退出")
    args = ap.parse_args()
    if not 0.2 <= args.interval <= 60:
        ap.error("--interval must be between 0.2 and 60 seconds")

    global OUT_PATH
    OUT_PATH = Path(args.out) if args.out else OUT_PATH
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)

    lock = None if args.once else _acquire_singleton()
    if lock is None and not args.once:
        print("collector already running")
        return 0

    if args.once:
        state = collect(pid_running=_workbuddy_running())
        OUT_PATH.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(state, ensure_ascii=False, indent=2))
        return 0

    running_flag = True
    last_check = 0.0
    wb_absent_since = 0.0
    while True:
        # 父进程（桌宠）没了就跟着退，别留下孤儿进程
        if args.parent and not _pid_alive(args.parent):
            break
        try:
            if time.time() - last_check > 5:
                running_flag = _workbuddy_running()
                last_check = time.time()
                if running_flag:
                    wb_absent_since = 0.0
                elif not wb_absent_since:
                    wb_absent_since = time.time()
                # WorkBuddy 长时间不在（比如桌宠被强杀）也别一直跑
                if wb_absent_since and time.time() - wb_absent_since > 90:
                    break
            state = collect(pid_running=running_flag)
            tmp = OUT_PATH.with_suffix(".tmp")
            tmp.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, OUT_PATH)
        except Exception as exc:  # 采集失败不该让桌宠跟着退出
            # 保留上一份好数据，只打上 stale 标记；否则前端会把"读不到"误判成"WorkBuddy 没开着"
            prev: dict = {}
            try:
                if OUT_PATH.exists():
                    prev = json.loads(OUT_PATH.read_text(encoding="utf-8"))
                    if not isinstance(prev, dict):
                        prev = {}
            except Exception:
                prev = {}
            prev["ts"] = int(time.time() * 1000)
            prev["error"] = str(exc)[:200]
            prev["stale"] = True
            try:
                tmp = OUT_PATH.with_suffix(".tmp")
                tmp.write_text(json.dumps(prev, ensure_ascii=False), encoding="utf-8")
                os.replace(tmp, OUT_PATH)
            except Exception:
                pass
        time.sleep(args.interval)


if __name__ == "__main__":
    raise SystemExit(main())
