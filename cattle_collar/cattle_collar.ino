/*
  SMART CATTLE MANAGEMENT AND GEO-FENCE MONITORING SYSTEM
  ESP32 Collar Firmware

  Hardware:
    - ESP32 DevKit
    - NEO-6M GPS      -> UART2 (GPIO16 RX2, GPIO17 TX2)
    - SIM800L GSM     -> UART1 (GPIO4 RX1, GPIO2 TX1)
    - DHT sensor      -> GPIO13 (ambient temp/humidity)
                         NOTE: raw byte test confirmed this unit uses
                         16-bit encoding (DHT22/AM2302 protocol), not
                         DHT11's 8-bit int+decimal format, even though
                         it was sold/labelled as DHT11. Using DHTesp
                         with DHTesp::DHT22 decodes it correctly.
    - DS18B20         -> GPIO14 (animal body temp, 4.7k pull-up)
    - Green LED       -> GPIO25 (system OK)
    - Red LED         -> GPIO26 (alert)

  Output:
    Prints one JSON line per reading cycle over USB Serial (115200 baud).
    A Python script (pyserial) reads these lines and feeds a Flask
    dashboard. See cattle_dashboard.py for the reader/Flask side.

  Libraries required (Arduino Library Manager):
    - TinyGPS++          by Mikal Hart
    - DHTesp             by beegee-tokyo   (replaces Adafruit DHT lib)
    - OneWire            by Paul Stoffregen
    - DallasTemperature  by Miles Burton
    - ArduinoJson        by Benoit Blanchon
*/

#include <HardwareSerial.h>
#include <TinyGPS++.h>
#include "DHTesp.h"
#include <OneWire.h>
#include <DallasTemperature.h>
#include <ArduinoJson.h>
#include <WiFi.h>
#include <WebServer.h>

// ---------------- PIN DEFINITIONS ----------------
#define GPS_RX_PIN     16   // ESP32 RX2 <- GPS TX
#define GPS_TX_PIN     17   // ESP32 TX2 -> GPS RX

#define SIM_RX_PIN     4    // ESP32 RX1 <- SIM800L TX
#define SIM_TX_PIN     2    // ESP32 TX1 -> SIM800L RX

#define DHT_PIN        13

#define DS18B20_PIN    14

#define LED_GREEN      25
#define LED_RED        26

// ---------------- GEOFENCE SETTINGS ----------------
// Simple circular geofence: center point + radius (meters).
// Replace with polygon check later if the dashboard draws a custom shape.
const double FENCE_LAT    = -17.829248;   // example: "TelOne Centre for Learning"
const double FENCE_LON    = 31.022088;
const double FENCE_RADIUS = 200.0;        // meters

// ---------------- GPS SIMULATION FALLBACK ----------------
// TEMPORARY: while debugging the real GPS module's baud/wiring issue,
// this generates a jittered position near a fixed point instead of
// always showing 0,0. Set to false once the real GPS is fixed and
// producing genuine fixes - this is NOT real location data, and
// should be disclosed as such in any demo/report.
const bool SIMULATE_GPS_IF_NO_FIX = true;
const double SIM_LAT_CENTER = -17.8293096;
const double SIM_LON_CENTER = 31.022072;
const double SIM_JITTER_DEG = 0.0003;   // ~30m wobble radius

// ---------------- WIFI ACCESS POINT ----------------
// The collar hosts its own WiFi network. Connect a phone/laptop to it
// and open http://192.168.4.1 to see live readings - useful in the
// field with no cell signal, or for demoing without the pyserial dashboard.
const char* AP_SSID     = "CattleCollar_01";
const char* AP_PASSWORD = "collar1234";   // min 8 chars, change as needed
WebServer webServer(80);

// // ---------------- THRESHOLDS ----------------
// const float BODY_TEMP_HIGH = 39.5;   // C, above = possible fever
// const float BODY_TEMP_LOW  = 37.0;   // C, below = possible hypothermia/illness

