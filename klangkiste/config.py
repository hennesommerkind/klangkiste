"""Einstellungen und Datenablage (JSON-Dateien, atomar geschrieben)."""
import copy
import json
import os
import tempfile
import threading
from pathlib import Path

DEFAULTS = {
    "name": "Klangkiste",
    "audio": {
        "volume_start": 40,
        "volume_max": 80,
        "volume_step": 5,
        "night": False,          # Nachtabsenkung: nachts gilt eine niedrigere Höchstlautstärke (Lautsprecher)
        "night_max": 30,
        "night_from": "22:00",
        "night_to": "07:00",
        "resume": True,          # Hörspiele an der letzten Stelle fortsetzen
        "pause_on_remove": True,   # Kartenmodus: liegen lassen (True) oder antippen (False)
        "stream": False,          # Ton als MP3 im Heimnetz bereitstellen (Haus-Stream)
        "stream_port": 8000,
    },
    "wifi": {
        "hotspot": True,              # eigenes WLAN, wenn kein bekanntes erreichbar ist
        "hotspot_ssid": "Klangkiste",
        "hotspot_password": "klangkiste",
    },
    "system": {
        "leds": True,                 # Lämpchen auf der Platine des Raspberry Pi (rot/grün)
        "quiet_from": "19:00",        # Ruhezeit: keine Ansagen und kein Startton von selbst
        "quiet_to": "07:00",          # (Adresse ansagen per Knopf geht immer)
    },
    "buttons": [
        {"pin": 27, "action": "prev"},
        {"pin": 12, "action": "play_pause"},
        {"pin": 5, "action": "next"},
    ],
    # Drehregler (KY-040/HW-040) für die Lautstärke; „+“ des Reglers an 3,3 V
    "encoder": {"enabled": True, "clk": 23, "dt": 24, "sw": 22, "step": 3, "press": "mute", "reverse": False},
    "rfid": {"enabled": True, "rst_pin": 25, "spi_bus": 0, "spi_device": 0, "spi_speed": 1000000, "gain": 4},
    "bluetooth": {
        "device": "",        # gemerkter Kopfhörer (MAC)
        "name": "",
        "auto_connect": True,
        "volume_max": 60,    # eigene Höchstlautstärke für Kopfhörer
    },
    "mqtt": {
        "enabled": False,
        "host": "",
        "port": 1883,
        "username": "",
        "password": "",
        "base_topic": "klangkiste",
        "discovery": True,
    },
    "musicassistant": {
        "enabled": False,    # Klangkiste als Lautsprecher in Music Assistant
        "host": "",          # nur diese Adresse darf sich verbinden; leer = MQTT-Server
    },
    "backup": {
        "url": "https://webdav.hidrive.ionos.com/",
        "username": "",
        "password": "",
        "remote_path": "Klangkiste",
        "include_music": True,
        "schedule": "off",   # off | daily | weekly
        "hour": 3,
        "weekday": 6,        # 0 = Montag
        "keep": 10,
    },
}

BUTTON_ACTIONS = {
    "play_pause": "Play / Pause",
    "next": "Nächster Titel",
    "prev": "Vorheriger Titel",
    "vol_up": "Lauter",
    "vol_down": "Leiser",
    "stop": "Stopp",
    "mute": "Stumm / Laut",
    "shutdown": "Ausschalten",
    "announce": "Adresse ansagen",
}

# Pins, die frei für Knöpfe sind (BCM). Nicht dabei: SPI (7-11), Leser-Reset,
# I2S der Soundkarte (18-21), I2C (2, 3), UART (14, 15).
BUTTON_PINS = [4, 5, 6, 12, 13, 16, 17, 22, 23, 24, 26, 27]


def _merge(base, over):
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


class Store:
    """Hält Einstellungen, Karten und Fortsetzungs-Positionen."""

    def __init__(self, data_dir):
        self.dir = Path(data_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.music = self.dir / "music"
        self.music.mkdir(exist_ok=True)
        self._lock = threading.RLock()
        self.config = _merge(DEFAULTS, self._read("config.json", {}))
        self.cards = self._read("cards.json", {})
        self.resume = self._read("resume.json", {})

    def _read(self, name, default):
        try:
            return json.loads((self.dir / name).read_text("utf-8"))
        except (OSError, ValueError):
            return default

    def _write(self, name, data):
        with self._lock:
            fd, tmp = tempfile.mkstemp(dir=self.dir, prefix=name + ".")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.dir / name)

    def save_config(self):
        self._write("config.json", self.config)

    def save_cards(self):
        self._write("cards.json", self.cards)

    def save_resume(self):
        self._write("resume.json", self.resume)

    def update_config(self, patch):
        with self._lock:
            self.config = _merge(self.config, patch)
            self.save_config()

    def reload(self):
        with self._lock:
            self.config = _merge(DEFAULTS, self._read("config.json", {}))
            self.cards = self._read("cards.json", {})
            self.resume = self._read("resume.json", {})

    def public_config(self):
        """Einstellungen ohne Passwörter (für die Oberfläche)."""
        c = copy.deepcopy(self.config)
        for sec in ("mqtt", "backup", "wifi"):
            if sec == "wifi":
                c[sec]["password_set"] = bool(c[sec].get("hotspot_password"))
                c[sec]["hotspot_password"] = ""
                continue
            c[sec]["password_set"] = bool(c[sec].get("password"))
            c[sec]["password"] = ""
        return c
