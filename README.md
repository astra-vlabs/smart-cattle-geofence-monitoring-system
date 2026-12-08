# Smart Cattle Management and Geo-Fence Monitoring System

An ESP32 cattle collar reports an animal's GPS position, body temperature and ambient conditions. It
checks a circular geo-fence and body-temperature limits on the collar itself, sends SMS alerts through
a SIM800L, and streams readings to a Flask dashboard that maps the animal, raises alerts and logs
history to SQLite.

```
ESP32 collar (GPS, DS18B20, DHT, SIM800L) ──USB serial, JSON lines @115200──▶ Flask dashboard (app.py) ──▶ browser
        └── own Wi-Fi AP "CattleCollar_01" → http://192.168.4.1 (field view, /data JSON)
```

## Key features

**Collar firmware** (`cattle_collar/cattle_collar.ino`)

- Takes a reading every 5 s: GPS fix (TinyGPS++), body temperature (DS18B20), and ambient
  temperature/humidity (DHT, decoded with the DHT22 protocol).
- **Geo-fence**: a centre point plus a radius (default 200 m) computed on the collar.
- **Health alert** when body temperature is outside `BODY_TEMP_LOW`–`BODY_TEMP_HIGH`. The current
  prototype thresholds are 32–35 °C; the realistic livestock values (37.0–39.5 °C) are kept as
  comments in the sketch.
- **SMS alert** through the SIM800L on a fence breach or abnormal temperature, at most once per minute.
- Green LED for system OK and red LED for alert.
- Prints one JSON object per reading over USB serial.
- Hosts its own Wi-Fi access point with a status page (`/`) and a JSON endpoint (`/data`).
- **GPS simulation fallback** (`SIMULATE_GPS_IF_NO_FIX = true`): when there is no fix, the collar
  reports a jittered position near a fixed point, flagged as `gps_simulated`. **This is not real
  location data.** Set the flag to `false` once the GPS module gets genuine fixes.

**Dashboard** (`app.py`)

- At start-up it lists COM ports and asks you to pick one. Flask starts only after the serial port opens.
- Session-based login.
- Live dashboard: Leaflet map with the geo-fence circle and an animal marker (the popup shows sensor
  values and whether the position is simulated), plus toast pop-ups when `alert` is true.
- Analytics page with temperature and humidity history charts.
- Every reading is logged to SQLite (`cattle_data.db`).
- JSON API: `/api/latest` and `/api/history`.

## Hardware

| Component | ESP32 pin |
|---|---|
| NEO-6M GPS | UART2: RX2 GPIO16 ← GPS TX, TX2 GPIO17 → GPS RX |
| SIM800L | UART1: RX1 GPIO4 ← SIM TX, TX1 GPIO2 → SIM RX |
| DHT sensor (ambient) | GPIO13 |
| DS18B20 (body temperature, 4.7 kΩ pull-up) | GPIO14 |
| Green LED / red LED | GPIO25 / GPIO26 |

## Software requirements

- Arduino IDE with the ESP32 core. Libraries: **TinyGPS++**, **DHTesp**, **OneWire**,
  **DallasTemperature**, **ArduinoJson**
- Python 3 with `flask` and `pyserial`

## Configuration

| Where | Setting |
|---|---|
| `cattle_collar.ino` | `FENCE_LAT`, `FENCE_LON`, `FENCE_RADIUS`; `BODY_TEMP_HIGH` / `BODY_TEMP_LOW`; `SIMULATE_GPS_IF_NO_FIX`; `AP_SSID` / `AP_PASSWORD`; `farmerNumber` (SMS recipient, **set your own number**); `READING_INTERVAL_MS`, `SMS_COOLDOWN_MS` |
| `app.py` | `FENCE_LAT`, `FENCE_LON`, `FENCE_RADIUS_M` (keep these the same as the collar); `BAUD_RATE` (115200); `DB_PATH`; `SECRET_KEY`; `CREDENTIALS` |

The dashboard ships with the demo login `admin` / `admin123` and a placeholder `SECRET_KEY`.
**Change both before any real use.**

## Running

1. Flash `cattle_collar/cattle_collar.ino` to the ESP32 and connect it to the PC by USB.
2. Start the dashboard:

   ```bash
   pip install flask pyserial
   python app.py
   ```

3. Pick the collar's COM port from the numbered list.
4. Open <http://127.0.0.1:5000> and log in.

Without the PC, connect to the collar's Wi-Fi AP and open `http://192.168.4.1`.

## Project structure

```
smart-cattle-geofence-monitoring-system/
├── app.py                     Flask dashboard (serial reader, SQLite logging, login, map, analytics, API)
├── cattle_collar/             ESP32 collar firmware
├── cattle_data.db             SQLite reading log (created/updated at runtime)
└── docs/chapter-4-system-design-and-prototype.docx
```
