# NavPlotter Linux

Nodo NavPlotter fisso per Raspberry Pi (Zero 2 W, Pi 4, Pi 5): stesso protocollo LoRa, mesh, chat, allarmi e
web app dei nodi NavPlotter esistenti, con integrazione Signal K e OpenCPN.

## Cosa serve

- Un Raspberry Pi con Raspberry Pi OS (Bookworm o successivo).
- Un Heltec V2 o V4 con il firmware modem (`firmware/heltec-modem`), collegato via USB. La V4 con il suo modulo
  GPS fa anche da GPS: non serve altro.
- Facoltativo: un GPS USB (per esempio G-Mouse), oppure una posizione fissa, gpsd o Signal K.

## Installazione

Con un comando solo:

```sh
curl -sSL https://raw.githubusercontent.com/digitalimpresys/Navplotter-Linux/main/install.sh | sudo bash
```

Oppure da una copia del repository: `sudo ./install.sh`. Per un altro ramo: `NAVPLOTTER_BRANCH=<ramo>`.

L'installer mette il programma in `/opt/navplotter`, crea l'utente `navplotter`, il link `/dev/navplotter-modem`
per l'Heltec V2 (CP2102, 10c4:ea60) e il servizio `navplotter`. La web app è su `http://<raspberry>/`.

Comandi utili:

```sh
sudo systemctl status navplotter
sudo journalctl -u navplotter -f
sudo systemctl restart navplotter
```

## Impostazioni

Sono in `/var/lib/navplotter/settings.json`. Nome, tipo, allarmi e lingua si cambiano dalla web app; il resto
a mano, poi `sudo systemctl restart navplotter`.

