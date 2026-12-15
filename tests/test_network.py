"""WLAN-Ausfall: Die Box wartet, verbindet selbst neu und bleibt dabei still.

    python3 tests/test_network.py
"""
import asyncio
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from klangkiste import network  # noqa: E402
from klangkiste.network import HOTSPOT, Network  # noqa: E402


class Store:
    config = {"wifi": {"hotspot": True, "hotspot_ssid": "Klangkiste", "hotspot_password": "klangkiste"}}


class Fake(Network):
    """nmcli-Ersatz: router = Heimnetz erreichbar?"""
    BOOT_GRACE, LOST_GRACE, RECONNECT, CHECK, RETRY_IDLE = 0.6, 1.5, 0.2, 0.05, 0.8

    def __init__(self, events, idle=True):
        super().__init__(Store(), lambda k, i: events.append((k, self.silent)), lambda: 0 if idle else time.monotonic())
        self.available, self.router, self.state, self.calls = True, False, "", []

    async def _nm(self, *a, timeout=20, check=True):
        self.calls.append(a)
        if a[:2] == ("device", "connect") or a[-2:] == ("connect", "wlan0"):
            if self.router and self.state != "ap":
                self.state = "wifi"
        elif a[:2] == ("connection", "up"):
            self.state = "ap"
        elif a[:2] == ("connection", "down"):
            self.state = ""
        if "DEVICE,TYPE,STATE,CONNECTION" in a:
            if self.state == "wifi" and not self.router:
                self.state = ""
            return {"wifi": "wlan0:wifi:connected:Heim\n", "ap": f"wlan0:wifi:connected:{HOTSPOT}\n"}.get(self.state, "")
        return ""


REAL_SLEEP = asyncio.sleep


async def run(net, seconds):
    net._task = asyncio.create_task(net._loop())
    await REAL_SLEEP(seconds)


async def main():
    real = REAL_SLEEP
    network.asyncio.sleep = lambda s: real(min(s, 0.02))     # Wartezeiten im Ablauf abkürzen
    # 1) Router startet nachts neu: kurz weg, dann wieder da → kein Not-WLAN, keine Ansage
    ev = []; n = Fake(ev); n.router, n.state = True, "wifi"
    await run(n, 0.3); n.router = False; await real(0.6); n.router = True; await real(0.6)
    assert n.connected and not n.hotspot and [k for k, _ in ev] == ["connected", "connected"], ev
    n.stop()
    # 2) Router bleibt lange weg: Not-WLAN geht auf, aber still – und die Box kehrt von selbst zurück
    ev = []; n = Fake(ev); n.router, n.state = True, "wifi"
    await run(n, 0.3); n.router = False; await real(2.5)
    assert n.hotspot and ("hotspot", True) in ev and ("hotspot", False) not in ev, ev
    n.router = True; await real(2.0)
    assert n.connected and not n.hotspot, (n.state, ev)
    n.stop()
    # 3) Start ohne bekanntes Netz: Not-WLAN mit Ansage; wird es benutzt, bleibt es offen
    ev = []; n = Fake(ev, idle=False)
    await run(n, 1.5)
    assert n.hotspot and ev == [("hotspot", False)], ev
    n.router = True; await real(1.5)
    assert n.hotspot, "Not-WLAN darf während der Einrichtung nicht zugehen"
    n.stop()
    print("OK – alle Fälle bestanden")


asyncio.run(main())
