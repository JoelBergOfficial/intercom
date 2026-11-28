#!/usr/bin/env python3
"""
intercom.py  -  Intercom host: takes mixes (a channel or stereo pair each) from audio inputs (Dante Virtual Soundcard, an
interface...) and streams them to phones on the same network. Phones open http://<this Mac's IP>:8080/ in a browser, pick a mix and tap Listen - no app.

The Mac app (build_app.sh) shows the control screen in a window. For testing from Terminal:
    .venv/bin/python intercom.py            (control screen opens in your browser)
    .venv/bin/python intercom.py --app      (control screen in its own window, like the built app)

Audio goes out as raw 16-bit PCM (mono or interleaved stereo) in 5 ms blocks, one or more per WebSocket message
(~96 KB/s per phone mono, nothing on a LAN). Skipping a codec keeps latency and the code small.
"""

import base64
import hashlib
import io
import json
import math
import os
import queue
import socket
import struct
import subprocess
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import numpy as np
import sounddevice as sd

WINDOWS = sys.platform == "win32"
APP_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).parent))     # also works inside the packaged app
WEB = APP_DIR / "web"
if os.environ.get("INTERCOM_SETTINGS"):                                  # for testing
    SETTINGS = Path(os.environ["INTERCOM_SETTINGS"])
elif sys.platform == "darwin":
    SETTINGS = Path.home() / "Library" / "Application Support" / "Intercom" / "settings.json"
else:
    SETTINGS = Path(os.environ.get("APPDATA", Path.home())) / "Intercom" / "settings.json"

WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
RATE = 48000
BLOCK = 240            # 5 ms at 48 kHz (smaller = less delay; phones on Wi-Fi ask for a few per message)
CLIENT_QUEUE = 100     # blocks (500 ms) a slow phone may fall behind before its oldest audio is dropped
MAX_PACK = 4           # most blocks a listener may ask to be sent per message
BUFFERS = ("auto", 10, 40, 80, 150, 300)   # how far ahead phones keep audio queued, ms ("auto" adapts per phone)
PORTS = range(8080, 8090)


# ---------------------------------------------------------------- settings

def load_settings():
    try:
        return json.loads(SETTINGS.read_text())
    except (OSError, ValueError):
        return {}


def save_settings(s):
    try:
        SETTINGS.parent.mkdir(parents=True, exist_ok=True)
        SETTINGS.write_text(json.dumps(s, indent=2))
    except OSError:
        pass


# ---------------------------------------------------------------- listeners

class Listener:
    def __init__(self, addr, mix):
        self.addr = addr
        self.mix = mix              # id of the mix this listener hears
        self.name = ""
        self.pack = 1               # blocks per message; phones with a bigger buffer ask for more (fewer Wi-Fi packets)
        self.since = time.time()
        self.q = queue.Queue(maxsize=CLIENT_QUEUE)
        self.alive = True

    def push(self, data):
        try:
            self.q.put_nowait(data)
        except queue.Full:
            # Fell behind (Wi-Fi hiccup): throw away the oldest audio so latency stays bounded instead of growing.
            try:
                self.q.get_nowait()
            except queue.Empty:
                pass
            try:
                self.q.put_nowait(data)
            except queue.Full:
                pass


# ---------------------------------------------------------------- audio engine

def input_devices():
    """{name: (index, channels)} for every audio input.

    Windows lists each device once per audio system (MME, DirectSound, WASAPI, WDM-KS), MME with names cut to 31
    letters. We use WASAPI only: full names, and the lowest delay of the dependable ones."""
    devices = sd.query_devices()
    wanted = None
    if WINDOWS:
        wanted = next((i for i, api in enumerate(sd.query_hostapis()) if "WASAPI" in api["name"]), None)
    out = {}
    for i, d in enumerate(devices):
        if d["max_input_channels"] > 0 and (wanted is None or d["hostapi"] == wanted):
            out.setdefault(d["name"], (i, d["max_input_channels"]))
    return out


