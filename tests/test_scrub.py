"""Vor/Zurück halten = spulen. Braucht gpiozero, python-mpd2 und ein installiertes mpd (+ ffmpeg für Testtöne).

    python3 tests/test_scrub.py
"""
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ["GPIOZERO_PIN_FACTORY"] = "mock"

from gpiozero import Device  # noqa: E402

from klangkiste.buttons import Buttons  # noqa: E402
from klangkiste.player import Player  # noqa: E402

PORT = 6655


class Store:
    config = {"buttons": [{"pin": 27, "action": "prev"}, {"pin": 5, "action": "next"}, {"pin": 12, "action": "play_pause"}],
              "encoder": {"enabled": False}, "audio": {"resume": False, "volume_max": 80, "volume_step": 5}}
    resume = {}

    def save_resume(self):
        pass


def test_buttons():
    got = []
    b = Buttons(Store(), lambda a, v=None: got.append((a, v)))
    b.apply()
    assert not b.errors, b.errors
    nxt, prv = Device.pin_factory.pin(5), Device.pin_factory.pin(27)
    nxt.drive_low(); time.sleep(0.2); assert got == []            # erst beim Loslassen
    nxt.drive_high(); time.sleep(0.1); assert got == [("next", None)], got
    got.clear()
    prv.drive_low(); time.sleep(1.6); prv.drive_high(); time.sleep(0.3)
    assert got[0] == ("scrub", -4) and got[-1] == ("scrub_end", None) and ("prev", None) not in got, got
    n = len(got); time.sleep(0.6); assert len(got) == n           # nach dem Loslassen ist Ruhe
    assert 3 <= n <= 5, got
    got.clear()
    nxt.drive_low(); time.sleep(3.2); nxt.drive_high(); time.sleep(0.1)
    assert ("scrub", 4) in got and ("scrub", 8) in got, got       # wird schneller
    got.clear()
    nxt.drive_low(); time.sleep(0.8); b.apply(); time.sleep(0.5)  # Einstellungen gespeichert, während gehalten
    n = len(got); time.sleep(0.6); assert len(got) == n, got
    nxt.drive_high(); time.sleep(0.1); assert ("next", None) not in got, got
    b.close()


def test_player(tmp):
    music = Path(tmp) / "music"
    files = [f"H/S/F{f}/{t}.mp3" for f in (1, 2) for t in (1, 2)]
    for f in files:
        (music / f).parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=d=60", "-b:a", "64k", str(music / f)], check=True)
    conf = Path(tmp) / "mpd.conf"
    conf.write_text(f'music_directory "{music}"\ndb_file "{tmp}/db"\nstate_file "{tmp}/st"\nlog_file "{tmp}/log"\n'
                    f'bind_to_address "127.0.0.1"\nport "{PORT}"\naudio_output {{\ntype "null"\nname "Lautsprecher"\nmixer_type "null"\n}}\n')
    mpd = subprocess.Popen(["mpd", "--no-daemon", str(conf)], stderr=subprocess.DEVNULL)
    try:
        time.sleep(1.5)
        p = Player(Store(), port=PORT, files_for=lambda f: files)
        p.update_db()
        p.play_folder("H/S")

        def at(track, sec, state="play"):
            time.sleep(0.3); s = p.refresh()
            assert s["track"] == track and abs(s["elapsed"] - sec) < 2 and s["state"] == state, (track, sec, s)

        p.scrub(20); at(1, 20)
        p.scrub(-8); at(1, 12)
        p.scrub(-50); at(1, 0)                    # Anfang: bleibt stehen
        p.seek(55); p.scrub(15); at(2, 10)        # über die Titelgrenze
        p.scrub(-15); at(1, 55)                   # und zurück
        p.jump(1); p.seek(55); p.scrub(15); at(2, 57)   # Ende der Folge: nicht in die nächste
        p.jump(2); p.scrub(-15); at(3, 0)         # Anfang der Folge: nicht in die vorige
        p.seek(55); p.pause(); p.scrub(15); at(4, 10, "pause")   # pausiert bleibt pausiert
        p.scrub(8); at(4, 18, "pause")
        p.stop(); p.scrub(15); assert p.refresh()["state"] == "stop"
    finally:
        mpd.terminate(); mpd.wait()


test_buttons()
with tempfile.TemporaryDirectory() as t:
    test_player(t)
print("ok")
