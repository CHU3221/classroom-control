"""ClassControl server v1.1.0. The Windows agent contract remains schema 1."""
import hashlib
import hmac
import io
import json
import logging
import os
import re
import secrets
import struct
import ipaddress
import tempfile
import threading
import time
import zipfile
from datetime import datetime, timedelta, timezone
from http.cookies import SimpleCookie, CookieError
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit, parse_qs

VERSION = "1.1.0"
LOG = logging.getLogger("classcontrol")
DATA = Path(os.getenv("DATA_DIR", "data"))
STATIC = Path(__file__).parent / "static"
KST = timezone(timedelta(hours=9), "KST")
UTC = timezone.utc
TTL, INTERVAL, MAX_CLIENTS = 60, 15, 256
MAX_BODY = 262144
MAX_GROUPS, MAX_EVENTS, MAX_PRESETS = 32, 1008, 24
MAX_EXE = 32 * 1024 * 1024
PBKDF2_ROUNDS = 600_000
server_config = None
SECURE = os.getenv("COOKIE_SECURE", "1") == "1"
ADMIN_ENV = os.getenv("ADMIN_ENV_FILE", "")
DEFAULT_URL = "https://classcontrol.example.com"
SERVER_URL = DEFAULT_URL
SERVER_HOST = urlsplit(SERVER_URL).hostname
LOCK = threading.RLock()
DEPLOYMENT_SLOT = threading.BoundedSemaphore(2)
clients, sessions, attempts = {}, {}, {}
manager = None
credentials = None
credential_warning = ""
credential_source = ""
external_fingerprint = None
policy_written = None

# Conservative guardrails; this is not an exhaustive Windows system process list.
PROTECTED = {
    "classcontrol.agent.exe", "classcontrol.manager.exe", "system.exe", "idle.exe",
    "smss.exe", "csrss.exe", "wininit.exe", "winlogon.exe", "services.exe",
    "lsass.exe", "svchost.exe", "lsm.exe", "fontdrvhost.exe", "dwm.exe",
    "explorer.exe", "userinit.exe", "taskmgr.exe", "msmpeng.exe", "mssense.exe",
    "securityhealthservice.exe", "securityhealthsystray.exe", "sihost.exe",
    "conhost.exe", "audiodg.exe", "spoolsv.exe",
}
DOMAIN = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
ID = re.compile(r"[a-zA-Z0-9_-]{1,64}")


def now_utc():
    return datetime.now(UTC)


def iso(d):
    return d.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def parse_time(value):
    if not isinstance(value, str):
        raise ValueError("시간 형식 오류")
    d = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if d.tzinfo is None:
        raise ValueError("시간대 필수")
    return d.astimezone(UTC)


def digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()