def wasapi_settings():
    try:
        return sd.WasapiSettings(auto_convert=True)    # resample if Windows has the device set to 44.1 kHz
    except (TypeError, AttributeError):                # older sounddevice
        return None


def new_id():
    return os.urandom(3).hex()


def clean_mix(m, n):
    """A mix as the control screen sends it -> a tidy dict."""
    return {"id": str(m.get("id") or new_id())[:12],
            "name": (str(m.get("name") or "").strip() or f"Mix {n}")[:30],
            "device": m.get("device") or None,     # device *name* (numbers change when things are plugged in)
            "channel": max(1, int(m.get("channel") or 1)),
            "stereo": bool(m.get("stereo"))}


def last_channel(m):
    return m["channel"] + 1 if m["stereo"] else m["channel"]


class Engine:
    """One input stream per device in use; each mix takes its channel (or pair) from its device's stream."""

    def __init__(self):
        self.lock = threading.Lock()
        self.listeners = set()
        self.mixes = []
        self.streams = {}           # device name -> sd.InputStream
        self.running = False
        self.buffer = "auto"
        self.errors = {}            # mix id -> message
        self.peaks = {}             # mix id -> [L, R] highest level since the control screen last asked
        self.last_audio = {}        # device name -> time of its last callback
        self.opening = False        # macOS holds the first open until someone answers its microphone prompt

    # -- devices
    def devices(self):
        return [{"name": name, "channels": ch} for name, (_, ch) in input_devices().items()]

    def refresh_devices(self):
        """PortAudio only sees devices that existed when it started, so restart it (e.g. after launching DVS)."""
        self.close_streams()
        sd._terminate()
        sd._initialize()
        if self.running:
            self.open_streams()

    # -- mixes
    def mix_for(self, mix_id):
        """The mix a listener asked for, or the first one if that's gone."""
        if any(m["id"] == mix_id for m in self.mixes):
            return mix_id
        return self.mixes[0]["id"] if self.mixes else None

    def set_mixes(self, mixes):
        old = [(m["id"], m["device"], m["channel"], m["stereo"]) for m in self.mixes]
        self.mixes = [clean_mix(m, i + 1) for i, m in enumerate(mixes)]
        new = [(m["id"], m["device"], m["channel"], m["stereo"]) for m in self.mixes]
        if self.running and old != new:
            self.open_streams()
        with self.lock:
            for l in self.listeners:
                l.mix = self.mix_for(l.mix)
        self.broadcast_config()     # names or formats may have changed

    # -- what phones need to know; sent when they connect and whenever it changes
    def public_mixes(self):
        return [{"id": m["id"], "name": m["name"], "channels": 2 if m["stereo"] else 1} for m in self.mixes]

    def config(self, listener):
        mixes = self.public_mixes()
        mine = next((m for m in mixes if m["id"] == listener.mix), None)
        return {"rate": RATE, "block": BLOCK, "buffer": self.buffer, "mixes": mixes,
                "mix": listener.mix, "channels": mine["channels"] if mine else 1}

    def send_config(self, listener):
        listener.push(json.dumps(self.config(listener)))

    def broadcast_config(self):
        with self.lock:
            for l in self.listeners:
                self.send_config(l)

    def set_buffer(self, buffer):
        self.buffer = buffer if buffer in BUFFERS else "auto"
        self.broadcast_config()

    # -- streams
    def start(self):
        self.running = True
        self.open_streams()

    def stop(self):
        self.running = False
        self.close_streams()
        self.errors = {}

    def close_streams(self):
        for s in self.streams.values():
            try:
                s.stop()
                s.close()
            except Exception:
                pass
        self.streams = {}

    def open_streams(self):
        self.opening = True
        try:
            self._open_streams()
        finally:
            self.opening = False

    def _open_streams(self):
        self.close_streams()
        self.errors = {}
        by_device = {}
        for m in self.mixes:
            if not m["device"]:
                self.errors[m["id"]] = "Pick an input."
            else:
                by_device.setdefault(m["device"], []).append(m)
        found = input_devices()
        for device, mixes in by_device.items():
            if device not in found:
                for m in mixes:
                    self.errors[m["id"]] = f"Can't find “{device}”. Is it connected? Try Refresh."
                continue
            index, have = found[device]
            ok = []
            for m in mixes:
                if last_channel(m) > have:
                    self.errors[m["id"]] = f"“{device}” doesn't have a channel {last_channel(m)}."
                else:
                    ok.append(m)
            if not ok:
                continue
            try:
                extra = None
                channels = max(last_channel(m) for m in ok)
                if WINDOWS:
                    # Windows (WASAPI) mixes or resamples if we ask for anything but the device's own format, so open
                    # every channel (the callback picks ours out) and let it convert the rate if the device isn't 48 kHz.
                    channels = have
                    extra = wasapi_settings()
                stream = sd.InputStream(device=index, channels=channels, samplerate=RATE,
                                        blocksize=BLOCK, dtype="float32", callback=self.make_callback(device, ok),
                                        latency=BLOCK / RATE,   # "low" lets macOS hand over 10 ms at a time
                                        extra_settings=extra)
                stream.start()
                self.streams[device] = stream
                self.last_audio[device] = time.time()
            except Exception as e:
                for m in ok:
                    self.errors[m["id"]] = f"Couldn't open “{device}”: {e}"

    def make_callback(self, device, mixes):
        cuts = [(m["id"], m["channel"] - 1, last_channel(m)) for m in mixes]

        def callback(indata, frames, t, status):
            self.last_audio[device] = time.time()
            for mid, a, b in cuts:
                audio = indata[:, a:b]                       # (frames, 1 or 2); tobytes() interleaves L R L R
                peaks = self.peaks.setdefault(mid, [0.0, 0.0])
                if frames:
                    for i, p in enumerate(np.max(np.abs(audio), axis=0)):
                        if p > peaks[i]:
                            peaks[i] = float(p)
                with self.lock:
                    targets = [l for l in self.listeners if l.mix == mid]
                if targets:
                    pcm = (np.clip(audio, -1.0, 1.0) * 32767).astype("<i2").tobytes()
                    for l in targets:
                        l.push(pcm)
        return callback

    # -- control screen
    def state(self):
        now = time.time()
        with self.lock:
            ls = sorted(self.listeners, key=lambda l: l.since)
        names = {m["id"]: m["name"] for m in self.mixes}
        mixes = []
        for m in self.mixes:
            peaks = self.peaks.pop(m["id"], [0.0, 0.0])[:2 if m["stereo"] else 1]
            error = self.errors.get(m["id"], "")
            if self.opening:
                error = "Opening the input…" if WINDOWS else \
                    "Opening the input… If macOS is asking for microphone access, click Allow."
            elif WINDOWS and error.startswith("Couldn't open"):
                error += (" Check Settings → Privacy & security → Microphone → “Let desktop apps access your"
                          " microphone” is on, and the device is set to 48000 Hz in Sound settings.")
            elif self.running and not error and m["device"] in self.streams \
                    and now - self.last_audio.get(m["device"], now) > 1.0:
                error = "No audio is coming from this input. Is it still connected?"
            mixes.append({**m, "error": error, "listeners": sum(1 for l in ls if l.mix == m["id"]),
                          "levels": [20 * math.log10(p) if p > 1e-6 else -120.0 for p in peaks]})
        people = [{"name": l.name, "addr": l.addr, "since": l.since, "mix": names.get(l.mix, ""),
                   "kind": getattr(l, "kind", "web")} for l in ls]
        return {"running": self.running, "buffer": self.buffer, "buffers": list(BUFFERS),
                "mixes": mixes, "listeners": people}

    def save(self):
        save_settings({"mixes": self.mixes, "buffer": self.buffer, "on": self.running})

    def load(self, s):
        self.buffer = s.get("buffer") if s.get("buffer") in BUFFERS else "auto"
        mixes = s.get("mixes")
        if mixes is None and s.get("device"):          # settings from before there were mixes
            mixes = [{"name": "Mix 1", "device": s["device"], "channel": s.get("channel", 1),
                      "stereo": s.get("stereo", False)}]
        self.mixes = [clean_mix(m, i + 1) for i, m in enumerate(mixes or [{"name": "Mix 1"}])]
        if s.get("on"):
            self.start()


