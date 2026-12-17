*Read this in* [*Portuguese (pt-BR)*](README.pt-BR.md)

# Ghost C2

Command \& Control + Stealer for security demonstrations and labs. Delivers a payload via BadUSB (RP2040), exfiltrates data to a hardened Docker receiver, and provides a real-time dashboard for monitoring compromised hosts. Includes Wazuh and Suricata detection rules so the full attack chain is visible from the defensive side.

> \*\*Warning\*\*: This project is intended exclusively for authorized security testing, education and controlled lab environments. Unauthorized use against systems you do not own or have explicit permission to test is illegal and unethical. The author assumes no responsibility for misuse.

\---

## Architecture

```
┌─────────────┐        USB HID        ┌──────────────────┐
│   RP2040    │ ───────────────────►  │  Target (Win)    │
│  (BadUSB)   │   Keyboard injection  │  Runs stealer    │
└─────────────┘                       └────────┬─────────┘
                                               │ HTTP :8443
                                               ▼
                                      ┌──────────────────┐
                                      │  Ghost C2 Server │
                                      │  (Docker)        │
                                      │  Dashboard + API │
                                      └────────┬─────────┘
                                               │
                                      ┌────────▼─────────┐
                                      │  Wazuh / Suricata│
                                      │  Detection Layer │
                                      └──────────────────┘
```

## Features

**Stealer Agent (s.py)**

* WiFi profiles and passwords (chcp 65001 + XML fallback)
* Saved browser passwords (Chrome, Edge, Brave — ABE-v20 aware)
* Clipboard capture
* Screenshot capture
* Running processes enumeration
* System info (hostname, user, MAC, internal/external IP, privileges)
* File exfiltration (any file from target)
* Reverse shell (PowerShell)
* Keylogger (GetAsyncKeyState with edge detection)
* SAM/SYSTEM dump via esentutl.exe (VSS) with reg save fallback
* Persistence via Registry Run key + VBS launcher
* Auto-reconnect with beacon interval

**Dashboard (app.py)**

* Real-time device overview with ONLINE/OFFLINE status
* Expandable tree view for WiFi networks (grouped by host)
* File browser and exfiltration manager
* Reverse shell terminal
* Keylogger controls (Start, Unlock Monitor 90s, Stop, Clear Log)
* Credential dump (elevated sessions only)
* Privilege badges: `ELEVATED` / `LOCAL`
* HMAC session tokens, rate limiting, IDOR protection
* Responsive layout (mobile/tablet/desktop)

**BadUSB Payloads (RP2040)**

* `code\_stealth.py` — Win+R execution, no elevation
* `code\_elevated.py` — Win+X + UAC bypass for admin shell
* ABNT2 keyboard layout support
* Configurable for NOTEBOOK or DESKTOP targets

**Detection Rules**

* Wazuh rules for persistence, exfiltration, shell activity, credential dump
* Suricata rules for C2 beacon traffic, data exfil patterns, reverse shell

## Project Structure

```
Ghost-C2/
├── README.md
├── README.pt-BR.md
├── rp2040/
│   ├── boot.py                 # USB HID initialization
│   ├── code\_stealth.py         # BadUSB payload (no elevation)
│   ├── code\_elevated.py        # BadUSB payload (Win+X + UAC)
│   └── s.py                    # Stealer agent
├── vps-receiver/
│   ├── .env                    # Pre-configured environment variables
│   ├── docker-compose.yml      # Hardened container definition
│   └── receiver/
│       ├── Dockerfile          # python:3.11-alpine, no shell
│       └── app.py              # C2 server + dashboard
├── cleanup/
│   └── cleanup.ps1             # Full removal script for target
└── detection/
    ├── wazuh\_rules.xml         # Wazuh detection rules
    └── suricata\_rules.rules    # Suricata IDS rules
```

## Prerequisites

* Docker and Docker Compose
* Linux server (Ubuntu 22.04+ recommended)
* RP2040 board with CircuitPython (for BadUSB delivery)
* Adafruit HID library on the RP2040
* Windows 10/11 target machine (for lab testing)

## Installation

### 1\. Clone the repository

```bash
git clone https://github.com/GabrielAlex01/Ghost-C2.git
cd Ghost-C2
```

### 2\. Configure the environment

Edit `vps-receiver/.env` with your keys:

```bash
nano vps-receiver/.env
```

|Variable|Description|Default|
|-|-|-|
|`API\_KEY`|Stealer authentication key|pre-generated|
|`DASHBOARD\_KEY`|Dashboard API key|pre-generated|
|`ADMIN\_USER`|Dashboard login user|`admin`|
|`ADMIN\_PASS`|Dashboard login password|`gh0st`|
|`RATE\_LIMIT\_MAX`|Max requests per window|`60`|
|`LOGIN\_RATE\_LIMIT`|Max login attempts per window|`5`|
|`RATE\_LIMIT\_WINDOW`|Rate limit window in seconds|`60`|
|`SESSION\_SECRET`|Session signing key (auto-generated if empty)|*(empty)*|

