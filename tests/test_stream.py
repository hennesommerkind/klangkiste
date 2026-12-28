"""Haus-Stream: verteilt den Ton, füllt Pausen mit Stille, trennt hängende Lautsprecher und übersteht Abstürze.

    python3 tests/test_stream.py        (braucht kein lame: gepackt wird hier mit cat)
"""
import asyncio
import contextlib
import os
import socket
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from klangkiste import stream  # noqa: E402

PORT = 18000


class Store:
    config = {"audio": {"stream": True, "stream_port": PORT}}


async def get(method="GET", agent="x"):
    r, w = await asyncio.open_connection("127.0.0.1", PORT)
    w.write(f"{method} /klangkiste.mp3 HTTP/1.1\r\nUser-Agent: {agent}\r\n\r\n".encode())
    head = await asyncio.wait_for(r.readuntil(b"\r\n\r\n"), 3)
    return head.decode(), r, w


async def until(cond, secs=5):
    for _ in range(int(secs / 0.05)):
        if cond():
            return
        await asyncio.sleep(0.05)
    raise AssertionError("Zeit abgelaufen")


async def main():
    with tempfile.TemporaryDirectory() as tmp:
        play, silent = [False], []
        fifo = os.path.join(tmp, "f")
        os.mkfifo(fifo)
        keep = os.open(fifo, os.O_RDWR | os.O_NONBLOCK)      # der „Abspieler“
        s = stream.HouseStream(Store(), fifo=fifo, encoder=["cat"], playing=lambda: play[0],
                               on_silent=lambda: silent.append(1))
        await s.apply()
        assert s.on and s.listeners == []

        head, r, w = await get("HEAD")
        assert head.startswith("HTTP/1.1 200") and "audio/mpeg" in head and await r.read() == b""
        assert (await get("POST"))[0].startswith("HTTP/1.1 405")
        assert s._engine is None                             # gepackt wird erst für echte Zuhörer

        _, r, w = await get()
        await until(lambda: s.listeners == ["127.0.0.1"])
        n = int(stream.SEC * stream.BURST)
        assert await asyncio.wait_for(r.readexactly(n), 3) == bytes(n)                       # Vorrat an Stille
        _, r2, w2 = await get(agent="Linux CrKey/1.56")                                      # Google: mehr Vorrat
        n = int(stream.SEC * stream.BURST_CAST)
        assert len(await asyncio.wait_for(r2.readexactly(n), 0.5)) == n
        w2.close()
        await until(lambda: len(s._clients) == 1)
        await asyncio.sleep(0.2)
        os.write(keep, b"TON!" * 100)
        got = b""
        while b"TON!" * 100 not in got:
            got += await asyncio.wait_for(r.read(65536), 3)
        n = 0                                                # Pause: Stille fließt etwa in Echtzeit weiter
        end = asyncio.get_running_loop().time() + 2
        while (left := end - asyncio.get_running_loop().time()) > 0:
            try:
                n += len(await asyncio.wait_for(r.read(65536), left))
            except asyncio.TimeoutError:
                break
        assert 1.4 * stream.RATE < n < 2.8 * stream.RATE, n

        assert not silent                                    # Pause ist kein Fehler
        play[0] = True                                       # es läuft etwas, aber es kommt kein Ton
        await asyncio.gather(until(lambda: silent), asyncio.wait_for(r.readexactly(stream.RATE * 3), 6))
        assert "keinen Ton" in s.error
        os.write(keep, b"TON!" * 100)
        await until(lambda: s.error == "")
        play[0] = False

        old, stream.MAX_LAG = stream.MAX_LAG, 200000         # hängender Lautsprecher: fliegt, die anderen bleiben
        hang = socket.socket()
        hang.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 2048)
        hang.connect(("127.0.0.1", PORT))
        hang.sendall(b"GET / HTTP/1.1\r\n\r\n")
        await until(lambda: len(s._clients) == 2)

        async def drain():
            while await r.read(65536):
                pass

        d = asyncio.create_task(drain())
        await until(lambda: len(s._clients) == 1, 60)
        assert not d.done()
        stream.MAX_LAG = old
        hang.close()

        os.close(keep)                                       # Abspieler stürzt ab und kommt wieder
        os.unlink(fifo)
        await asyncio.sleep(1.3)
        assert s.listeners and s.error.startswith("Kein Ton")
        os.mkfifo(fifo)
        keep = os.open(fifo, os.O_RDWR | os.O_NONBLOCK)
        await asyncio.sleep(1.3)
        os.write(keep, b"DA!!" * 50)
        await until(lambda: b"DA!!" * 50 in s._recent)
        assert s.error == ""

        Store.config["audio"]["stream"] = False   # aus: alle getrennt, Port zu
        await s.apply()
        await asyncio.wait_for(asyncio.gather(d, return_exceptions=True), 3)
        assert not s.on and not s.listeners and s._engine.done()
        try:
            await get()
            raise AssertionError("Port ist noch offen")
        except ConnectionRefusedError:
            pass

        Store.config["audio"]["stream"] = True               # Encoder fehlt: Fehlertext statt Absturz
        s.encoder = ["/gibt/es/nicht"]
        await s.apply()
        _, r, w = await get()
        with contextlib.suppress(ConnectionResetError):
            assert await asyncio.wait_for(r.read(), 3) == b""
        await until(lambda: "nicht installiert" in s.error and not s.listeners)
        await s.stop()
        os.close(keep)
    print("ok")


asyncio.run(main())