ENGINE = Engine()
SERVER = {"port": None}


# ---------------------------------------------------------------- websocket

def recv_exact(sock, n):
    buf = b""
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise OSError("closed")
        buf += chunk
    return buf


def ws_frame(payload, opcode=0x2):
    n = len(payload)
    if n < 126:
        head = struct.pack("!BB", 0x80 | opcode, n)
    elif n < 65536:
        head = struct.pack("!BBH", 0x80 | opcode, 126, n)
    else:
        head = struct.pack("!BBQ", 0x80 | opcode, 127, n)
    return head + payload


def ws_reader(sock, listener):
    """Phones send their name, which mix they want and how many blocks per message; mostly this notices when they
    leave."""
    try:
        while listener.alive:
            head = recv_exact(sock, 2)
            opcode, n = head[0] & 0x0F, head[1] & 0x7F
            if n == 126:
                n = struct.unpack("!H", recv_exact(sock, 2))[0]
            elif n == 127:
                n = struct.unpack("!Q", recv_exact(sock, 8))[0]
            mask = recv_exact(sock, 4) if head[1] & 0x80 else b"\0\0\0\0"
            if n > 65536:
                break
            data = bytes(b ^ mask[i % 4] for i, b in enumerate(recv_exact(sock, n)))
            if opcode == 0x8:
                break
            if opcode == 0x1:
                try:
                    msg = json.loads(data)
                    if "name" in msg:
                        listener.name = str(msg["name"])[:40].strip()
                    if "mix" in msg:
                        listener.mix = ENGINE.mix_for(msg["mix"])
                        ENGINE.send_config(listener)
                    if "pack" in msg:
                        listener.pack = max(1, min(MAX_PACK, int(msg["pack"])))
                except ValueError:
                    pass
    except OSError:
        pass
    listener.alive = False