// ---------------- PROTOTYPE THRESHOLDS ----------------
const float BODY_TEMP_HIGH = 35.0;   // C, above = possible fever
const float BODY_TEMP_LOW  = 32.0;   // C, below = possible hypothermia/illness

// ---------------- OBJECTS ----------------
HardwareSerial gpsSerial(2);   // UART2 for GPS
HardwareSerial simSerial(1);   // UART1 for SIM800L
TinyGPSPlus gps;

DHTesp dht;   // ambient temp/humidity sensor (decoded as DHT22 - see note above)

OneWire oneWire(DS18B20_PIN);
DallasTemperature ds18b20(&oneWire);

// ---------------- TIMING ----------------
unsigned long lastReadingMs = 0;
const unsigned long READING_INTERVAL_MS = 5000;   // sensor read + JSON print every 5s

unsigned long lastSmsMs = 0;
const unsigned long SMS_COOLDOWN_MS = 60000;       // don't spam SMS more than once/min

// ---------------- STATE ----------------
bool fenceBreached = false;
bool alertActive = false;

// Latest readings, cached here so the AP web page can display them
// without re-reading the sensors on every HTTP request.
struct LatestData {
  bool gpsFix = false;
  double lat = 0.0;
  double lon = 0.0;
  double fenceDist = 0.0;
  float bodyTemp = 0.0;
  bool bodyTempOk = false;
  float ambientTemp = 0.0;
  float ambientHum = 0.0;
  bool ambientOk = false;
  bool healthAlert = false;
} latest;

// =====================================================
void setup() {
  Serial.begin(115200);
  delay(500);
  randomSeed(analogRead(34));  // unconnected ADC pin for entropy, seeds GPS jitter

  pinMode(LED_GREEN, OUTPUT);
  pinMode(LED_RED, OUTPUT);
  digitalWrite(LED_GREEN, LOW);
  digitalWrite(LED_RED, LOW);

  // GPS on UART2
  gpsSerial.begin(9600, SERIAL_8N1, GPS_RX_PIN, GPS_TX_PIN);

  // SIM800L on UART1
  simSerial.begin(9600, SERIAL_8N1, SIM_RX_PIN, SIM_TX_PIN);

  // DHT: decode as DHT22 - confirmed via raw byte dump that this unit
  // sends 16-bit humidity/temp values, not DHT11's 8-bit format.
  // If you swap in a genuine DHT11 later, change this back to DHTesp::DHT11.
  dht.setup(DHT_PIN, DHTesp::DHT22);

  ds18b20.begin();

  Serial.println("{\"status\":\"booting\"}");
  initSIM800L();

  // ---- Start WiFi Access Point ----
  WiFi.softAP(AP_SSID, AP_PASSWORD);
  IPAddress apIP = WiFi.softAPIP();
  Serial.print("{\"status\":\"ap_started\",\"ssid\":\"");
  Serial.print(AP_SSID);
  Serial.print("\",\"ip\":\"");
  Serial.print(apIP);
  Serial.println("\"}");

  webServer.on("/", handleRoot);
  webServer.on("/data", handleData);   // JSON endpoint, same shape as serial output
  webServer.begin();

  digitalWrite(LED_GREEN, HIGH);   // boot complete, system OK
  Serial.println("{\"status\":\"ready\"}");
}

// =====================================================
void loop() {
  // Feed GPS parser continuously
  while (gpsSerial.available() > 0) {
    gps.encode(gpsSerial.read());
  }

  webServer.handleClient();

  if (millis() - lastReadingMs >= READING_INTERVAL_MS) {
    lastReadingMs = millis();
    takeReadingAndReport();
  }
}

