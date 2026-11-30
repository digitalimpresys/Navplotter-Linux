// Giroscopio Esp-Now (repository Esp-Now, cartella giroscopio-bno08x): un ESP32 con un BNO08x trasmette in
// ESP-NOW broadcast, sul canale WiFi 1, frasi NMEA 0183 con checksum separate da \r\n:
//   $HCHDM,231.4,M*hh                       prua magnetica
//   $IIXDR,A,2.3,D,PITCH,A,-12.1,D,ROLL*hh  beccheggio e rollio, gradi
//   $TIROT,35.2,A*hh                        velocità di accostata, gradi/minuto, + = a dritta
//   $PNVIMU,1234,3*hh                       contatore dei pacchetti, taratura 0-3
// Il Raspberry Pi non sente ESP-NOW: il modem le ascolta e le passa tali e quali come righe "IMU <frase>".
// Il modem non usa il WiFi per altro, quindi la radio resta sempre sul canale del giroscopio.
// Se il giroscopio non c'è non succede nulla: nessuna riga IMU.
// Aggancio: il modem accetta un solo giroscopio. Senza un MAC salvato si aggancia al primo trasmettitore che
// manda una frase $PNVIMU valida e ne salva il MAC (memoria NVS, resta dopo lo spegnimento). Da allora gli
// altri trasmettitori ESP-NOW vengono ignorati. "IMU PAIR" dimentica il giroscopio e aspetta il prossimo,
// "IMU MAC aa:bb:cc:dd:ee:ff" lo imposta a mano. Passano solo le frasi HDM, XDR, ROT e PNVIMU.
// Scritto per il core Arduino 2.x (ESP-IDF 4.4), come nav_imu.h del nodo Heltec.
#pragma once
#include <Arduino.h>
#include <WiFi.h>
#include <esp_wifi.h>
#include <esp_now.h>
#include <Preferences.h>

#define IMU_CHANNEL 1
#define IMU_QUEUE 16          // frasi in attesa di andare sulla seriale
#define IMU_LINE 100

static char imuQueue[IMU_QUEUE][IMU_LINE];
static volatile uint8_t imuHead = 0, imuTail = 0;
static volatile uint32_t imuSentences = 0, imuDropped = 0, imuBad = 0;
static portMUX_TYPE imuMux = portMUX_INITIALIZER_UNLOCKED;
static bool imuOk = false;
static uint8_t imuMac[6];             // il giroscopio agganciato
static volatile bool imuPaired = false, imuSaveMac = false;
static volatile uint32_t imuForeign = 0;   // pacchetti di altri trasmettitori, ignorati

// Solo le frasi del giroscopio: HDM, XDR, ROT (qualsiasi talker) e $PNVIMU
static bool imuWanted(const char* s) {
  if(strncmp(s, "$PNVIMU,", 8) == 0) return true;
  if(strlen(s) < 7 || s[6] != ',') return false;
  return strncmp(s + 3, "HDM", 3) == 0 || strncmp(s + 3, "XDR", 3) == 0 || strncmp(s + 3, "ROT", 3) == 0;
}

static void imuFormatMac(const uint8_t* m, char* out) {
  sprintf(out, "%02x:%02x:%02x:%02x:%02x:%02x", m[0], m[1], m[2], m[3], m[4], m[5]);
}

static bool imuParseMac(const String& text, uint8_t* m) {
  unsigned v[6];
  if(sscanf(text.c_str(), "%x:%x:%x:%x:%x:%x", &v[0], &v[1], &v[2], &v[3], &v[4], &v[5]) != 6) return false;
  for(int i = 0; i < 6; i++) { if(v[i] > 255) return false; m[i] = v[i]; }
  return true;
}

// Checksum NMEA: XOR di tutto quello che sta tra '$' e '*'
static bool imuChecksumOk(const char* s) {
  if(*s != '$') return false;
  uint8_t ck = 0;
  const char* p = s + 1;
  while(*p && *p != '*') ck ^= (uint8_t)*p++;
  if(*p != '*' || !isxdigit((unsigned char)p[1]) || !isxdigit((unsigned char)p[2])) return false;
  return (uint8_t)strtoul(p + 1, nullptr, 16) == ck;
}