# ---------------------------------------------------------------- http

def lan_ips():
    ips = set()
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))        # no packet is sent; this just picks the main route
        ips.add(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    if sys.platform == "darwin":
        out = subprocess.run(["ifconfig"], capture_output=True, text=True).stdout
        for line in out.splitlines():
            line = line.strip()
            if line.startswith("inet ") and not line.startswith("inet 127.") and not line.startswith("inet 169.254."):
                ips.add(line.split()[1])
    else:
        try:
            for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
                ip = info[4][0]
                if not ip.startswith(("127.", "169.254.")):
                    ips.add(ip)
        except OSError:
            pass
    return sorted(ips) or ["127.0.0.1"]


def qr_svg(text):
    import qrcode
    import qrcode.image.svg
    img = qrcode.make(text, image_factory=qrcode.image.svg.SvgPathFillImage, border=2, box_size=10)
    buf = io.BytesIO()
    img.save(buf)
    return buf.getvalue()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def local(self):
        return self.client_address[0] in ("127.0.0.1", "::1")

    def send(self, body, ctype, code=200):
        if isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def send_json(self, obj):
        self.send(json.dumps(obj), "application/json")

    def do_GET(self):
        path, _, query = self.path.partition("?")
        if path in ("/", "/index.html"):
            self.send((WEB / "listen.html").read_bytes(), "text/html; charset=utf-8")
        elif path == "/ws" and self.headers.get("Upgrade", "").lower() == "websocket":
            from urllib.parse import parse_qs
            self.serve_ws(parse_qs(query).get("mix", [""])[0])
        elif path == "/mixes":                      # phones show the list before they connect
            self.send_json(ENGINE.public_mixes())
        # the control screen and its API are only for this Mac
        elif not self.local():
            self.send_error(404)
        elif path == "/host":
            self.send((WEB / "host.html").read_bytes(), "text/html; charset=utf-8")
        elif path == "/api/state":
            st = ENGINE.state()
            st["urls"] = [f"http://{ip}:{SERVER['port']}/" for ip in lan_ips()]
            st["devices"] = ENGINE.devices()
            self.send_json(st)
        elif path == "/qr.svg":
            from urllib.parse import parse_qs
            url = parse_qs(query).get("u", [""])[0]
            self.send(qr_svg(url), "image/svg+xml")
        else:
            self.send_error(404)

    def do_POST(self):
        if not self.local():
            return self.send_error(404)
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        if self.path == "/api/start":
            ENGINE.start()
        elif self.path == "/api/stop":
            ENGINE.stop()
        elif self.path == "/api/mixes":
            ENGINE.set_mixes(body.get("mixes") or [])
        elif self.path == "/api/buffer":
            ENGINE.set_buffer(body.get("buffer"))
        elif self.path == "/api/refresh":
            ENGINE.refresh_devices()
        else:
            return self.send_error(404)
        ENGINE.save()
        self.send_json({"ok": True})

    def serve_ws(self, mix):
        key = self.headers["Sec-WebSocket-Key"]
        accept = base64.b64encode(hashlib.sha1((key + WS_GUID).encode()).digest()).decode()
        self.send_response(101)
        self.send_header("Upgrade", "websocket")
        self.send_header("Connection", "Upgrade")
        self.send_header("Sec-WebSocket-Accept", accept)
        self.end_headers()
        self.wfile.flush()

        sock = self.connection
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        try:
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_TOS, DSCP_VOICE)
        except OSError:
            pass
        listener = Listener(self.client_address[0], ENGINE.mix_for(mix))
        threading.Thread(target=ws_reader, args=(sock, listener), daemon=True).start()
        try:
            sock.sendall(ws_frame(json.dumps(ENGINE.config(listener)).encode(), 0x1))
            with ENGINE.lock:
                ENGINE.listeners.add(listener)
            pending = []                 # audio blocks waiting to go out together

            def flush():
                if pending:
                    sock.sendall(ws_frame(b"".join(pending)))
                    pending.clear()

            def handle(item):
                if isinstance(item, str):  # config: send any audio before it first, so the order holds
                    flush()
                    sock.sendall(ws_frame(item.encode(), 0x1))
                else:
                    pending.append(item)

            while listener.alive:
                try:
                    handle(listener.q.get(timeout=1))
                except queue.Empty:
                    continue
                # anything else already waiting (after a Wi-Fi stall) goes in the same message
                while True:
                    try:
                        handle(listener.q.get_nowait())
                    except queue.Empty:
                        break
                if len(pending) >= listener.pack:
                    flush()
        except OSError:
            pass
        finally:
            listener.alive = False
            with ENGINE.lock:
                ENGINE.listeners.discard(listener)
            self.close_connection = True


