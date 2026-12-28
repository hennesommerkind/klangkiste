"""Haus-Stream: der Ton der Box als MP3 für andere Lautsprecher (http://<box>:8000/klangkiste.mp3).

Früher erledigte das der Abspieler (MPD) selbst. Beim Ausschalten ist er dabei einmal
abgestürzt, und die ganze Box war stumm. Deshalb läuft der Stream jetzt daneben: MPD
schreibt seinen Ton ständig in eine FIFO (daran wird nichts mehr geschaltet), hier wird
er mit lame gepackt und verteilt. Geht dabei etwas schief, spielt die Box weiter.

- Gepackt wird nur, solange jemand zuhört.
- Bei Pause fließt Stille, damit die Lautsprecher verbunden bleiben.
- Ein Lautsprecher, der nichts mehr abnimmt (WLAN weg), wird getrennt.
"""
import asyncio
import contextlib
import logging
import os
import socket
import time

log = logging.getLogger("stream")
FIFO = "/var/lib/mpd/hausstream.fifo"
RATE = 44100 * 4             # Bytes je Sekunde: 44,1 kHz, 16 Bit, stereo
BITRATE = 192                # kbit/s
SEC = BITRATE * 125          # Bytes MP3 je Sekunde
# Vorrat beim Verbinden, in Sekunden. Weniger heißt weniger Verzögerung – aber Google-Geräte
# fangen mit zu wenig gar nicht erst an und sammeln dann 20 Sekunden lang.
BURST, BURST_CAST = 1.5, 5
MAX_LAG = SEC * 12       # so viel darf ein Lautsprecher hinterherhängen
MAX_CLIENTS = 8
TICK, GAP = 0.04, 0.25       # Takt; so lange darf Ton fehlen, bevor Stille eingesetzt wird
HEAD = ("HTTP/1.1 {}\r\nContent-Type: {}\r\nConnection: close\r\nPragma: no-cache\r\n"
        "Cache-Control: no-cache, no-store\r\nAccept-Ranges: none\r\nAccess-Control-Allow-Origin: *\r\n\r\n")