// =====================================================
void takeReadingAndReport() {
  // ---- Ambient temp/humidity ----
  TempAndHumidity dhtData = dht.getTempAndHumidity();
  bool dhtOk = (dht.getStatus() == DHTesp::ERROR_NONE);
  float ambientTemp = dhtData.temperature;
  float ambientHum   = dhtData.humidity;

  // ---- DS18B20 (body temp) ----
  ds18b20.requestTemperatures();
  float bodyTemp = ds18b20.getTempCByIndex(0);
  bool dsOk = (bodyTemp != DEVICE_DISCONNECTED_C);

  // ---- GPS ----
  bool gpsFix = gps.location.isValid() && gps.location.isUpdated();
  double lat, lon;
  bool usingSimulatedGps = false;

  if (gpsFix) {
    lat = gps.location.lat();
    lon = gps.location.lng();
  } else if (SIMULATE_GPS_IF_NO_FIX) {
    // No real fix yet - generate a jittered point near the fixed center
    // so downstream dashboard/map logic has something to plot.
    // THIS IS NOT REAL GPS DATA.
    double jitterLat = ((random(0, 2000) / 1000.0) - 1.0) * SIM_JITTER_DEG;
    double jitterLon = ((random(0, 2000) / 1000.0) - 1.0) * SIM_JITTER_DEG;
    lat = SIM_LAT_CENTER + jitterLat;
    lon = SIM_LON_CENTER + jitterLon;
    usingSimulatedGps = true;
  } else {
    lat = 0.0;
    lon = 0.0;
  }

  double distanceFromCenter = 0.0;

  if (gpsFix || usingSimulatedGps) {
    distanceFromCenter = TinyGPSPlus::distanceBetween(
      lat, lon, FENCE_LAT, FENCE_LON
    );
    fenceBreached = distanceFromCenter > FENCE_RADIUS;
  }

  // ---- Health flag ----
  bool healthAlert = dsOk && (bodyTemp > BODY_TEMP_HIGH || bodyTemp < BODY_TEMP_LOW);

  // ---- Combine into overall alert ----
  alertActive = fenceBreached || healthAlert;
  digitalWrite(LED_RED, alertActive ? HIGH : LOW);
  digitalWrite(LED_GREEN, alertActive ? LOW : HIGH);

  // ---- Build JSON for pyserial/Flask ----
  StaticJsonDocument<384> doc;
  doc["ts"]           = millis();
  doc["gps_fix"]       = gpsFix;
  doc["gps_simulated"] = usingSimulatedGps;
  doc["lat"]           = lat;
  doc["lon"]           = lon;
  doc["fence_dist_m"]  = distanceFromCenter;
  doc["fence_breach"]  = fenceBreached;
  doc["body_temp_c"]   = dsOk ? bodyTemp : nan("");
  doc["ambient_temp_c"] = dhtOk ? ambientTemp : nan("");
  doc["ambient_hum"]   = dhtOk ? ambientHum : nan("");
  doc["health_alert"]  = healthAlert;
  doc["alert"]         = alertActive;

  serializeJson(doc, Serial);
  Serial.println();   // newline so pyserial can read line-by-line

  // ---- Cache for the AP web page ----
  latest.gpsFix       = gpsFix;
  latest.lat          = lat;
  latest.lon          = lon;
  latest.fenceDist    = distanceFromCenter;
  latest.bodyTemp     = bodyTemp;
  latest.bodyTempOk   = dsOk;
  latest.ambientTemp  = ambientTemp;
  latest.ambientHum   = ambientHum;
  latest.ambientOk    = dhtOk;
  latest.healthAlert  = healthAlert;

  // ---- Send SMS on breach, rate-limited ----
  if (alertActive && (millis() - lastSmsMs > SMS_COOLDOWN_MS)) {
    String msg = "ALERT Cow01 ";
    if (fenceBreached) msg += "FENCE BREACH dist=" + String(distanceFromCenter, 0) + "m ";
    if (healthAlert)   msg += "TEMP ABNORMAL " + String(bodyTemp, 1) + "C ";
    sendSMS(msg);
    lastSmsMs = millis();
  }
}

// =====================================================
// ---------------- WIFI AP WEB HANDLERS ----------------