# ---------------------------------------------------------------- app listeners (UDP)
#
# The Intercom phone app talks UDP on the same port number as the web page.
#   app -> Mac   b"ICH1" + JSON {"mix", "name", "listen"}   every second (also how we notice it's gone)
#                b"ICB1"                                    leaving
#   Mac -> app   b"ICJ1" + JSON config                      in reply to every hello, and when things change
#                b"ICA1" + header + this block + previous block
# Each audio packet carries the previous block too, so one lost packet costs nothing. A lost UDP packet is just a
# blip the app papers over, instead of TCP holding everything back until it's resent.

UDP_AUDIO, UDP_CONFIG, UDP_HELLO, UDP_BYE = b"ICA1", b"ICJ1", b"ICH1", b"ICB1"
UDP_TIMEOUT = 5.0
DSCP_VOICE = 0xB8          # "expedited forwarding": Wi-Fi routers put it in the voice queue (WMM), ahead of other traffic


class UdpListener:
    kind = "app"

    def __init__(self, sock, peer, mix):
        self.sock, self.peer = sock, peer
        self.addr = peer[0]
        self.mix = mix
        self.name = ""
        self.pack = 1
        self.since = time.time()
        self.last_seen = time.time()
        self.alive = True
        self.channels = 1
        self.seq = 0
        self.prev = b""

    def send(self, data):
        try:
            self.sock.sendto(data, self.peer)
        except OSError:          # buffer full or network gone: drop it, never hold up the audio
            pass

    def push(self, data):
        if isinstance(data, str):
            cfg = json.loads(data)
            if cfg.get("channels") != self.channels:
                self.channels, self.prev = cfg.get("channels", 1), b""
            self.send(UDP_CONFIG + data.encode())
            return
        frames = len(data) // (2 * self.channels)
        head = struct.pack("<4sIBBH", UDP_AUDIO, self.seq & 0xFFFFFFFF, self.channels, 1 if self.prev else 0, frames)
        self.send(head + data + self.prev)
        self.seq += 1
        self.prev = data if len(data) == frames * 2 * self.channels else b""