| Chiave | Default | Note |
|---|---|---|
| `modem` | `/dev/navplotter-modem` | porta seriale dell'Heltec; se non c'è, la prima Heltec V2 o V4 collegata |
| `http_port` | `80` | porta della web app |
| `gps.source` | `serial` | `serial` (GPS USB o seriale NMEA, per esempio G-Mouse), `none` (nessuna posizione propria: il nodo riceve, inoltra e mostra gli altri), `fixed`, `gpsd`, `signalk` o `auto` (prima Signal K, poi gpsd) |
| `gps.serial_port` | `auto` | porta del GPS; `auto` prende il primo dispositivo seriale USB che non è il modem, e senza GPS USB il GPS della Heltec V4 (`gps.source` `modem` usa solo quello) |
| `gps.serial_baud` | `9600` | velocità del GPS seriale (molti vecchi GPS usano 4800) |
| `gps.signalk_url` | `http://127.0.0.1:3000` | server Signal K |
| `gps.signalk_token` | vuoto | token se Signal K richiede l'accesso |
| `gps.lat`, `gps.lon` | `0` | posizione per `fixed` |
| `ais.enabled` | `false` | invia le barche NavPlotter come bersagli AIS |
| `ais.destinations` | `["127.0.0.1:10110"]` | indirizzi UDP che ricevono le frasi NMEA |
| `ais.mmsi` | `{}` | MMSI veri per id: `{"A7C94F1B": 247123456}` |
| `id` | vuoto | id del nodo in esadecimale; vuoto prende quello del modem |
| `stima.enabled` | `true` | stima della posizione quando il GPS si perde |
| `stima.max_min` | `30` | minuti senza GPS dopo i quali la stima viene dichiarata non affidabile |
| `log.enabled` | `true` | scatola nera: registra i dati grezzi in `/var/lib/navplotter/log` |
| `log.keep_days` | `30` | giorni di registrazioni da tenere |
| `imu.source` | `auto` | bussola BNO08x sul bus I2C: `auto` (usata se c'è), `bno08x` o `none` |
| `imu.bus`, `imu.address` | `1`, `auto` | bus I2C e indirizzo (`auto` prova `0x4A` e `0x4B`) |
| `imu.offset` | `0` | gradi da sommare alla prora, se la scheda non ha la freccia X verso prua |

## Signal K e OpenCPN (facoltativo)

Spento di default: per usarlo mettere `"ais": {"enabled": true}` e una fonte di posizione.

Il nodo invia frasi `!AIVDM` (tipo 18 per la posizione, tipo 24 per nome e tipo) via UDP alla porta 10110.

- **Signal K:** Server → Data Connections → Add: tipo *NMEA 0183*, sorgente *UDP*, porta *10110*.
  Le barche NavPlotter compaiono come navi AIS.
- **OpenCPN:** Opzioni → Connessioni → Aggiungi: *Rete*, protocollo *UDP*, indirizzo `0.0.0.0`, porta *10110*.
  Se OpenCPN gira su un altro computer, aggiungere il suo indirizzo in `ais.destinations`.
- **NMEA 2000:** tramite Signal K con il plugin `signalk-to-nmea2000` (da verificare a bordo).

Senza MMSI configurato, ogni barca riceve un MMSI finto `999xxxxxx` ricavato dall'id: non è un MMSI reale e va
usato solo a bordo.

## Meteo e pianificazione

Come nell'app Android, la web app ha vento, corrente e temporali sopra la carta (pulsante ≋) e, nella voce
**Navigazione**, la scheda **Pianifica**: orari, vento, corrente e onda per ogni tratta di una rotta, a motore o a
vela con la polare della barca. A vela i bordi vengono dalle isocrone, la strada più veloce con vento e corrente
previsti (sulla carta si vede un'isocrona per ogni ora), oppure dalle regole semplici sulle lay-line. Le isocrone
non conoscono la terra: la rotta va tracciata con i waypoint al largo di coste e isole. Le previsioni sono di Open-Meteo: le scarica il Raspberry (`/meteo`) quando ha
internet, altrimenti il browser se ce l'ha lui, e restano nel browser per l'uso senza rete. Il modulo è
`web/navplotter-meteo.js`, lo stesso file dell'app (`www/navplotter-meteo.js` in app-NavPlotter).

## Spostare un waypoint e correggere una rotta

Sulla carta, un tocco lungo su un waypoint lo prende: segue il dito e resta dove lo lasci. Nella sua scheda c'è
**Annulla spostamento**. Un tocco lungo sul mare continua ad aggiungere un waypoint nuovo.

Un tocco lungo su un tratto di rotta mette lì un waypoint nuovo, dentro la rotta tra i due estremi del tratto, già
preso col dito: si trascina subito per girare attorno a una secca, un capo o un'isola. Nella sua scheda c'è
**Annulla inserimento**. Vale per le rotte che si vedono sulla carta: quella seguita, quella aperta in
**Rotte > Modifica** (tratteggiata) e quella della pianificazione mostrata sulla carta.

## Uomo in mare (MOB)

Su tutte le pagine della web app c'è un pulsante rosso **MOB**, sopra a tutto il resto. Un tocco mette un waypoint
nella posizione della barca (se il GPS ha appena perso il fix, l'ultima posizione dei due minuti prima), con il
simbolo di un salvagente e il tempo passato da quando è stato premuto; il waypoint diventa la destinazione e la rotta
seguita si ferma. Parte un allarme (due toni ripetuti ogni pochi secondi) su ogni schermo che mostra la web app, e
continua finché il waypoint MOB non viene eliminato nella pagina **Waypoint**.

Il pulsante si sposta come i waypoint: tocco lungo, trascinarlo e lasciarlo dove non dà fastidio. La posizione resta
in quel browser. Un tocco lungo lasciato senza trascinare conta come MOB.

Il modulo è `web/navplotter-mob.js`, lo stesso file dell'app (`www/navplotter-mob.js` in app-NavPlotter).

## Stima senza GPS e scatola nera

**Stima (tappa 1, con il solo GPS).** Finché il GPS ha il fix, un filtro di Kalman lo segue in ombra: sulla carta
non cambia nulla. Se il fix manca da 5 secondi, la barca viene disegnata nella posizione stimata, in ambra, con la
scritta STIMA, dentro l'ellisse che la contiene 95 volte su 100, e un avviso in alto dice da quanto manca il GPS.

- Con il solo GPS la stima prosegue sull'ultima rotta e velocità: **vale solo se nel frattempo non sono cambiate**,
  e di una virata fatta senza GPS non sa nulla. Con la bussola (sotto) segue le virate; la velocità resta l'ultima
  nota finché non ci sarà il log (tappa 2).
- L'ellisse cresce in fretta: circa 115 m dopo 2 minuti, 440 m dopo 5, 1,2 km dopo 10. Oltre due miglia (dopo una
  ventina di minuti), o dopo `stima.max_min` minuti, la stima viene dichiarata non affidabile.
- Se il GPS salta di colpo lontano dalla rotta seguita (più di 50 m e fuori da ogni attesa), compare l'avviso
  "GPS: salto" e la stima non lo segue; se il salto dura 20 secondi, la stima riparte dal GPS.
- La posizione stimata **non sostituisce mai quella del nodo**: non viene trasmessa alle altre barche, non va in
  AIS e non entra nel tracciato. Senza GPS le altre barche smettono di ricevere la nostra posizione, come prima.
- In **Setup** una scheda dice cosa sta facendo la stima (scarto dal GPS, incertezza).

I numeri del filtro (`navplotter/stima.py`) sono un primo tentativo prudente, da tarare sulle uscite vere.

**Bussola (BNO08x: BNO080, BNO085, BNO086).** Una schedina con accelerometro, giroscopio e magnetometro, che fa da
sola la fusione e dà prora magnetica, sbandamento e beccheggio. Il nodo la legge sul bus I2C senza librerie in più.

- Collegamento, sul connettore a 40 pin: **3V3** al pin 1, **GND** al pin 6, **SDA** al pin 3, **SCL** al pin 5.
  Cavo corto (qualche decimetro).
- Il bus I2C va acceso a 400 kHz (a 100 kHz questo chip e il Raspberry non si capiscono): lo fa l'installazione con
  `NAVPLOTTER_IMU=1` davanti al comando (`... | sudo NAVPLOTTER_IMU=1 bash`), poi serve un riavvio.
- Montaggio: scheda in piano, chip in alto, freccia X verso prua, **lontano da ferro, altoparlanti e cavi con
  corrente**. Qualche grado di errore non conta: la stima usa solo le *variazioni* della prora, quindi
  declinazione, montaggio storto, deviazione e scarroccio non vanno impostati.
- Taratura: il chip si tara da solo in continuo. In **Setup**, nella scheda Stima, si leggono prora, sbandamento e
  taratura da 0 a 3: dopo qualche giro lento della barca deve arrivare a 2 o 3.
- Prova appena collegata, a nodo fermo (`sudo systemctl stop navplotter`): `sudo python3 tools/imu_test.py` mostra
  la prora una volta al secondo. Girando la scheda in senso orario deve crescere; con la freccia X a nord deve
  segnare circa 0 (se segna circa 90, 180 o 270, mettere la differenza in `imu.offset`).
- Cosa cambia nella stima: senza GPS, ogni secondo la velocità stimata viene ruotata di quanto è ruotata la prora.
  Sull'avviso della carta compare "Segue le virate con la bussola", e l'ellisse è più stretta (circa 280 m dopo
  5 minuti invece di 440). Se la bussola tace per più di 3 secondi la stima torna a quella con il solo GPS.
- La pagina **Bussola** della web app resta quella di prima, con la rotta del GPS.

Il lettore (`navplotter/imu.py`) è stato scritto sul protocollo del chip e provato con un chip simulato: **non è
ancora stato provato su una scheda vera**.

**Scatola nera.** Il nodo registra i dati grezzi così come arrivano in `/var/lib/navplotter/log`, un file al giorno
(`2026-11-11.jsonl`, una riga JSON per dato): la posizione GPS una volta al secondo a barca in movimento (una al
minuto da ferma), la bussola allo stesso modo e la stima ogni 10 secondi. I giorni chiusi vengono compressi, e dopo `log.keep_days` giorni
cancellati; con il solo GPS sono circa 11 MB ogni 24 ore di navigazione, prima della compressione. Sono già previste le
righe per log, profondità, vento e pilota, per quando arriveranno gli strumenti. Le registrazioni si
scaricano da **Setup > Scarica le registrazioni** (`/api/log.zip`).

Per provare la stima a casa su un'uscita vera:

```sh
python3 tools/stima_replay.py 2026-11-11.jsonl.gz --every 600 --outage 300
```

Ogni 10 minuti toglie il GPS per 5 e confronta, minuto per minuto, la posizione stimata con quella vera: dice di
quanto ha sbagliato e se la posizione vera era dentro l'ellisse. Se la registrazione ha la bussola la usa; con
`--no-compass` la lascia fuori, per vedere quanto aiuta.

Il modulo della carta è `web/navplotter-stima.js`: con un nodo che non manda il blocco `dr` non fa nulla.

## Telecamera e riconoscimento oggetti (facoltativo)

Con una telecamera USB, la web app ha una voce **Telecamera** con il video dal vivo, una vista notturna (più
luminosa e con più contrasto) e, con l'AI HAT Hailo, i riquadri degli oggetti riconosciuti: barche e persone in
rosso, gli altri oggetti in giallo.

- Il servizio `navplotter-camera` viene installato da solo se c'è una telecamera USB o un Hailo; altrimenti
  `NAVPLOTTER_CAMERA=1` prima del comando di installazione.
- Per il riconoscimento serve il software Hailo di Raspberry Pi OS: `sudo apt install hailo-all`. Il modello è
  scelto da solo tra quelli in `/usr/share/hailo-models` (per l'AI HAT da 26 TOPS `yolov8s_h8.hef`).
- Log: `journalctl -u navplotter-camera -f`.
- **Registra** salva un fotogramma al secondo, da scaricare come zip: serve per addestrare un modello proprio.
  Un modello proprio (`.hef` più `.json` con le classi) va in `/var/lib/navplotter/models` e ha la precedenza su
  quelli di sistema. Come addestrarlo: [training/README.md](training/README.md).

### Telecamera di rete (Tapo C510W e simili)

Al posto della USB si può usare una telecamera WiFi sulla stessa rete del Raspberry, che dà il video in RTSP e si
muove con ONVIF (le Tapo C200, C500, C510W...).

1. Nell'app Tapo: telecamera > Impostazioni > Impostazioni avanzate > **Account telecamera**: crea utente e password.
   La modalità privacy deve essere spenta.
2. Nella pagina **Telecamera** della web app: **Sorgente video** > Telecamera di rete, l'indirizzo IP, l'account e
   la qualità (stream1 alta, stream2 più leggera), poi **Salva**.

Se la telecamera si muove, sul video compaiono quattro frecce: tienine premuta una per girarla. Le impostazioni
restano in `/var/lib/navplotter/camera.json`, leggibile solo dal servizio. Conviene dare alla telecamera un
indirizzo fisso nel router.

Il riconoscimento usa modelli generici (COCO): aiuta a vedere, ma **non sostituisce la guardia**.

## App Android

L'API JSON è la stessa dei nodi (`/api/state`, `/api/config`, `/api/messages`...) e risponde anche alle richieste
CORS, quindi l'app può collegarsi all'indirizzo del Raspberry.

## Test

```sh
python3 -m unittest discover tests
```
