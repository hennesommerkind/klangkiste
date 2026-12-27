"""Zugang für Music Assistant: ein Türsteher vor dem Abspieler (MPD).

MPD lauscht absichtlich nur auf der Box selbst. Music Assistant braucht aber eine
MPD-Verbindung, um die Klangkiste als Lautsprecher zu nutzen. Dieser Dienst nimmt sie auf
einem eigenen Port an und reicht nur weiter, was dafür nötig ist:
- nur von der eingetragenen Adresse (Vorgabe: der MQTT-Server, also Home Assistant)
- nur die Befehle in ALLOWED, abgespielt wird nur von eben dieser Adresse
- die Höchstlautstärke der Box gilt auch hier
"""
import asyncio
import contextlib
import logging
import shlex
import socket
from urllib.parse import urlparse

log = logging.getLogger("musicassistant")
PORT = 6601          # 6600 gehört MPD selbst
MAX_CLIENTS = 6
ALLOWED = {"status", "currentsong", "idle", "noidle", "ping", "close", "clear", "add",
           "play", "pause", "stop", "setvol", "seekcur"}


def quote(arg):
    return '"' + arg.replace("\\", "\\\\").replace('"', '\\"') + '"'


class Gateway:
    def __init__(self, store, mpd_host, mpd_port, vmax, on_command=None, port=PORT):
        self.store = store
        self.mpd = (mpd_host, mpd_port)
        self.vmax = vmax
        self.on_command = on_command or (lambda cmd, args: None)
        self.port = port
        self.error = ""
        self._server = None
        self._allowed = set()
        self._clients = set()
        self._lock = asyncio.Lock()

    def host(self):
        cfg = self.store.config
        return cfg["musicassistant"]["host"] or cfg["mqtt"]["host"]

    def status(self):
        return {"running": bool(self._server), "error": self.error, "port": self.port,
                "host": self.host(), "connected": bool(self._clients)}

    async def apply(self):
        """Nach Start oder geänderten Einstellungen: Zugang öffnen oder schließen."""
        async with self._lock:
            await self._close()
            self.error = ""
            if not self.store.config["musicassistant"]["enabled"]:
                return
            if not self.host():
                self.error = "Adresse von Home Assistant fehlt"
                return
            try:
                self._server = await asyncio.start_server(self._client, "0.0.0.0", self.port, limit=16384)
            except OSError as e:
                self.error = f"Port {self.port} lässt sich nicht öffnen: {e}"
                log.warning(self.error)

    async def stop(self):
        async with self._lock:
            await self._close()

    async def _close(self):
        if self._server:
            self._server.close()
            self._server = None
        tasks = list(self._clients)
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._allowed = set()

    async def _is_allowed(self, ip):
        # Erst beim Verbinden auflösen: Beim Start der Box ist das WLAN oft noch nicht da
        if ip not in self._allowed:
            with contextlib.suppress(OSError):
                infos = await asyncio.get_running_loop().getaddrinfo(self.host(), None, family=socket.AF_INET)
                self._allowed = {i[4][0] for i in infos}
        return ip in self._allowed

    def _filter(self, line, peer):
        """Eine Befehlszeile prüfen. Rückgabe: (Zeile für MPD | None, Fehlertext, Befehl, Argumente)"""
        try:
            parts = shlex.split(line)
        except ValueError:
            return None, "ACK [5@0] {} Unverständlich", "", []
        if not parts:
            return None, "ACK [5@0] {} No command given", "", []
        cmd, args = parts[0], parts[1:]
        if cmd not in ALLOWED:
            return None, f"ACK [4@0] {{{cmd[:30]}}} you don't have permission", cmd, args
        if cmd == "add":
            url = urlparse(args[0]) if args else None
            if not url or url.scheme != "http" or not (url.hostname == peer or url.hostname == self.host()):
                return None, "ACK [4@0] {add} nur Musik von Music Assistant", cmd, args
        if cmd == "setvol":
            try:
                args = [str(max(0, min(self.vmax(), int(args[0]))))]
            except (IndexError, ValueError):
                return None, "ACK [2@0] {setvol} need an integer", cmd, args
        return " ".join([cmd, *map(quote, args)]) + "\n", "", cmd, args

    async def _client(self, reader, writer):
        task = asyncio.current_task()
        peer = writer.get_extra_info("peername")[0]
        up_w = pump = None
        try:
            if len(self._clients) >= MAX_CLIENTS or not await self._is_allowed(peer):
                log.warning("Verbindung von %s abgewiesen", peer)
                return
            self._clients.add(task)
            up_r, up_w = await asyncio.open_connection(*self.mpd)

            async def back():
                while data := await up_r.read(4096):
                    writer.write(data)
                    await writer.drain()
                writer.close()          # MPD weg: Music Assistant verbindet selbst neu

            pump = asyncio.create_task(back())
            while line := await reader.readline():
                out, err, cmd, args = self._filter(line.decode("utf-8", "replace").strip(), peer)
                if out is None:
                    writer.write((err + "\n").encode())
                    await writer.drain()
                    continue
                # Im Thread: der Rückruf kann auf den Abspieler warten
                await asyncio.to_thread(self.on_command, cmd, args)
                up_w.write(out.encode())
                await up_w.drain()
        except (OSError, ValueError) as e:      # ValueError: Zeile zu lang
            log.info("Verbindung zu %s beendet: %s", peer, e)
        finally:
            self._clients.discard(task)
            if pump:
                pump.cancel()
            for w in (up_w, writer):
                if w:
                    w.close()