def udp_server(port):
    import select
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    if not WINDOWS:     # on Windows this would let two programs share the port and split the traffic
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_TOS, DSCP_VOICE)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 1 << 20)
    except OSError:
        pass
    sock.bind(("0.0.0.0", port))
    sock.setblocking(False)      # sends happen in the audio callback: they must never wait
    clients = {}

    def drop(peer):
        l = clients.pop(peer, None)
        if l:
            l.alive = False
            with ENGINE.lock:
                ENGINE.listeners.discard(l)

    while True:
        ready, _, _ = select.select([sock], [], [], 1.0)
        now = time.time()
        if ready:
            try:
                data, peer = sock.recvfrom(4096)
            except OSError:
                data = b""
            if data[:4] == UDP_HELLO:
                try:
                    msg = json.loads(data[4:] or b"{}")
                except ValueError:
                    msg = {}
                l = clients.get(peer)
                if l is None:
                    l = clients[peer] = UdpListener(sock, peer, ENGINE.mix_for(msg.get("mix", "")))
                l.last_seen = now
                l.name = str(msg.get("name", ""))[:40].strip()
                l.mix = ENGINE.mix_for(msg.get("mix", l.mix))
                with ENGINE.lock:
                    if msg.get("listen"):
                        ENGINE.listeners.add(l)
                    else:
                        ENGINE.listeners.discard(l)
                ENGINE.send_config(l)
            elif data[:4] == UDP_BYE:
                drop(peer)
        for peer, l in list(clients.items()):
            if now - l.last_seen > UDP_TIMEOUT:
                drop(peer)