// Chiamata dal task del WiFi per ogni pacchetto ESP-NOW: le frasi buone vanno in coda
static void imuOnRecv(const uint8_t* mac, const uint8_t* data, int len) {
  if(len <= 0) return;
  if(imuPaired && memcmp(mac, imuMac, 6) != 0) { imuForeign++; return; }
  char buf[251];
  len = min(len, 250);
  memcpy(buf, data, len);
  buf[len] = '\0';
  char* save = nullptr;
  for(char* line = strtok_r(buf, "\r\n", &save); line; line = strtok_r(nullptr, "\r\n", &save)) {
    if(strlen(line) >= IMU_LINE || !imuChecksumOk(line) || !imuWanted(line)) { imuBad++; continue; }
    if(!imuPaired) {
      // Non ancora agganciato: solo un giroscopio manda $PNVIMU, il suo MAC diventa quello buono
      if(strncmp(line, "$PNVIMU,", 8) != 0) continue;
      memcpy(imuMac, mac, 6);
      imuPaired = true;
      imuSaveMac = true;
    }
    portENTER_CRITICAL(&imuMux);
    uint8_t next = (imuHead + 1) % IMU_QUEUE;
    if(next == imuTail) {
      imuDropped++;
    } else {
      strcpy(imuQueue[imuHead], line);
      imuHead = next;
      imuSentences++;
    }
    portEXIT_CRITICAL(&imuMux);
  }
}

// Radio WiFi come stazione sul canale del giroscopio, senza risparmio energetico (perderebbe pacchetti)
static void imuBegin() {
  WiFi.mode(WIFI_STA);
  WiFi.setSleep(false);
  esp_wifi_set_channel(IMU_CHANNEL, WIFI_SECOND_CHAN_NONE);
  if(esp_now_init() != ESP_OK) {
    hostWrite("# imu ESP-NOW could not start\n");
    return;
  }
  Preferences prefs;
  if(prefs.begin("imu", true)) {
    imuPaired = prefs.getBytes("mac", imuMac, 6) == 6;
    prefs.end();
  }
  esp_now_register_recv_cb(imuOnRecv);
  imuOk = true;
  if(imuPaired) {
    char m[18];
    imuFormatMac(imuMac, m);
    hostPrintf("# imu ESP-NOW listening on channel %d, gyro %s\n", IMU_CHANNEL, m);
  } else {
    hostPrintf("# imu ESP-NOW listening on channel %d, waiting for a gyro\n", IMU_CHANNEL);
  }
}

static void imuStore(bool keep) {
  Preferences prefs;
  if(!prefs.begin("imu", false)) return;
  if(keep) prefs.putBytes("mac", imuMac, 6);
  else prefs.remove("mac");
  prefs.end();
}

// Da loop(): una frase per volta, ognuna in una riga intera
static void imuLoop() {
  if(imuSaveMac) {
    imuSaveMac = false;
    imuStore(true);
    char m[18];
    imuFormatMac(imuMac, m);
    hostPrintf("# imu paired with gyro %s\n", m);
  }
  while(imuTail != imuHead) {
    char line[IMU_LINE];
    portENTER_CRITICAL(&imuMux);
    strcpy(line, imuQueue[imuTail]);
    imuTail = (imuTail + 1) % IMU_QUEUE;
    portEXIT_CRITICAL(&imuMux);
    hostPrintf("IMU %s\n", line);
  }
}

// Risposta al comando "IMU?": # imu on|off <mac|none> <frasi> <perse> <scartate> <altri trasmettitori>
static void imuStatus() {
  char m[18] = "none";
  if(imuPaired) imuFormatMac(imuMac, m);
  hostPrintf("# imu %s %s %lu %lu %lu %lu\n", imuOk ? "on" : "off", m, (unsigned long)imuSentences,
             (unsigned long)imuDropped, (unsigned long)imuBad, (unsigned long)imuForeign);
}

// "IMU PAIR": dimentica il giroscopio, il prossimo che trasmette $PNVIMU viene agganciato.
// "IMU MAC aa:bb:cc:dd:ee:ff": aggancia quel giroscopio.
static void imuCommand(const String& arg) {
  if(arg == "PAIR") {
    imuPaired = false;
    imuStore(false);
    hostWrite("# imu waiting for a gyro\n");
  } else if(arg.startsWith("MAC ")) {
    uint8_t m[6];
    if(!imuParseMac(arg.substring(4), m)) { hostWrite("# imu bad MAC\n"); return; }
    imuPaired = false;
    memcpy(imuMac, m, 6);
    imuPaired = true;
    imuSaveMac = true;
  } else {
    hostWrite("# imu commands: IMU? | IMU PAIR | IMU MAC aa:bb:cc:dd:ee:ff\n");
  }
}
