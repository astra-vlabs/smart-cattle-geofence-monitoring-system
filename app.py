"""
Smart Cattle Collar - Flask Control Dashboard
-----------------------------------------------
Features:
  - Login page (session-based)
  - Live dashboard with Leaflet map, clickable marker showing sensor info
  - In-app alert popups (toast) when alert = true
  - Analytics page (temperature/humidity history charts)
  - SQLite database logging every reading
  - On startup: lists available COM ports, user picks by number,
    Flask only starts once the serial connection is confirmed open

Run:
    pip install flask pyserial
    python app.py

Then open http://127.0.0.1:5000
Login: admin / admin123   (change CREDENTIALS below before real use)
"""

import json
import sqlite3
import sys
import threading
import time
from datetime import datetime

import serial
import serial.tools.list_ports
from flask import (
    Flask, jsonify, redirect, render_template_string,
    request, session, url_for
)

# ==================================================================
# CONFIG
# ==================================================================
BAUD_RATE = 115200
DB_PATH = "cattle_data.db"
SECRET_KEY = "change-this-secret-key-before-real-deployment"

CREDENTIALS = {
    "admin": "admin123"   # <-- change before real use
}

FENCE_LAT = -17.829248
FENCE_LON = 31.022088
FENCE_RADIUS_M = 200.0