def atomic_bytes(path, data):
    fd, tmp = tempfile.mkstemp(dir=DATA)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        # Persist the directory entry on Linux after an atomic rename.
        # If the rename already committed, a directory-fsync error cannot
        # be treated as a rollback; record it without reverting memory state.
        try:
            dir_fd = os.open(path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        except OSError:
            LOG.warning("Directory fsync failed after committed write: %s", path.name)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def atomic(path, obj):
    atomic_bytes(path, (json.dumps(obj, ensure_ascii=False, indent=2) + "\n").encode())


def name(value):
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= 80 or any(ord(c) < 32 for c in value):
        raise ValueError("이름은 1~80자여야 합니다")
    return value.strip()


def ident(value):
    if not isinstance(value, str) or not ID.fullmatch(value):
        raise ValueError("ID 형식 오류")
    return value


def rules(values, process):
    if not isinstance(values, list) or len(values) > 500:
        raise ValueError("차단 목록은 각각 최대 500개")
    clean = []
    for raw in values:
        if not isinstance(raw, str):
            raise ValueError("문자열만 허용")
        v = raw.strip().lower()
        if process:
            if (not re.fullmatch(r'[^\\/:*?"<>|\x00-\x1f\x7f]{1,240}\.exe', v)
                    or not v[:-4].strip(" .") or v[:-4].endswith((" ", "."))
                    or v.startswith(".") or v in PROTECTED):
                raise ValueError("허용되지 않는 실행 파일명: " + raw)
        else:
            v = v.encode("idna").decode("ascii")
            if (len(v) > 253 or not DOMAIN.fullmatch(v) or v in {SERVER_HOST, urlsplit(DEFAULT_URL).hostname}
                    or v.endswith(".localhost") or v.rsplit(".", 1)[-1].isdigit()):
                raise ValueError("허용되지 않는 도메인: " + raw)
        if v not in clean:
            clean.append(v)
    return clean


def default_manager():
    return {"schema_version": 3, "timezone": "Asia/Seoul", "automatic_enabled": False, "control_epoch": 0,
            "categories": [], "weekly_schedule": [],
            "allow_presets": [{"id":"break-"+str(n),"name":str(n)+"분 휴식","duration_min":n,"all_categories":True,"category_ids":[]} for n in (10,15,20)],
            "allow_override": None}


def group_ids(config=None):
    return {g["id"] for g in (server_config if config is None else config)["groups"]}


def references(values, allowed, label, minimum=0):
    if (not isinstance(values, list) or len(values) > len(allowed)
            or len(values) < minimum or any(not isinstance(x, str) or x not in allowed for x in values)
            or len(set(values)) != len(values)):
        raise ValueError(label + " 선택 오류")
    return sorted(values)


def migrate(old):
    """Preserve data, never silently assign legacy schedules to live groups."""
    version = old.get("schema_version")
    m = default_manager()
    if version == 1:
        for key, preset in old["presets"].items():
            if key in ("1", "2"):
                m["categories"].append({"id": "legacy-category-" + key, "name": preset["name"], "enabled": True,
                    "process_blocklist":preset["process_blocklist"], "web_blocklist":preset["web_blocklist"]})
        return m
    if version != 2:
        raise ValueError("지원하지 않는 관리자 설정 버전")
    m["categories"] = old["categories"]
    profiles = {p["id"]:p for p in old["profiles"]}
    for i, span in enumerate(old["weekly_schedule"]):
        p = profiles[span["profile_id"]]
        m["weekly_schedule"].append({"id":"legacy-" + str(i), "name":p["name"], "day":span["day"],
            "start_minute":span["start_minute"], "end_minute":span["end_minute"],
            "category_ids":p["category_ids"], "group_ids":[]})
    # The backup retains all original presets/manual state; nothing is activated.
    return m


def validate_overlap(m):
    """Check union at every start boundary for EACH group/day, including disabled categories.
    This prevents any combination from exceeding the unchanged Agent parser limits."""
    cats = {c["id"]:c for c in m["categories"]}
    checked = set()
    for gid in group_ids():
        for day in range(7):
            changes = {}
            for s in m["weekly_schedule"]:
                if s["day"] != day or gid not in s["group_ids"]:
                    continue
                for at,delta in ((s["start_minute"],1),(s["end_minute"],-1)):
                    changes.setdefault(at,[]).append((s["category_ids"],delta))
            counts = {}
            for minute in sorted(changes):
                for ids,delta in changes[minute]:
                    for cid in ids:
                        counts[cid]=counts.get(cid,0)+delta
                combo=frozenset(cid for cid,n in counts.items() if n>0)
                if combo in checked:
                    continue
                checked.add(combo)
                for field in ("process_blocklist","web_blocklist"):
                    values=set()
                    for cid in combo:
                        values.update(cats[cid][field])
                        if len(values)>500:
                            raise ValueError("중복 일정의 합산 제한 목록은 각각 최대 500개입니다. 그룹/시간/카테고리를 조정하세요.")


def validate(m):
    if not isinstance(m, dict) or type(m.get("schema_version")) is not int or m["schema_version"] != 3:
        raise ValueError("관리자 설정 schema_version=3 필요")
    if m.get("timezone") != "Asia/Seoul" or type(m.get("automatic_enabled")) is not bool:
        raise ValueError("시간대 또는 일정 활성화 형식 오류")
    out = default_manager()
    out["automatic_enabled"] = m["automatic_enabled"]
    epoch=m.get("control_epoch",0)
    if type(epoch) is not int or epoch<0:
        raise ValueError("control_epoch 오류")
    out["control_epoch"]=epoch
    out["allow_presets"] = []
    categories, schedule, presets = m["categories"], m["weekly_schedule"], m["allow_presets"]
    if not isinstance(categories, list) or len(categories) > 40:
        raise ValueError("카테고리 최대 40개")
    if not isinstance(schedule, list) or len(schedule) > MAX_EVENTS:
        raise ValueError("일정 최대 1008개")
    if not isinstance(presets, list) or len(presets) > MAX_PRESETS:
        raise ValueError("일시 허용 버튼 최대 24개")
    cids, sids, pids, gids = set(), set(), set(), group_ids()
    for c in categories:
        k = ident(c["id"])
        if k in cids or type(c.get("enabled")) is not bool:
            raise ValueError("카테고리 ID 중복 또는 활성화 설정 오류")
        cids.add(k)
        out["categories"].append({"id":k, "name":name(c["name"]), "enabled":c["enabled"],
            "process_blocklist":rules(c["process_blocklist"], True), "web_blocklist":rules(c["web_blocklist"], False)})
    for s in schedule:
        k = ident(s["id"])
        day, start, end = s["day"], s["start_minute"], s["end_minute"]
        if k in sids or any(type(v) is not int for v in (day,start,end)) or not 0 <= day <= 6 or not 0 <= start < end <= 1440:
            raise ValueError("일정 ID/요일/시간 오류: 시작 시간이 종료 시간보다 빨라야 합니다.")
        sids.add(k)
        # Empty target is an inert draft/migrated schedule. It NEVER means all groups.
        out["weekly_schedule"].append({"id":k,"name":name(s["name"]),"day":day,"start_minute":start,"end_minute":end,
            "category_ids":references(s["category_ids"],cids,"카테고리"),
            "group_ids":references(s["group_ids"],gids,"그룹")})
    out["weekly_schedule"].sort(key=lambda x:(x["day"],x["start_minute"],x["end_minute"],x["id"]))
    for p in presets:
        k = ident(p["id"])
        if k in pids or type(p.get("duration_min")) is not int or not 1 <= p["duration_min"] <= 1440 or type(p.get("all_categories")) is not bool:
            raise ValueError("일시 허용 버튼은 1~1440분입니다.")
        pids.add(k)
        refs = references(p["category_ids"],cids,"허용 카테고리",0 if p["all_categories"] else 1)
        out["allow_presets"].append({"id":k,"name":name(p["name"]),"duration_min":p["duration_min"],
            "all_categories":p["all_categories"],"category_ids":[] if p["all_categories"] else refs})
    o = m.get("allow_override")
    if o is not None:
        a,b = parse_time(o["starts_at"]),parse_time(o["expires_at"])
        if not a < b <= a + timedelta(hours=24) or type(o.get("all_categories")) is not bool:
            raise ValueError("일시 허용 유효시간 오류")
        refs = references(o["category_ids"],cids,"허용 카테고리")
        out["allow_override"] = {"name":name(o["name"]),"starts_at":iso(a),"expires_at":iso(b),
            "all_categories":o["all_categories"],"category_ids":[] if o["all_categories"] else refs,
            "group_ids":references(o["group_ids"],gids,"허용 그룹",1)}
    validate_overlap(out)
    return out


def open_policy():
    p = {"schema_version":1,"enabled":False,"starts_at":None,"expires_at":None,
         "process_blocklist":[],"web_blocklist":[]}
    p["revision"] = digest(p)
    return p


def active_override(m, now, gid=None):
    o = m.get("allow_override")
    return o if o and parse_time(o["starts_at"]) <= now < parse_time(o["expires_at"]) and (gid is None or gid in o["group_ids"]) else None


def policy_for(m, now, gid):
    """Client contract schema 1. A missing/unassigned group is always OPEN.
    Half-open intervals are bounded at every relevant transition, including overlay expiry.
    Compute union BEFORE allowing categories; never overwrite another active schedule."""
    state = {"group_id":gid,"mode":"open","starts_at":None,"expires_at":None,
             "category_ids":[],"overlay":None,"effective_enabled":False}
    if gid is None or gid not in group_ids() or not m["automatic_enabled"]:
        return open_policy(), state
    local = now.astimezone(KST)
    midnight = local.replace(hour=0,minute=0,second=0,microsecond=0)
    spans = [s for s in m["weekly_schedule"] if gid in s["group_ids"] and s["day"] == local.weekday()]
    bounds = [midnight,midnight+timedelta(days=1)]
    selected = set()
    for s in spans:
        a,b = midnight+timedelta(minutes=s["start_minute"]),midnight+timedelta(minutes=s["end_minute"])
        bounds.extend((a,b))
        if a <= now < b:
            selected.update(s["category_ids"])
    o = m.get("allow_override")
    if o and gid in o["group_ids"]:
        for boundary in (parse_time(o["starts_at"]),parse_time(o["expires_at"])):
            if midnight <= boundary <= midnight+timedelta(days=1):
                bounds.append(boundary)
    active = active_override(m,now,gid)
    # Apply the single highest-priority allowance to the UNION, never to each span.
    if active:
        selected = set() if active["all_categories"] else selected-set(active["category_ids"])
        state["overlay"] = active
        state["mode"] = "allowed"
    cats = [c for c in m["categories"] if c["enabled"] and c["id"] in selected]
    proc = sorted({v for c in cats for v in c["process_blocklist"]})
    web = sorted({v for c in cats for v in c["web_blocklist"]})
    state["category_ids"] = [c["id"] for c in cats]
    if not proc and not web:
        return open_policy(), state
    # Runtime backstop: if persisted data is invalid, never issue a partial/widened restriction.
    if len(proc)>500 or len(web)>500:
        LOG.error("Policy exceeds Agent limit; group returned OPEN")
        return open_policy(), state
    a,b = max(t for t in bounds if t<=now),min(t for t in bounds if t>now)
    p = {"schema_version":1,"enabled":True,"starts_at":iso(a),"expires_at":iso(b),
         "process_blocklist":proc,"web_blocklist":web}
    p["revision"] = digest(p)
    state.update(mode="restricted",starts_at=p["starts_at"],expires_at=p["expires_at"],effective_enabled=True)
    return p,state


def next_restriction(m, now, gid):
    if not m["automatic_enabled"] or not gid:
        return None
    local = now.astimezone(KST)
    midnight = local.replace(hour=0,minute=0,second=0,microsecond=0)
    times = set()
    for day_offset in range(8):
        base = midnight+timedelta(days=day_offset)
        for s in m["weekly_schedule"]:
            if s["day"]==base.weekday() and gid in s["group_ids"] and s["category_ids"]:
                times.add(base+timedelta(minutes=s["start_minute"]))
    o = m.get("allow_override")
    if o and gid in o["group_ids"]:
        times.add(parse_time(o["expires_at"]))
    for t in sorted(t for t in times if t>now):
        if policy_for(m,t,gid)[0]["enabled"]:
            return iso(t)
    return None


def refresh_policy():
    """Maintain derived files for diagnostics only. Legacy policy.json is always OPEN."""
    global policy_written
    p = open_policy()
    now = now_utc()
    policies = {g["id"]:policy_for(manager,now,g["id"])[0] for g in server_config["groups"]}
    revision = digest(policies)
    if policy_written != revision:
        try:
            atomic(DATA / "policy.json",p)
            atomic(DATA / "policies.json",policies)
            policy_written = revision
        except OSError:
            LOG.exception("Could not write derived policies; HTTP policy remains authoritative")


def save(m):
    global manager
    m = validate(m)
    atomic(DATA / "manager.json",m)
    manager = m
    refresh_policy()


def valid_account(u, p):
    if (not isinstance(u, str) or not isinstance(p, str) or not 1 <= len(u) <= 80
            or u != u.strip() or not 1 <= len(p) <= 256 or p == "REPLACE_WITH_LONG_RANDOM_PASSWORD"
            or any(ord(c) < 32 or 0xD800 <= ord(c) <= 0xDFFF for c in u + p)):
        raise ValueError("관리자 계정 1~80자, 비밀번호 1~256자 (제어 문자 제외)")
    return u, p


def make_password(p):
    salt = secrets.token_bytes(16)
    key = hashlib.pbkdf2_hmac("sha256", p.encode(), salt, PBKDF2_ROUNDS)
    return {"algorithm": "pbkdf2-sha256", "iterations": PBKDF2_ROUNDS, "salt": salt.hex(), "hash": key.hex()}


def validate_password_record(record):
    if (not isinstance(record, dict) or record.get("algorithm") != "pbkdf2-sha256"
            or type(record.get("iterations")) is not int
            or not PBKDF2_ROUNDS <= record["iterations"] <= 2_000_000
            or not isinstance(record.get("salt"), str) or not re.fullmatch("[0-9a-f]{32}", record["salt"])
            or not isinstance(record.get("hash"), str) or not re.fullmatch("[0-9a-f]{64}", record["hash"])):
        raise ValueError("invalid administrator password record")
    return record


def verify_password(p, record):
    if not isinstance(p, str) or not 1 <= len(p) <= 256 or any(0xD800 <= ord(c) <= 0xDFFF for c in p):
        return False
    key = hashlib.pbkdf2_hmac("sha256", p.encode(), bytes.fromhex(record["salt"]), record["iterations"])
    return hmac.compare_digest(key, bytes.fromhex(record["hash"]))


def read_external():
    with open(ADMIN_ENV, "rb") as f:
        raw = f.read(8193)
    if len(raw) > 8192:
        raise ValueError("admin.env too large")
    fingerprint = hashlib.sha256(raw).digest()
    entries = {}
    for line in raw.decode("utf-8-sig").splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        key, sep, value = line.partition("=")
        key = key.strip()
        if not sep or key not in {"ADMIN_USER", "ADMIN_PASSWORD"} or key in entries:
            raise ValueError("invalid admin.env")
        entries[key] = value.strip()
    return fingerprint, valid_account(entries.get("ADMIN_USER", ""), entries.get("ADMIN_PASSWORD", ""))


def save_credentials(u, record, source):
    global credentials, credential_source, credential_warning
    atomic(DATA / "auth.json", {"schema_version": 1, "username": u, "password": record, "source": source})
    if credentials is not None and (u, record) != credentials:
        sessions.clear()
        attempts.clear()
        LOG.info("Administrator credentials changed; sessions revoked")
    credentials, credential_source, credential_warning = (u, record), source, ""


def initialize_credentials():
    global credentials, credential_source, external_fingerprint, credential_warning
    credentials, external_fingerprint, credential_warning = None, None, ""
    path = DATA / "auth.json"
    if path.exists():
        auth = json.loads(path.read_text(encoding="utf-8"))
        if auth.get("schema_version") != 1 or auth.get("source") not in {"managed", "admin.env"}:
            raise ValueError("invalid auth.json schema")
        u, _ = valid_account(auth.get("username"), "placeholder-valid")
        credentials = (u, validate_password_record(auth.get("password")))
        credential_source = auth["source"]
    elif ADMIN_ENV:
        fingerprint, (u, p) = read_external()
        save_credentials(u, make_password(p), "admin.env")
        external_fingerprint = fingerprint
    else:
        u, p = valid_account(os.getenv("ADMIN_USER", "admin"), os.getenv("ADMIN_PASSWORD", ""))
        save_credentials(u, make_password(p), "managed")
    refresh_credentials()


def refresh_credentials():
    global external_fingerprint, credential_warning
    if credential_source != "admin.env":
        return
    try:
        if not ADMIN_ENV:
            raise ValueError("admin.env path missing")
        fingerprint, (u, p) = read_external()
        if fingerprint != external_fingerprint:
            if u != credentials[0] or not verify_password(p, credentials[1]):
                save_credentials(u, make_password(p), "admin.env")
            external_fingerprint = fingerprint
        credential_warning = ""
    except (OSError, ValueError, UnicodeError):
        if not credential_warning:
            LOG.warning("Invalid/unavailable admin.env; keeping last valid password hash")
        credential_warning = "admin.env 읽기 실패: 마지막으로 유효했던 계정을 유지합니다."


def valid_url(value):
    if (not isinstance(value, str) or not value or len(value) > 512
            or any(ord(c) <= 32 or ord(c) >= 127 for c in value) or "\\" in value):
        raise ValueError("HTTPS 서버 주소를 입력하세요")
    try:
        u = urlsplit(value)
        host = u.hostname
        port = u.port
        if (u.scheme != "https" or not host or u.username is not None or u.password is not None
                or u.path not in ("", "/") or u.query or u.fragment or "?" in value or "#" in value
                or not 1 <= (port if port is not None else 443) <= 65535 or u.netloc.endswith(":")):
            raise ValueError()
        try:
            ipaddress.ip_address(host)
        except ValueError:
            if not DOMAIN.fullmatch(host) or len(host) > 253 or host.rsplit(".", 1)[-1].isdigit():
                raise ValueError()
        return "https://" + ("[" + host + "]" if ":" in host else host) + (":" + str(port) if port and port != 443 else "")
    except ValueError:
        raise ValueError("HTTPS origin만 허용합니다 (예: https://control.example.com, 경로/쿼리/계정 제외)") from None


def valid_token(value, new=False):
    if (not isinstance(value, str) or value == "REPLACE_WITH_SHARED_RANDOM_TOKEN"
            or not re.fullmatch(r"[!-~]{1,512}", value) or (new and len(value) < 32)):
        raise ValueError("새 토큰은 공백 없이 출력 가능한 ASCII 32~512자여야 합니다")
    return value


def normalize_server_config(config):
    if config.get("schema_version") != 2:
        raise ValueError("invalid server.json schema")
    legacy = config.get("legacy_token")
    if legacy is not None:
        legacy = valid_token(legacy)
    groups = config["groups"]
    if not isinstance(groups,list) or len(groups)>MAX_GROUPS:
        raise ValueError("그룹 최대 32개")
    tokens = {legacy} if legacy else set()
    ids, names, clean = set(), set(), []
    for g in groups:
        gid, title, token = ident(g["id"]),name(g["name"]),valid_token(g["token"],new=True)
        if gid in ids or title.casefold() in names or token in tokens or gid == "legacy":
            raise ValueError("그룹 이름, ID 또는 토큰 중복")
        ids.add(gid); names.add(title.casefold()); tokens.add(token)
        clean.append({"id":gid,"name":title,"token":token})
    return {"schema_version":2,"legacy_token":legacy,"public_url":valid_url(config["public_url"]),"groups":clean}


def save_server_config(config):
    global server_config, SERVER_URL, SERVER_HOST
    clean = normalize_server_config(config)
    atomic(DATA / "server.json",clean)
    server_config, SERVER_URL = clean, clean["public_url"]
    SERVER_HOST = urlsplit(SERVER_URL).hostname


def initialize_server_config():
    path = DATA / "server.json"
    if path.exists():
        config = json.loads(path.read_text(encoding="utf-8"))
        if config.get("schema_version")==1:
            config={"schema_version":2,"legacy_token":config["client_token"],"public_url":config["public_url"],"groups":[]}
    else:
        # Bootstrap token remains unassigned and always OPEN, even if it belonged to a previous class.
        token=os.getenv("CLIENT_TOKEN","")
        config={"schema_version":2,"legacy_token":token or None,"public_url":os.getenv("PUBLIC_URL",DEFAULT_URL),"groups":[]}
    save_server_config(config)


def get_group(gid):
    if not isinstance(gid,str):
        return None
    return next((g for g in server_config["groups"] if g["id"]==gid),None)


def token_group(authorization):
    """Return (valid, group_id). Legacy token can connect but can NEVER restrict."""
    raw=authorization.encode()
    legacy=server_config["legacy_token"]
    if legacy and hmac.compare_digest(raw,("Bearer "+legacy).encode()):
        return True,None
    matched=None
    for g in server_config["groups"]:
        if hmac.compare_digest(raw,("Bearer "+g["token"]).encode()):
            matched=g["id"]
    return matched is not None,matched


def fresh_token():
    existing={g["token"] for g in server_config["groups"]}|{server_config["legacy_token"]}
    while True:
        token=secrets.token_hex(32)
        if token not in existing:
            return token


def server_snapshot():
    return {"revision":digest(server_config),"public_url":SERVER_URL,"legacy_enabled":server_config["legacy_token"] is not None,
            "groups":[{"id":g["id"],"name":g["name"]} for g in server_config["groups"]],
            "username":credentials[0],"credential_revision":digest({"username":credentials[0],"password":credentials[1],"source":credential_source}),
            "version":VERSION}


def prune():
    now = time.monotonic()
    for k in list(clients):
        if now - clients[k]["seen"] >= TTL:
            del clients[k]
    for k in list(sessions):
        if sessions[k][0] <= now:
            del sessions[k]
    for k in list(attempts):
        if now - attempts[k][0] >= 300:
            del attempts[k]


def mac(v):
    if not isinstance(v, str):
        raise ValueError("MAC 오류")
    v = re.sub("[:-]", "", v).upper()
    if not re.fullmatch("[0-9A-F]{12}", v) or v in ("000000000000", "FFFFFFFFFFFF"):
        raise ValueError("MAC 오류")
    return v


def client_snapshot(now):
    found=[]
    cached={}
    for (gid,k),v in clients.items():
        if gid not in cached:
            cached[gid]=policy_for(manager,now,gid)[0]
        p=cached[gid]
        found.append({"group_id":gid,"client_id":k,"alias":v["alias"],
            "ttl_remaining_sec":max(0,TTL-int(time.monotonic()-v["seen"])),
            "policy_revision":v["revision"],"synced":v["revision"]==p["revision"]})
    return found


def admin_snapshot(csrf, state=None):
    now=now_utc()
    states=[]
    for g in server_config["groups"]:
        p,st=policy_for(manager,now,g["id"])
        st["name"]=g["name"]
        st["policy_revision"]=p["revision"]
        st["next_restriction_at"]=None if p["enabled"] else next_restriction(manager,now,g["id"])
        states.append(st)
    return {"settings":manager,"settings_revision":digest(manager),"group_states":states,
            "server_time":iso(now),"csrf":csrf,"credential_warning":credential_warning,
            "server":server_snapshot(),"clients":client_snapshot(now),"deployment_ready":deployment_ready()}


def deployment_files():
    return [DATA / "deployment" / n for n in ("ClassControl.Agent.exe", "ClassControl.Manager.exe")]


def deployment_ready():
    bundle = DATA / "deployment-binaries.zip"
    return bundle.is_file() or all(f.is_file() and 0 < f.stat().st_size <= MAX_EXE for f in deployment_files())


def check_pe(data):
    # Format sanity only; this is not Authenticode/signature verification.
    if len(data) < 68 or data[:2] != b"MZ":
        raise ValueError("Windows PE 실행 파일이 필요합니다")
    offset = struct.unpack_from("<I", data, 0x3c)[0]
    if offset < 64 or offset + 4 > len(data) or data[offset:offset + 4] != b"PE\0\0":
        raise ValueError("Windows PE 헤더 오류")


def pack_binaries(data):
    if len(data) < 4:
        raise ValueError("설치 파일이 없습니다")
    size = struct.unpack_from("<I", data)[0]
    if not 0 < size <= MAX_EXE or not 0 < len(data) - 4 - size <= MAX_EXE:
        raise ValueError("각 EXE는 최대 32 MiB입니다")
    agent, manager_exe = data[4:4 + size], data[4 + size:]
    check_pe(agent)
    check_pe(manager_exe)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as z:
        z.writestr("ClassControl.Agent.exe", agent)
        z.writestr("ClassControl.Manager.exe", manager_exe)
    return buf.getvalue()


def deployment_zip(token, url, group_id):
    bundle = DATA / "deployment-binaries.zip"
    files = deployment_files()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        if bundle.is_file():
            with zipfile.ZipFile(bundle) as source:
                for f in files:
                    info = source.getinfo(f.name)
                    if not 0 < info.file_size <= MAX_EXE:
                        raise ValueError("deployment archive size invalid")
                    z.writestr(f.name, source.read(info))
        else:
            if not all(f.is_file() and 0 < f.stat().st_size <= MAX_EXE for f in files):
                return 404, {"error": "deployment_not_ready"}, {}
            for f in files:
                z.write(f, f.name)
        z.writestr("installconfig.ini", f"[Server]\r\nurl={url}\r\ntoken={token}\r\ntimeout_ms=5000\r\n\r\n[Client]\r\nalias=\r\nmac=\r\n")
    return 200, buf.getvalue(), {
        "Content-Type": "application/zip",
        "Content-Disposition": f'attachment; filename="ClassControl.Setup-{group_id}.zip"',
        "Cache-Control": "private, no-store",
    }


def result(status, body, headers=None):
    return status, body, headers or {}


def error(status, code):
    return result(status, {"error": code})


def initialize():
    global manager, policy_written
    policy_written=None
    DATA.mkdir(parents=True, exist_ok=True)
    initialize_server_config()
    initialize_credentials()
    path = DATA / "manager.json"
    if path.exists():
        old = json.loads(path.read_text(encoding="utf-8"))
        if old.get("schema_version") in (1,2):
            m = migrate(old)
            # Write once. A failure before the new manager is committed leaves the old data intact.
            backup=DATA / ("manager.v"+str(old["schema_version"])+".backup.json")
            if not backup.exists():
                atomic(backup,old)
        else:
            m=old
        save(m)
    else:
        save(default_manager())


def ticker():
    while True:
        time.sleep(1)
        try:
            with LOCK:
                refresh_credentials()
                prune()
                refresh_policy()
        except Exception:
            LOG.exception("Background refresh failed")


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(15)

    def reply(self, response):
        status, payload, headers = response
        body = payload if isinstance(payload, bytes) else json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(status)
        headers = {
            "Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer",
            "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
            **headers, "Content-Length": str(len(body)),
        }
        for k, v in headers.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def read_json(self):
        n = int(self.headers.get("Content-Length", "0"))
        if not 0 < n <= MAX_BODY or self.headers.get_content_type() != "application/json":
            raise ValueError("요청 형식 또는 크기 오류")
        d = json.loads(self.rfile.read(n))
        if not isinstance(d, dict):
            raise ValueError("JSON 객체 필요")
        return d

    def read_upload(self):
        n = int(self.headers.get("Content-Length", "0"))
        if self.headers.get_content_type() != "application/octet-stream" or not 4 < n <= 2 * MAX_EXE + 4:
            raise ValueError("설치 파일 형식 또는 크기 오류")
        data = self.rfile.read(n)
        if len(data) != n:
            raise ValueError("설치 파일 전송이 완료되지 않았습니다")
        return pack_binaries(data)

    def auth_session(self):
        session = sessions.get(self.session_id())
        if session is None:
            return None, error(401, "login_required")
        if not hmac.compare_digest(self.headers.get("X-CSRF-Token", "").encode(), session[1].encode()):
            return None, error(403, "csrf")
        return session, None

    def check_password(self, password, username=None):
        ip, now = self.client_address[0], time.monotonic()
        t, n = attempts.get(ip, (now, 0))
        if n >= 5:
            return error(429, "login_rate_limited")
        matched = verify_password(password, credentials[1])
        if username is not None:
            matched = hmac.compare_digest(username.encode(), credentials[0].encode()) and matched
        if not matched:
            if len(attempts) >= 4096 and ip not in attempts:
                return error(429, "login_rate_limited")
            attempts[ip] = t, n + 1
            return error(401, "invalid_credentials")
        attempts.pop(ip, None)
        return None

    def session_id(self):
        try:
            c = SimpleCookie()
            c.load(self.headers.get("Cookie", ""))
            return c["cc_session"].value if "cc_session" in c else ""
        except CookieError:
            return ""

    def do_GET(self):
        self.route("GET")

    def do_POST(self):
        self.route("POST")

    def route(self, method):
        try:
            parts = urlsplit(self.path)
            p = parts.path
            query = parse_qs(parts.query)
            assets = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"), "/style.css": ("style.css", "text/css")}
            if method == "GET" and p in assets:
                filename, kind = assets[p]
                response = result(200, (STATIC / filename).read_bytes(), {"Content-Type": kind + "; charset=utf-8"})
            elif method == "GET" and p == "/health":
                response = result(200, {"status": "ok"})
            elif method == "POST" and p == "/api/admin/deployment/upload":
                # Authenticate before reading large bodies. Recheck after transfer.
                with LOCK:
                    prune()
                    refresh_credentials()
                    _, denied = self.auth_session()
                if denied:
                    return self.reply(denied)
                if not DEPLOYMENT_SLOT.acquire(blocking=False):
                    return self.reply(error(429, "deployment_busy"))
                try:
                    blob = self.read_upload()
                    with LOCK:
                        prune()
                        refresh_credentials()
                        session, denied = self.auth_session()
                        if denied:
                            response = denied
                        else:
                            atomic_bytes(DATA / "deployment-binaries.zip", blob)
                            response = result(200, admin_snapshot(session[1], refresh_policy()))
                finally:
                    DEPLOYMENT_SLOT.release()
            else:
                d = self.read_json() if method == "POST" else {}
                with LOCK:
                    prune()
                    if p.startswith("/api/admin/") or p == "/api/login":
                        refresh_credentials()
                    response = self.dispatch(method, p, d, query)
                    download_config = None
                    if response is None:
                        group = get_group(query.get("group_id", [""])[0])
                        if group is None:
                            response = error(400, "group_required")
                        else:
                            download_config = (group["token"], SERVER_URL, group["id"])
                # Do not hold policy/heartbeat mutex during ZIP creation or network writes.
                if response is None:
                    if not DEPLOYMENT_SLOT.acquire(blocking=False):
                        return self.reply(error(429, "deployment_busy"))
                    try:
                        return self.reply(deployment_zip(*download_config))
                    finally:
                        DEPLOYMENT_SLOT.release()
            self.reply(response)
        except UnicodeError:
            self.reply(error(400, "invalid_request"))
        except (ValueError, KeyError, TypeError) as e:
            self.reply(result(400, {"error": "invalid_request", "detail": str(e)}))
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            pass
        except Exception:
            LOG.exception("Request failed")
            self.reply(error(500, "internal_error"))

    def dispatch(self, method, path, d, query):
        if path in ("/policy.json", "/api/v1/register", "/api/v1/heartbeat"):
            valid,gid=token_group(self.headers.get("Authorization",""))
            if not valid:
                return error(401,"unauthorized")
            p,_=policy_for(manager,now_utc(),gid)
            if path == "/policy.json":
                return result(200,p) if method=="GET" else error(405,"method_not_allowed")
            if method!="POST":
                return error(405,"method_not_allowed")
            if path.endswith("/register"):
                k=mac(d["mac"]); key=(gid,k); alias=name(d["alias"])
                if key not in clients and len(clients)>=MAX_CLIENTS:
                    return error(429,"registry_full")
                clients[key]={"alias":alias,"seen":time.monotonic(),"revision":None}
            else:
                k,r=mac(d["client_id"]),d.get("policy_revision"); key=(gid,k)
                if r is not None and (not isinstance(r,str) or not re.fullmatch("[0-9a-f]{64}",r)):
                    raise ValueError("revision 오류")
                if key not in clients:
                    return error(404,"client_not_registered")
                clients[key].update(seen=time.monotonic(),revision=r)
            return result(200,{"client_id":k,"ttl_sec":TTL,"heartbeat_interval_sec":INTERVAL,"policy_revision":p["revision"]})
        if path == "/api/login" and method == "POST":
            now = time.monotonic()
            if not isinstance(d.get("username"), str) or not isinstance(d.get("password"), str):
                raise ValueError("로그인 입력 오류")
            denied = self.check_password(d["password"], d["username"])
            if denied:
                return denied
            sessions.pop(self.session_id(), None)
            if len(sessions) >= 128:
                sessions.pop(next(iter(sessions)))
            sid, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
            sessions[sid] = now + 28800, csrf
            return result(200, {"csrf": csrf}, {"Set-Cookie": f"cc_session={sid}; Path=/; HttpOnly; SameSite=Strict; Max-Age=28800" + ("; Secure" if SECURE else "")})
        if not path.startswith("/api/admin/"):
            return error(404, "not_found")
        sid = self.session_id()
        session = sessions.get(sid)
        if not session:
            return error(401, "login_required")
        csrf = session[1]
        if method == "POST" and not hmac.compare_digest(self.headers.get("X-CSRF-Token", "").encode(), csrf.encode()):
            return error(403, "csrf")
        if path == "/api/admin/logout" and method == "POST":
            sessions.pop(sid, None)
            return result(200, {"ok": True}, {"Set-Cookie": "cc_session=; Path=/; Max-Age=0; HttpOnly; SameSite=Strict" + ("; Secure" if SECURE else "")})
        if path == "/api/admin/deployment/download" and method == "GET":
            return None
        if path == "/api/admin/server" and method == "POST":
            if d.get("base_revision") != digest(server_config):
                return error(409,"server_conflict")
            action=d.get("action")
            if action=="url":
                url=valid_url(d.get("public_url"))
                host=urlsplit(url).hostname
                if any(host in c["web_blocklist"] for c in manager["categories"]):
                    raise ValueError("새 서버 호스트가 제한 목록에 있습니다. 먼저 제거하세요.")
                save_server_config({**server_config,"public_url":url})
            elif action=="group_add":
                g={"id":secrets.token_hex(12),"name":name(d.get("name")),"token":fresh_token()}
                save_server_config({**server_config,"groups":[*server_config["groups"],g]})
            elif action=="group_rename":
                g=get_group(d.get("group_id"))
                if not g:
                    return error(404,"group_not_found")
                save_server_config({**server_config,"groups":[{**x,"name":name(d.get("name"))} if x["id"]==g["id"] else x for x in server_config["groups"]]})
            elif action in ("group_rotate","group_delete","legacy_revoke"):
                if d.get("confirm") is not True:
                    raise ValueError("기존 PC 연결 중단 확인이 필요합니다.")
                denied=self.check_password(d.get("password"))
                if denied:
                    return result(403,denied[1]) if denied[0]==401 else denied
                if action=="legacy_revoke":
                    save_server_config({**server_config,"legacy_token":None})
                    gid=None
                else:
                    g=get_group(d.get("group_id"))
                    if not g:
                        return error(404,"group_not_found")
                    gid=g["id"]
                    if action=="group_delete":
                        o=manager.get("allow_override")
                        # Expired overrides can be safely removed before removing the group.
                        if o and parse_time(o["expires_at"])<=now_utc():
                            save({**manager,"allow_override":None})
                            o=None
                        if any(gid in s["group_ids"] for s in manager["weekly_schedule"]) or (o and gid in o["group_ids"]):
                            raise ValueError("일정 또는 일시 허용에서 그룹을 먼저 제거하세요.")
                        save_server_config({**server_config,"groups":[x for x in server_config["groups"] if x["id"]!=gid]})
                    else:
                        new=fresh_token()
                        save_server_config({**server_config,"groups":[{**x,"token":new} if x["id"]==gid else x for x in server_config["groups"]]})
                for key in list(clients):
                    if key[0]==gid:
                        del clients[key]
                LOG.info("Group credential changed; scoped registrations cleared")
            else:
                raise ValueError("서버 설정 명령 오류")
            refresh_policy()
            return result(200,admin_snapshot(csrf))
        if path == "/api/admin/token/reveal" and method == "POST":
            denied=self.check_password(d.get("password"))
            if denied:
                return result(403,denied[1]) if denied[0]==401 else denied
            g=get_group(d.get("group_id"))
            if not g:
                return error(404,"group_not_found")
            return result(200,{"client_token":g["token"]})
        if path == "/api/admin/account" and method == "POST":
            if d.get("base_revision") != server_snapshot()["credential_revision"]:
                return error(409, "account_conflict")
            denied = self.check_password(d.get("password"))
            if denied:
                return result(403, denied[1]) if denied[0] == 401 else denied
            u, p = valid_account(d.get("username"), d.get("new_password"))
            save_credentials(u, make_password(p), "managed")
            sessions.clear()
            attempts.clear()
            return result(200, {"ok": True}, {"Set-Cookie": "cc_session=; Path=/; Max-Age=0; HttpOnly; SameSite=Strict" + ("; Secure" if SECURE else "")})
        if path == "/api/admin/settings":
            if method=="POST":
                if d.get("base_revision")!=digest(manager):
                    return error(409,"settings_conflict")
                draft=d["settings"]
                if not isinstance(draft,dict):
                    raise ValueError("settings 객체 필요")
                # Ordinary editing cannot forge an active overlay. Expired snapshots may be discarded.
                o=manager["allow_override"]
                draft={**draft,"control_epoch":manager["control_epoch"],"allow_override":o if o and parse_time(o["expires_at"])>now_utc() else None}
                if draft.get("automatic_enabled") is True and not manager["automatic_enabled"] and d.get("confirm_enable") is not True:
                    raise ValueError("일정 제한 활성화 확인이 필요합니다.")
                save(draft)
            return result(200,admin_snapshot(csrf))
        if path == "/api/admin/control" and method=="POST":
            action=d.get("action")
            if action!="stop" and d.get("base_revision")!=digest(manager):
                return error(409,"settings_conflict")
            m={**manager}
            now=now_utc()
            if action=="stop":
                # Persistent global OPEN. Keep an unexpired allowance to avoid shortening a promised break.
                m["automatic_enabled"]=False
                # Even a repeated stop invalidates any in-flight stale enable/save.
                m["control_epoch"]+=1
            elif action=="allow_start":
                if active_override(m,now):
                    return error(409,"allow_already_active")
                p=next((p for p in m["allow_presets"] if p["id"]==d.get("preset_id")),None)
                if p is None:
                    raise ValueError("저장된 일시 허용 버튼을 선택하세요.")
                groups=references(d["group_ids"],group_ids(),"허용 그룹",1)
                a=now.replace(microsecond=0)
                m["allow_override"]={"name":p["name"],"starts_at":iso(a),"expires_at":iso(a+timedelta(minutes=p["duration_min"])),
                    "all_categories":p["all_categories"],"category_ids":p["category_ids"],"group_ids":groups}
            elif action=="allow_end":
                if d.get("confirm") is not True:
                    raise ValueError("일시 허용 종료 확인이 필요합니다.")
                m["allow_override"]=None
            else:
                raise ValueError("지원하지 않는 명령입니다. 즉시 제한 기능은 제거되었습니다.")
            save(m)
            return result(200,admin_snapshot(csrf))
        if path == "/api/admin/clients" and method=="GET":
            return result(200,{"clients":client_snapshot(now_utc())})
        return error(404, "not_found")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        initialize()
    except Exception as exc:
        # No credentials/token are logged.
        raise SystemExit("Initialization failed: check /data manager.json, server.json, auth.json and bootstrap environment (" + type(exc).__name__ + ")") from None
    threading.Thread(target=ticker, daemon=True).start()
    LOG.info("ClassControl %s listening on port %s", VERSION, os.getenv("PORT", "8080"))
    ThreadingHTTPServer(("0.0.0.0", int(os.getenv("PORT", "8080"))), Handler).serve_forever()