### 3\. Deploy with Docker

```bash
cd vps-receiver
sudo docker compose up -d --build
```

Verify:

```bash
sudo docker ps
# ghost-c2 container should be running
curl http://localhost:8443/health
# should return {"status":"ok"}
```

### 4\. Configure the stealer

Edit `rp2040/s.py` and set your server IP:

```python
RECEIVER\_IP = "YOUR\_SERVER\_IP"
RECEIVER\_PORT = "8443"
```

### 5\. Prepare the RP2040

1. Copy `boot.py` to the RP2040 root
2. Choose a payload:

   * `code\_stealth.py` for standard (no elevation)
   * `code\_elevated.py` for admin elevation (Win+X + UAC)
3. Set `DEVICE\_TYPE` in the elevated payload (`"NOTEBOOK"` or `"DESKTOP"`)
4. Rename your chosen payload to `code.py`
5. Copy `code.py` and `s.py` to the RP2040

### 6\. Access the dashboard

Open `http://YOUR\_SERVER\_IP:8443` in a browser and log in with the credentials from `.env`.

## Container Hardening

The Docker container runs with:

* `read\_only: true` — read-only filesystem
* `no-new-privileges` — prevents privilege escalation
* `cap\_drop: ALL` — drops all Linux capabilities
* `mem\_limit: 128m` — memory cap
* `pids\_limit: 30` — process limit
* No shell, no SSH, no wget, no netcat inside the container

## Security

All communication between the stealer and the C2 server is authenticated and protected:

* **API\_KEY** — every request from the stealer includes this key in the `X-API-Key` header; the server rejects any request without a valid key
* **DASHBOARD\_KEY** — separate key for dashboard API endpoints, isolating stealer traffic from panel operations
* **Session Tokens** — HMAC-SHA256 signed tokens with 24-hour expiry, stored as `httponly` + `SameSite=Strict` cookies to prevent XSS and CSRF
* **SESSION\_SECRET** — signing key for session tokens; auto-generated on first run if left empty in `.env`
* **Rate Limiting** — configurable per-window limits for both API requests (`RATE\_LIMIT\_MAX`) and login attempts (`LOGIN\_RATE\_LIMIT`), preventing brute-force
* **IDOR Protection** — file download endpoints validate device ownership, blocking cross-device access

Keys are pre-generated in `.env` and should be changed before any deployment outside a local lab.

## MITRE ATT\&CK Mapping

|Technique|ID|Description|
|-|-|-|
|Replication Through Removable Media|T1091|BadUSB payload delivery|
|Command and Scripting Interpreter: PowerShell|T1059.001|Stealer execution and reverse shell|
|Command and Scripting Interpreter: Windows Command Shell|T1059.003|Payload execution via cmd|
|Boot or Logon Autostart Execution: Registry Run Keys|T1547.001|Persistence via Registry Run|
|Abuse Elevation Control Mechanism: Bypass UAC|T1548.002|Win+X + UAC bypass (elevated payload)|
|Credentials from Password Stores: Browsers|T1555.003|Saved browser passwords|
|Unsecured Credentials: WiFi Passwords|T1552.001|WiFi profile extraction|
|Exfiltration Over C2 Channel|T1041|Data sent to C2 via HTTP|
|Application Layer Protocol: HTTP|T1071.001|C2 communication over HTTP|
|Hide Artifacts: Hidden Window|T1564.003|Stealer runs hidden|
|Input Capture: Keylogging|T1056.001|GetAsyncKeyState keylogger|
|OS Credential Dumping: SAM|T1003.002|SAM/SYSTEM dump via esentutl|

## Cleanup

Run `cleanup/cleanup.ps1` on the target machine as Administrator to remove all traces:

```powershell
powershell -ExecutionPolicy Bypass -File cleanup.ps1
```

The script removes:

* Stealer process and files
* Registry persistence keys
* VBS launcher
* PowerShell command history

## Troubleshooting

|Problem|Solution|
|-|-|
|Docker build fails with DNS error|Check `/etc/resolv.conf` — add `nameserver 8.8.8.8` or `1.1.1.1`|
|Container exits immediately|Run `docker logs ghost-c2` to check for port conflicts or missing env vars|
|WiFi passwords empty on some machines|Ensure target has stored WiFi profiles; some enterprise networks use 802.1X (no local password)|
|Dashboard shows device OFFLINE|Target may have lost network or stealer process was killed; check beacon interval|
|SAM dump fails|Requires elevated session; Defender may block `esentutl.exe` on some builds|
|`docker-compose` command not found|On Ubuntu 22.04+ use `docker compose` (without hyphen)|

## License

This project is provided for educational and authorized security testing purposes only.

## Author

**Gabriel Alex** — [github.com/GabrielAlex01](https://github.com/GabrielAlex01)