# ==================================================================
# DATABASE
# ==================================================================
def init_db():
    conn = sqlite3.connect(DB_PATH)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS readings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            recorded_at TEXT NOT NULL,
            gps_fix INTEGER,
            lat REAL,
            lon REAL,
            fence_dist_m REAL,
            fence_breach INTEGER,
            body_temp_c REAL,
            ambient_temp_c REAL,
            ambient_hum REAL,
            health_alert INTEGER,
            alert INTEGER
        )
    """)
    conn.commit()
    conn.close()


def log_reading(data):
    conn = sqlite3.connect(DB_PATH)
    conn.execute("""
        INSERT INTO readings
        (recorded_at, gps_fix, lat, lon, fence_dist_m, fence_breach,
         body_temp_c, ambient_temp_c, ambient_hum, health_alert, alert)
        VALUES (?,?,?,?,?,?,?,?,?,?,?)
    """, (
        datetime.now().isoformat(timespec="seconds"),
        int(bool(data.get("gps_fix"))),
        data.get("lat"),
        data.get("lon"),
        data.get("fence_dist_m"),
        int(bool(data.get("fence_breach"))),
        data.get("body_temp_c"),
        data.get("ambient_temp_c"),
        data.get("ambient_hum"),
        int(bool(data.get("health_alert"))),
        int(bool(data.get("alert"))),
    ))
    conn.commit()
    conn.close()


def fetch_recent(limit=100):
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "SELECT * FROM readings ORDER BY id DESC LIMIT ?", (limit,)
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


# ==================================================================
# SERIAL PORT SELECTION (blocking, happens before Flask starts)
# ==================================================================
def choose_serial_port():
    ports = list(serial.tools.list_ports.comports())
    if not ports:
        print("No COM ports found. Plug in the ESP32 and restart.")
        sys.exit(1)

    print("\nAvailable COM ports:")
    for i, p in enumerate(ports, start=1):
        print(f"  {i}. {p.device}  -  {p.description}")

    while True:
        choice = input(f"\nSelect a port (1-{len(ports)}): ").strip()
        if choice.isdigit() and 1 <= int(choice) <= len(ports):
            chosen = ports[int(choice) - 1].device
            break
        print("Invalid choice, try again.")

    print(f"Connecting to {chosen} at {BAUD_RATE} baud...")
    try:
        ser = serial.Serial(chosen, BAUD_RATE, timeout=2)
        time.sleep(2)  # allow ESP32 to reset after port opens
        print(f"Connected to {chosen}.\n")
        return ser
    except serial.SerialException as e:
        print(f"Failed to open {chosen}: {e}")
        sys.exit(1)


# ==================================================================
# SHARED STATE + BACKGROUND SERIAL READER
# ==================================================================
latest_reading = {
    "gps_fix": False, "gps_simulated": False, "lat": 0.0, "lon": 0.0,
    "fence_dist_m": 0.0, "fence_breach": False,
    "body_temp_c": None, "ambient_temp_c": None, "ambient_hum": None,
    "health_alert": False, "alert": False, "connected": True,
}
state_lock = threading.Lock()
ser_global = None


def serial_reader():
    while True:
        try:
            line = ser_global.readline().decode("utf-8", errors="ignore").strip()
            if not line:
                continue
            try:
                data = json.loads(line)
            except json.JSONDecodeError:
                continue

            if "gps_fix" in data:
                with state_lock:
                    latest_reading.update(data)
                    latest_reading["connected"] = True
                log_reading(data)
            else:
                print("[esp32]", data)

        except serial.SerialException as e:
            print(f"[serial] lost connection: {e}")
            with state_lock:
                latest_reading["connected"] = False
            time.sleep(3)
        except Exception as e:
            print(f"[serial] error: {e}")
            time.sleep(1)


# ==================================================================
# FLASK APP
# ==================================================================
app = Flask(__name__)
app.secret_key = SECRET_KEY


def login_required(view):
    def wrapped(*args, **kwargs):
        if not session.get("logged_in"):
            return redirect(url_for("login"))
        return view(*args, **kwargs)
    wrapped.__name__ = view.__name__
    return wrapped


# ---------------- TEMPLATES (inline for single-file simplicity) ----------------

BASE_STYLE = """
<style>
  * { box-sizing: border-box; }
  body { font-family: 'Segoe UI', Arial, sans-serif; background: #0b1220; color: #e6edf3; margin: 0; }
  nav { background: #111a2e; padding: 14px 24px; display: flex; justify-content: space-between;
        align-items: center; border-bottom: 1px solid #1f2b45; }
  nav .brand { font-weight: 700; color: #38bdf8; font-size: 1.2em; }
  nav a { color: #94a3b8; text-decoration: none; margin-left: 20px; font-size: 0.95em; }
  nav a:hover { color: #e6edf3; }
  .container { padding: 28px; max-width: 1100px; margin: 0 auto; }
  .card { background: #111a2e; border: 1px solid #1f2b45; border-radius: 12px;
          padding: 20px; margin-bottom: 18px; }
  .grid { display: grid; grid-template-columns: 1fr 1fr; gap: 18px; }
  .stat-label { color: #94a3b8; font-size: 0.8em; text-transform: uppercase; letter-spacing: 0.05em; }
  .stat-value { font-size: 1.9em; font-weight: 700; margin-top: 4px; }
  .ok { color: #4ade80; }
  .bad { color: #f87171; }
  .warn { color: #facc15; }
  #map { height: 380px; border-radius: 10px; }
  table { width: 100%; border-collapse: collapse; font-size: 0.9em; }
  th, td { text-align: left; padding: 8px 10px; border-bottom: 1px solid #1f2b45; }
  th { color: #94a3b8; font-weight: 600; }
  .toast { position: fixed; top: 20px; right: 20px; background: #7f1d1d; color: #fff;
           padding: 16px 20px; border-radius: 10px; box-shadow: 0 8px 24px rgba(0,0,0,0.4);
           display: none; z-index: 999; max-width: 320px; }
  .toast.show { display: block; animation: slidein 0.3s ease-out; }
  @keyframes slidein { from { transform: translateX(40px); opacity: 0; } to { transform: translateX(0); opacity: 1; } }
  .login-box { max-width: 360px; margin: 90px auto; background: #111a2e; padding: 32px;
               border-radius: 14px; border: 1px solid #1f2b45; }
  .login-box h1 { color: #38bdf8; font-size: 1.4em; text-align: center; }
  input { width: 100%; padding: 10px 12px; margin: 8px 0; border-radius: 8px;
          border: 1px solid #1f2b45; background: #0b1220; color: #e6edf3; }
  button { width: 100%; padding: 11px; border-radius: 8px; border: none; background: #38bdf8;
           color: #0b1220; font-weight: 700; cursor: pointer; margin-top: 10px; }
  button:hover { background: #0ea5e9; }
  .error { color: #f87171; font-size: 0.9em; text-align: center; }
</style>
"""

LOGIN_HTML = """
<!DOCTYPE html><html><head><title>Login - Cattle Collar</title>""" + BASE_STYLE + """
</head><body>
  <div class="login-box">
    <h1>🐄 Smart Cattle Collar</h1>
    <form method="POST">
      <input type="text" name="username" placeholder="Username" required>
      <input type="password" name="password" placeholder="Password" required>
      <button type="submit">Log In</button>
      {% if error %}<p class="error">{{ error }}</p>{% endif %}
    </form>
  </div>
</body></html>
"""

DASHBOARD_HTML = """
<!DOCTYPE html><html><head><title>Dashboard - Cattle Collar</title>
<link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css"/>
""" + BASE_STYLE + """
</head><body>
<nav>
  <span class="brand">🐄 Cattle Collar</span>
  <div>
    <a href="/dashboard">Dashboard</a>
    <a href="/analytics">Analytics</a>
    <a href="/logout">Logout</a>
  </div>
</nav>
<div class="container">
  <div class="grid">
    <div class="card">
      <div class="stat-label">Connection</div>
      <div id="conn" class="stat-value">--</div>
    </div>
    <div class="card">
      <div class="stat-label">Overall Status</div>
      <div id="overall" class="stat-value">--</div>
    </div>
    <div class="card">
      <div class="stat-label">Body Temp</div>
      <div id="body" class="stat-value">--</div>
    </div>
    <div class="card">
      <div class="stat-label">Ambient Temp / Humidity</div>
      <div id="ambient" class="stat-value">--</div>
    </div>
  </div>

  <div class="card">
    <div class="stat-label" style="margin-bottom:10px;">Live Location (click marker for details)</div>
    <div id="map"></div>
  </div>

  <div class="card">
    <div class="stat-label" style="margin-bottom:10px;">Recent Readings</div>
    <table id="history">
      <thead><tr><th>Time</th><th>Body °C</th><th>Ambient °C</th><th>Humidity %</th><th>Fence</th><th>Alert</th></tr></thead>
      <tbody></tbody>
    </table>
  </div>
</div>

<div id="toast" class="toast"></div>

<script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"></script>
<script>
const FENCE_LAT = {{ fence_lat }};
const FENCE_LON = {{ fence_lon }};
const FENCE_RADIUS = {{ fence_radius }};

const map = L.map('map').setView([FENCE_LAT, FENCE_LON], 15);
L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', {
  attribution: '&copy; OpenStreetMap contributors'
}).addTo(map);

L.circle([FENCE_LAT, FENCE_LON], { radius: FENCE_RADIUS, color: '#38bdf8', fillOpacity: 0.08 }).addTo(map);

const cowIcon = L.divIcon({
  html: '<div style="font-size:28px; transform: translate(-50%,-100%);">📍🐄</div>',
  className: '', iconSize: [0,0]
});
let marker = L.marker([FENCE_LAT, FENCE_LON], { icon: cowIcon }).addTo(map);
marker.bindPopup('Waiting for first reading...').openPopup();

let lastAlertShown = false;

function showToast(msg) {
  const t = document.getElementById('toast');
  t.innerText = msg;
  t.classList.add('show');
  setTimeout(() => t.classList.remove('show'), 6000);
}

function refresh() {
  fetch('/api/latest').then(r => r.json()).then(d => {
    document.getElementById('conn').innerHTML =
      d.connected ? '<span class="ok">ONLINE</span>' : '<span class="bad">OFFLINE</span>';
    document.getElementById('overall').innerHTML =
      d.alert ? '<span class="bad">🚨 ALERT</span>' : '<span class="ok">✅ NORMAL</span>';
    document.getElementById('body').innerText =
      (d.body_temp_c ?? '--') + ' °C';
    document.getElementById('ambient').innerText =
      (d.ambient_temp_c ?? '--') + ' °C / ' + (d.ambient_hum ?? '--') + '%';

    if (d.gps_fix || d.gps_simulated) {
      const pos = [d.lat, d.lon];
      marker.setLatLng(pos);
      const wasOpen = marker.isPopupOpen();
      marker.setPopupContent(
        `<b>🐄 Cow #01${d.gps_simulated ? ' (simulated GPS)' : ''}</b><br>Body: ${d.body_temp_c} °C<br>Ambient: ${d.ambient_temp_c} °C<br>` +
        `Humidity: ${d.ambient_hum}%<br>Fence dist: ${Math.round(d.fence_dist_m)} m<br>` +
        `${d.fence_breach ? 'BREACH' : 'Inside fence'}`
      );
      if (wasOpen) marker.openPopup();
      map.panTo(pos);
    }

    if (d.alert && !lastAlertShown) {
      showToast('🚨 Alert: ' + (d.fence_breach ? 'Geofence breach! ' : '') +
                 (d.health_alert ? 'Abnormal body temperature!' : ''));
    }
    lastAlertShown = d.alert;
  });

  fetch('/api/history?limit=15').then(r => r.json()).then(rows => {
    const tbody = document.querySelector('#history tbody');
    tbody.innerHTML = '';
    rows.forEach(row => {
      const tr = document.createElement('tr');
      tr.innerHTML = `<td>${row.recorded_at}</td><td>${row.body_temp_c ?? '--'}</td>` +
        `<td>${row.ambient_temp_c ?? '--'}</td><td>${row.ambient_hum ?? '--'}</td>` +
        `<td>${row.fence_breach ? 'BREACH' : 'OK'}</td>` +
        `<td>${row.alert ? '🚨' : '✅'}</td>`;
      tbody.appendChild(tr);
    });
  });
}

refresh();
setInterval(refresh, 4000);
</script>
</body></html>
"""

ANALYTICS_HTML = """
<!DOCTYPE html><html><head><title>Analytics - Cattle Collar</title>
<script src="https://cdn.jsdelivr.net/npm/chart.js"></script>
""" + BASE_STYLE + """
</head><body>
<nav>
  <span class="brand">🐄 Cattle Collar</span>
  <div>
    <a href="/dashboard">Dashboard</a>
    <a href="/analytics">Analytics</a>
    <a href="/logout">Logout</a>
  </div>
</nav>
<div class="container">
  <div class="card">
    <div class="stat-label" style="margin-bottom:10px;">Temperature History</div>
    <canvas id="tempChart" height="90"></canvas>
  </div>
  <div class="card">
    <div class="stat-label" style="margin-bottom:10px;">Humidity History</div>
    <canvas id="humChart" height="90"></canvas>
  </div>
  <div class="card grid">
    <div><div class="stat-label">Total Readings Logged</div><div id="totalCount" class="stat-value">--</div></div>
    <div><div class="stat-label">Total Alerts</div><div id="alertCount" class="stat-value warn">--</div></div>
  </div>
</div>
<script>
fetch('/api/history?limit=200').then(r => r.json()).then(rows => {
  rows = rows.reverse();
  const labels = rows.map(r => r.recorded_at.split('T')[1] || r.recorded_at);
  const body = rows.map(r => r.body_temp_c);
  const ambient = rows.map(r => r.ambient_temp_c);
  const hum = rows.map(r => r.ambient_hum);

  new Chart(document.getElementById('tempChart'), {
    type: 'line',
    data: { labels, datasets: [
      { label: 'Body Temp (°C)', data: body, borderColor: '#f87171', tension: 0.3 },
      { label: 'Ambient Temp (°C)', data: ambient, borderColor: '#38bdf8', tension: 0.3 }
    ]},
    options: { plugins: { legend: { labels: { color: '#e6edf3' } } },
      scales: { x: { ticks: { color: '#94a3b8' } }, y: { ticks: { color: '#94a3b8' } } } }
  });

  new Chart(document.getElementById('humChart'), {
    type: 'line',
    data: { labels, datasets: [
      { label: 'Humidity (%)', data: hum, borderColor: '#4ade80', tension: 0.3 }
    ]},
    options: { plugins: { legend: { labels: { color: '#e6edf3' } } },
      scales: { x: { ticks: { color: '#94a3b8' } }, y: { ticks: { color: '#94a3b8' } } } }
  });

  document.getElementById('totalCount').innerText = rows.length;
  document.getElementById('alertCount').innerText = rows.filter(r => r.alert).length;
});
</script>
</body></html>
"""

# ---------------- ROUTES ----------------

@app.route("/", methods=["GET"])
def root():
    return redirect(url_for("dashboard") if session.get("logged_in") else url_for("login"))


@app.route("/login", methods=["GET", "POST"])
def login():
    error = None
    if request.method == "POST":
        u = request.form.get("username", "")
        p = request.form.get("password", "")
        if CREDENTIALS.get(u) == p:
            session["logged_in"] = True
            session["username"] = u
            return redirect(url_for("dashboard"))
        error = "Invalid username or password."
    return render_template_string(LOGIN_HTML, error=error)


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/dashboard")
@login_required
def dashboard():
    return render_template_string(
        DASHBOARD_HTML,
        fence_lat=FENCE_LAT, fence_lon=FENCE_LON, fence_radius=FENCE_RADIUS_M
    )


@app.route("/analytics")
@login_required
def analytics():
    return render_template_string(ANALYTICS_HTML)


@app.route("/api/latest")
@login_required
def api_latest():
    with state_lock:
        return jsonify(latest_reading)


@app.route("/api/history")
@login_required
def api_history():
    limit = request.args.get("limit", 50, type=int)
    return jsonify(fetch_recent(limit))


# ==================================================================
# ENTRY POINT
# ==================================================================
if __name__ == "__main__":
    init_db()
    ser_global = choose_serial_port()

    reader_thread = threading.Thread(target=serial_reader, daemon=True)
    reader_thread.start()

    print("Starting dashboard at http://127.0.0.1:5000")
    print("Login with the credentials set in CREDENTIALS.\n")
    app.run(debug=False, host="0.0.0.0", port=5000)