class HouseStream:
    def __init__(self, store, on_change=None, fifo=FIFO, encoder=None, playing=None, on_silent=None):
        self.store = store
        self.on_change = on_change or (lambda: None)
        self.playing = playing or (lambda: False)       # läuft gerade etwas?
        self.on_silent = on_silent or (lambda: None)    # es läuft etwas, hier kommt aber nichts an
        self.fifo = fifo
        self.encoder = encoder or ["lame", "--silent", "--flush", "-r", "-s", "44.1", "--bitwidth", "16",
                                   "--signed", "--little-endian", "-m", "j", "-q", "7", "--cbr", "-b", str(BITRATE),
                                   "-", "-"]
        self.error = ""
        self._server = None
        self._clients = {}           # StreamWriter -> Adresse
        self._engine = None
        self._recent = b""
        self._lock = asyncio.Lock()

    @property
    def on(self):
        return bool(self._server)

    @property
    def listeners(self):
        return sorted(set(self._clients.values()))

    async def apply(self):
        """Nach dem Start und beim Umschalten: Stream öffnen oder schließen."""
        async with self._lock:
            audio = self.store.config["audio"]
            if audio["stream"] and not self._server:
                self.error = ""
                try:
                    self._server = await asyncio.start_server(self._client, "0.0.0.0", int(audio["stream_port"]),
                                                              limit=8192)
                except OSError as e:
                    self.error = f"Port {audio['stream_port']} lässt sich nicht öffnen: {e}"
                    log.warning(self.error)
            elif not audio["stream"] and self._server:
                await self._close()
        self.on_change()

    async def stop(self):
        async with self._lock:
            await self._close()

    async def _close(self):
        if self._server:
            self._server.close()
            self._server = None
        for w in list(self._clients):
            self._drop(w)
        if self._engine:
            self._engine.cancel()
            await asyncio.gather(self._engine, return_exceptions=True)

    # ---------- Zuhörer ----------
    def _drop(self, writer):
        if self._clients.pop(writer, None) is not None:
            with contextlib.suppress(Exception):
                writer.transport.abort()
            self.on_change()

    async def _client(self, reader, writer):
        ip = (writer.get_extra_info("peername") or ("?",))[0]
        try:
            raw = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 10)
            req = raw.split(b"\r\n", 1)[0].split()
            method = req[0].upper() if req else b""
            if method not in (b"GET", b"HEAD"):
                writer.write(HEAD.format("405 Method Not Allowed", "text/plain").encode())
                return
            if len(self._clients) >= MAX_CLIENTS:
                writer.write(HEAD.format("503 Service Unavailable", "text/plain").encode())
                return
            writer.write(HEAD.format("200 OK", "audio/mpeg").encode())
            await writer.drain()
            if method == b"HEAD" or not self.on:
                return
            sock = writer.get_extra_info("socket")
            if sock is not None:     # wer verschwindet, ohne sich abzumelden, fällt nach kurzer Zeit auf
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            if not self._engine or self._engine.done():
                self._engine = asyncio.create_task(self._run())
            want = int(SEC * (BURST_CAST if b"CrKey" in raw else BURST))
            for _ in range(60):              # frisch gestartet: der Encoder braucht einen Moment
                if len(self._recent) >= want or self._engine.done():
                    break
                await asyncio.sleep(0.05)
            if not self.on or self._engine.done():
                return
            burst = self._recent[-want:]
            writer.write(burst[max(0, burst.find(b"\xff\xfb")):])     # an einer Rahmengrenze anfangen
            self._clients[writer] = ip
            log.info("%s hört mit", ip)
            self.on_change()
            while await reader.read(1024):      # wartet auf das Auflegen
                pass
        except (OSError, ValueError, asyncio.TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            pass
        finally:
            if writer in self._clients:
                log.info("%s hört nicht mehr mit", ip)
                self._drop(writer)
            else:
                writer.close()

    def _send(self, data):
        self._recent = (self._recent + data)[-int(SEC * BURST_CAST):]
        for w in list(self._clients):
            if w.transport.is_closing():
                self._drop(w)
            elif w.transport.get_write_buffer_size() > MAX_LAG:
                log.info("%s nimmt nichts mehr ab – getrennt", self._clients[w])
                self._drop(w)
            else:
                w.write(data)

    # ---------- Ton holen und packen ----------
    async def _run(self):
        proc = pump = None
        fd = -1
        try:
            proc = await asyncio.create_subprocess_exec(*self.encoder, stdin=asyncio.subprocess.PIPE,
                                                        stdout=asyncio.subprocess.PIPE,
                                                        stderr=asyncio.subprocess.DEVNULL)
            self.error = ""

            async def out():
                while data := await proc.stdout.read(4096):
                    self._send(data)

            pump = asyncio.create_task(out())
            proc.stdin.write(bytes(int(RATE * (BURST_CAST + 0.5))))     # Stille als Vorrat für die ersten Zuhörer
            clock = idle = heard = time.monotonic()
            retry, rest = 0.0, b""
            while not pump.done():
                now = time.monotonic()
                if self._clients:
                    idle = now
                elif now - idle > 5:
                    return
                if fd < 0 and now >= retry:
                    retry = now + 1
                    fd = self._open()
                    self._read(fd)                     # Altes wegwerfen
                data = None
                if fd >= 0:
                    data = self._read(fd)
                    if data == b"":                    # Abspieler weg: neu öffnen, sobald er wieder da ist
                        os.close(fd)
                        fd = -1
                if data:
                    data = rest + data
                    cut = len(data) - len(data) % 4
                    data, rest = data[:cut], data[cut:]
                    clock = heard = now
                elif now - clock > GAP:
                    data, rest = bytes(int((now - clock) * RATE) // 4 * 4), b""
                    clock = now
                if not self.playing():
                    heard = now
                elif now - heard > 3:                  # nur Stille, obwohl etwas läuft
                    heard = now
                    self.error = "Der Abspieler liefert keinen Ton für den Haus-Stream"
                    log.warning(self.error)
                    await asyncio.to_thread(self._wake)
                if data:
                    if proc.stdin.transport.get_write_buffer_size() > RATE * 5:
                        raise OSError("Der Encoder kommt nicht hinterher")
                    proc.stdin.write(data)
                await asyncio.sleep(TICK)
            raise OSError("Der Encoder hat sich beendet")
        except FileNotFoundError:
            self.error = "Der Encoder (lame) ist nicht installiert"
            log.warning(self.error)
        except OSError as e:
            self.error = str(e)
            log.warning("Haus-Stream: %s", e)
        finally:
            self._recent = b""
            if pump:
                pump.cancel()
            if fd >= 0:
                os.close(fd)
            if proc and proc.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()
                await proc.wait()
            for w in list(self._clients):              # die Lautsprecher sollen merken, dass Schluss ist
                self._drop(w)

    def _wake(self):
        try:
            self.on_silent()
        except Exception as e:                         # Abspieler gerade weg: gleich noch einmal
            log.warning("Ausgang einschalten: %s", e)

    def _open(self):
        try:
            return os.open(self.fifo, os.O_RDONLY | os.O_NONBLOCK)
        except OSError as e:
            if not self.error:
                self.error = f"Kein Ton vom Abspieler: {e.strerror}"
                log.warning(self.error)
            return -1

    def _read(self, fd):
        """Alles, was gerade da ist. None = nichts Neues, b"" = niemand schreibt mehr."""
        if fd < 0:
            return None
        out = b""
        while len(out) < RATE:
            try:
                part = os.read(fd, 65536)
            except BlockingIOError:
                return out or None
            if not part:
                return out
            out += part
            self.error = ""
        return out
