"""Zugang für Music Assistant: nur die erlaubte Adresse, nur nötige Befehle, Höchstlautstärke gilt.

    python3 tests/test_musicassistant.py
"""
import asyncio
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from klangkiste.musicassistant import Gateway  # noqa: E402


class Store:
    def __init__(self, host):
        self.config = {"musicassistant": {"enabled": True, "host": host}, "mqtt": {"host": ""}}


async def main():
    seen = []
    with tempfile.TemporaryDirectory() as tmp:
        proc = await asyncio.create_subprocess_exec(sys.executable, str(ROOT / "tests/fake_mpd.py"), tmp, "16600")
        await asyncio.sleep(0.7)
        try:
            gw = Gateway(Store("127.0.0.1"), "127.0.0.1", 16600, lambda: 71, lambda c, a: seen.append(c), port=16601)
            await gw.apply()
            r, w = await asyncio.open_connection("127.0.0.1", 16601)
            assert (await r.readline()).startswith(b"OK MPD")

            async def cmd(line):
                w.write((line + "\n").encode())
                out = []
                while True:
                    x = (await asyncio.wait_for(r.readline(), 3)).decode().strip()
                    out.append(x)
                    if x == "OK" or x.startswith("ACK"):
                        return out

            assert await cmd('setvol "100"') == ["OK"]
            assert "volume: 71" in await cmd("status")
            assert await cmd("clear") == ["OK"]
            assert (await cmd('add "http://example.com/x.mp3"'))[0].startswith("ACK [4@0]")
            assert (await cmd('add "Hörspiele/x"'))[0].startswith("ACK [4@0]")
            assert (await cmd("update"))[0].startswith("ACK [4@0]")
            assert (await cmd("enableoutput 1"))[0].startswith("ACK [4@0]")
            assert await cmd('add "http://127.0.0.1:8097/s/a%20b.mp3"') == ["OK"]
            assert await cmd('play "0"') == ["OK"]
            assert "state: play" in await cmd("status")
            assert seen[:2] == ["setvol", "status"] and "play" in seen and "update" not in seen
            assert gw.status()["connected"]

            gw.store.config["musicassistant"]["host"] = "192.0.2.1"
            await gw.apply()
            assert await asyncio.wait_for(r.read(), 3) == b""          # alte Verbindung ist zu
            r2, _ = await asyncio.open_connection("127.0.0.1", 16601)
            assert await asyncio.wait_for(r2.read(), 3) == b""         # fremde Adresse abgewiesen
            gw.store.config["musicassistant"]["enabled"] = False
            await gw.apply()
            try:
                await asyncio.open_connection("127.0.0.1", 16601)
                raise AssertionError("Port ist noch offen")
            except ConnectionRefusedError:
                pass
        finally:
            proc.terminate()
            await proc.wait()
    print("ok")


asyncio.run(main())
