// Giroscopio Esp-Now (repository Esp-Now, cartella giroscopio-bno08x): un ESP32 con un BNO08x trasmette in
// ESP-NOW broadcast, sul canale WiFi 1, frasi NMEA 0183 con checksum separate da \r\n:
//   $HCHDM,231.4,M*hh                       prua magnetica
//   $IIXDR,A,2.3,D,PITCH,A,-12.1,D,ROLL*hh  beccheggio e rollio, gradi
//   $TIROT,35.2,A*hh                        velocità di accostata, gradi/minuto, + = a dritta
//   $PNVIMU,1234,3*hh                       contatore dei pacchetti, taratura 0-3
// Il Raspberry Pi non sente ESP-NOW: il modem le ascolta e le passa tali e quali come righe "IMU <frase>".
// Il modem non usa il WiFi per altro, quindi la radio resta sempre sul canale del giroscopio.
// Se il giroscopio non c'è non succede nulla: nessuna riga IMU.
// Scritto per il core Arduino 2.x (ESP-IDF 4.4), come nav_imu.h del nodo Heltec.
#pragma once
#include <Arduino.h>
#include <WiFi.h>
#include <esp_wifi.h>
#include <esp_now.h>

#define IMU_CHANNEL 1
#define IMU_QUEUE 16          // frasi in attesa di andare sulla seriale
#define IMU_LINE 100

static char imuQueue[IMU_QUEUE][IMU_LINE];
static volatile uint8_t imuHead = 0, imuTail = 0;
static volatile uint32_t imuSentences = 0, imuDropped = 0, imuBad = 0;
static portMUX_TYPE imuMux = portMUX_INITIALIZER_UNLOCKED;
static bool imuOk = false;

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
  char buf[251];
  len = min(len, 250);
  memcpy(buf, data, len);
  buf[len] = '\0';
  char* save = nullptr;
  for(char* line = strtok_r(buf, "\r\n", &save); line; line = strtok_r(nullptr, "\r\n", &save)) {
    if(strlen(line) >= IMU_LINE || !imuChecksumOk(line)) { imuBad++; continue; }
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
  esp_now_register_recv_cb(imuOnRecv);
  imuOk = true;
  hostPrintf("# imu ESP-NOW listening on channel %d\n", IMU_CHANNEL);
}

// Da loop(): una frase per volta, ognuna in una riga intera
static void imuLoop() {
  while(imuTail != imuHead) {
    char line[IMU_LINE];
    portENTER_CRITICAL(&imuMux);
    strcpy(line, imuQueue[imuTail]);
    imuTail = (imuTail + 1) % IMU_QUEUE;
    portEXIT_CRITICAL(&imuMux);
    hostPrintf("IMU %s\n", line);
  }
}

// Risposta al comando "IMU?"
static void imuStatus() {
  hostPrintf("# imu %s %lu %lu %lu\n", imuOk ? "on" : "off", (unsigned long)imuSentences, (unsigned long)imuDropped,
             (unsigned long)imuBad);
}