void handleRoot() {
  String html = "<!DOCTYPE html><html><head><title>Cattle Collar</title>";
  html += "<meta http-equiv='refresh' content='5'>";
  html += "<style>body{font-family:Arial;background:#0b1220;color:#e6edf3;padding:24px;}";
  html += ".card{background:#111a2e;border-radius:10px;padding:18px;max-width:420px;margin-bottom:14px;}";
  html += ".label{color:#94a3b8;font-size:0.85em;}.value{font-size:1.3em;font-weight:bold;}";
  html += ".ok{color:#4ade80;}.bad{color:#f87171;}</style></head><body>";
  html += "<h2>Cow #01 - Collar (Local AP)</h2>";

  html += "<div class='card'><div class='label'>GPS Fix</div><div class='value ";
  html += latest.gpsFix ? "ok'>YES" : "bad'>NO";
  html += "</div></div>";

  html += "<div class='card'><div class='label'>Position</div><div class='value'>";
  html += String(latest.lat, 6) + ", " + String(latest.lon, 6);
  html += "</div></div>";

  html += "<div class='card'><div class='label'>Fence distance</div><div class='value'>";
  html += String(latest.fenceDist, 0) + " m</div></div>";

  html += "<div class='card'><div class='label'>Body Temp</div><div class='value'>";
  html += latest.bodyTempOk ? String(latest.bodyTemp, 1) + " &deg;C" : "sensor error";
  html += "</div></div>";

  html += "<div class='card'><div class='label'>Ambient Temp / Humidity</div><div class='value'>";
  html += latest.ambientOk ? String(latest.ambientTemp, 1) + " &deg;C / " + String(latest.ambientHum, 1) + " %" : "sensor error";
  html += "</div></div>";

  html += "<div class='card'><div class='label'>Status</div><div class='value ";
  html += alertActive ? "bad'>ALERT" : "ok'>NORMAL";
  html += "</div></div>";

  html += "</body></html>";
  webServer.send(200, "text/html", html);
}

void handleData() {
  StaticJsonDocument<384> doc;
  doc["gps_fix"]        = latest.gpsFix;
  doc["lat"]             = latest.lat;
  doc["lon"]             = latest.lon;
  doc["fence_dist_m"]    = latest.fenceDist;
  doc["fence_breach"]    = fenceBreached;
  doc["body_temp_c"]     = latest.bodyTempOk ? latest.bodyTemp : nan("");
  doc["ambient_temp_c"]  = latest.ambientOk ? latest.ambientTemp : nan("");
  doc["ambient_hum"]     = latest.ambientOk ? latest.ambientHum : nan("");
  doc["health_alert"]    = latest.healthAlert;
  doc["alert"]           = alertActive;

  String out;
  serializeJson(doc, out);
  webServer.send(200, "application/json", out);
}

// =====================================================
// ---------------- SIM800L HELPERS ----------------

void initSIM800L() {
  sendATCommand("AT", 1000);
  sendATCommand("AT+CMGF=1", 1000);       // SMS text mode
  sendATCommand("AT+CNMI=1,2,0,0,0", 1000); // forward incoming SMS to serial (optional)
}

String sendATCommand(const String &cmd, unsigned long timeoutMs) {
  simSerial.println(cmd);
  unsigned long start = millis();
  String response = "";
  while (millis() - start < timeoutMs) {
    while (simSerial.available()) {
      response += (char)simSerial.read();
    }
  }
  return response;
}

void sendSMS(const String &message) {
  const char* farmerNumber = "+263784557931";  // <-- replace with real number

  simSerial.print("AT+CMGS=\"");
  simSerial.print(farmerNumber);
  simSerial.println("\"");
  delay(500);
  simSerial.print(message);
  delay(200);
  simSerial.write(26);   // Ctrl+Z to send
  delay(500);

  Serial.print("{\"sms_sent\":true,\"msg\":\"");
  Serial.print(message);
  Serial.println("\"}");
}