def advertise(port):
    """Bonjour, so the phone app finds this Mac without anyone typing an IP address."""
    if sys.platform != "darwin":
        threading.Thread(target=advertise_zeroconf, args=(port,), daemon=True).start()
        return None
    try:
        name = subprocess.run(["scutil", "--get", "ComputerName"], capture_output=True, text=True).stdout.strip()
        # a little shell minder takes the advert down once we're gone, even if we're killed or crash
        minder = (f'dns-sd -R "$0" _intercom._udp local {port} >/dev/null 2>&1 & c=$!; '
                  f'while kill -0 {os.getpid()} 2>/dev/null; do sleep 2; done; kill $c')
        return subprocess.Popen(["/bin/sh", "-c", minder, name or "Intercom"],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        return None


def advertise_zeroconf(port):
    """Bonjour without macOS's dns-sd (Windows): the python zeroconf package answers the phones itself."""
    try:
        from zeroconf import ServiceInfo, Zeroconf
        host = socket.gethostname()
        ips = [ip for ip in lan_ips() if ip != "127.0.0.1"]
        info = ServiceInfo("_intercom._udp.local.", f"{host}._intercom._udp.local.", port=port,
                           addresses=[socket.inet_aton(ip) for ip in ips], server=f"{host}.local.")
        zc = Zeroconf()
        zc.register_service(info, allow_name_change=True)
        SERVER["zeroconf"] = (zc, info)
    except Exception:
        pass        # no zeroconf: the app still works, people type the address instead


def stop_advertising():
    zc = SERVER.pop("zeroconf", None)
    if zc:
        try:
            zc[0].unregister_service(zc[1])
            zc[0].close()
        except Exception:
            pass


class Server(ThreadingHTTPServer):
    allow_reuse_address = not WINDOWS   # on Windows a second Intercom would share 8080 instead of moving to 8081
    daemon_threads = True


def start_server():
    for port in PORTS:
        try:
            server = Server(("0.0.0.0", port), Handler)
        except OSError:
            continue
        server.daemon_threads = True
        SERVER["port"] = port
        threading.Thread(target=server.serve_forever, daemon=True).start()
        threading.Thread(target=udp_server, args=(port,), daemon=True).start()
        SERVER["bonjour"] = advertise(port)
        return server
    sys.exit(f"Ports {PORTS.start}-{PORTS.stop - 1} are all in use. Is Intercom already running?")


def resume_last_session():
    ENGINE.load(load_settings())


def keep_awake():
    """Stop macOS App Nap from slowing us down when the window is hidden - phones would hear dropouts.
    On Windows: keep the PC from sleeping and opt out of "efficiency mode" throttling when minimised."""
    if WINDOWS:
        try:
            import ctypes
            k32 = ctypes.windll.kernel32
            k32.SetThreadExecutionState(0x80000000 | 0x00000001)    # ES_CONTINUOUS | ES_SYSTEM_REQUIRED

            class Throttling(ctypes.Structure):
                _fields_ = [("Version", ctypes.c_ulong), ("ControlMask", ctypes.c_ulong),
                            ("StateMask", ctypes.c_ulong)]
            state = Throttling(1, 1, 0)                              # execution speed: never throttle
            k32.SetProcessInformation(k32.GetCurrentProcess(), 4, ctypes.byref(state), ctypes.sizeof(state))
            k32.SetPriorityClass(k32.GetCurrentProcess(), 0x00008000)  # ABOVE_NORMAL_PRIORITY_CLASS
        except Exception:
            pass
        return None
    try:
        from Foundation import NSProcessInfo
        opts = 0x00FFFFFF | 0xFF00000000      # NSActivityUserInitiated | NSActivityLatencyCritical
        return NSProcessInfo.processInfo().beginActivityWithOptions_reason_(opts, "Streaming intercom audio")
    except Exception:
        return None


# ---------------------------------------------------------------- main

def run_app():
    import webview
    server = start_server()
    threading.Thread(target=resume_last_session, daemon=True).start()
    token = keep_awake()  # noqa: F841  (must stay referenced)
    webview.create_window("Intercom", f"http://127.0.0.1:{SERVER['port']}/host", width=1000, height=740,
                          min_size=(820, 600), background_color="#0b0c10")
    webview.start()
    ENGINE.stop()
    stop_advertising()
    server.shutdown()
    os._exit(0)


def main():
    if getattr(sys, "frozen", False) or "--app" in sys.argv:
        return run_app()
    start_server()
    resume_last_session()
    token = keep_awake()  # noqa: F841
    url = f"http://127.0.0.1:{SERVER['port']}/host"
    print(f"\nIntercom control screen: {url}\nLeave this window open. Ctrl+C to stop.\n")
    if "--no-browser" not in sys.argv:
        webbrowser.open(url)
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        ENGINE.stop()
        stop_advertising()
        print("\nStopped.")


if __name__ == "__main__":
    main()
