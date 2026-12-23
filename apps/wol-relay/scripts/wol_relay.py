"""Wake-on-LAN relay: sends a magic packet onto the LAN for a named machine.

A pod on the cluster network cannot reach the LAN with a broadcast, so this runs with
hostNetwork and sends from the node itself. Callers (e.g. Home Assistant) use plain HTTP:

    POST /wake/<name>   wakes the MAC configured for <name>: 204, or 404 for an unknown name
    GET  /healthz       200 while the relay runs

Only the machines listed in WOL_TARGETS can be woken, so the open port cannot be used to
send packets to arbitrary MACs.
"""

import http.server
import json
import os
import re
import socket
import sys

MAC_PATTERN = re.compile(r"^[0-9a-f]{2}([:-][0-9a-f]{2}){5}$")


def load_targets(raw):
    """Parses WOL_TARGETS ({"name": "aa:bb:cc:dd:ee:ff"}); exits on an invalid MAC."""
    targets = {}
    for name, mac in json.loads(raw or "{}").items():
        mac = str(mac).strip().lower()
        if not MAC_PATTERN.match(mac):
            sys.exit(f"WOL_TARGETS: '{name}' has no valid MAC: {mac!r}")
        targets[name] = bytes.fromhex(mac.replace(":", "").replace("-", ""))
    return targets


TARGETS = load_targets(os.environ.get("WOL_TARGETS"))
BROADCAST = os.environ.get("WOL_BROADCAST", "255.255.255.255")
PORT = int(os.environ.get("PORT", "9199"))
# Port 9 (discard) is the usual Wake-on-LAN port; 7 (echo) covers older adapters.
WOL_PORTS = (9, 7)


def send_magic_packet(mac):
    packet = b"\xff" * 6 + mac * 16
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        for port in WOL_PORTS:
            sock.sendto(packet, (BROADCAST, port))


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200 if self.path == "/healthz" else 404)
        self.end_headers()

    def do_POST(self):
        name = self.path.removeprefix("/wake/") if self.path.startswith("/wake/") else None
        mac = TARGETS.get(name) if name else None
        if mac is None:
            self.send_response(404)
            self.end_headers()
            return
        send_magic_packet(mac)
        print(f"woke '{name}' via {BROADCAST}", flush=True)
        self.send_response(204)
        self.end_headers()

    def log_message(self, fmt, *args):
        # The health probe would otherwise log every few seconds; wakes are printed above.
        pass


if __name__ == "__main__":
    print(f"wol-relay on :{PORT}, broadcast {BROADCAST}, targets {sorted(TARGETS)}", flush=True)
    http.server.ThreadingHTTPServer(("", PORT), Handler).serve_forever()
