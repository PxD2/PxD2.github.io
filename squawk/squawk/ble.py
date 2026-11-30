# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 Chad Peters · PXD2
"""Squawk Tag relay: tiny Bluetooth devices trigger hub jobs through a Pi (or any Linux/Windows/macOS box).

Devices far below ESP32 level (a BLE button, a coin-cell tag, an nRF52 sensor) only need to broadcast a
short advertisement. The relay hears it, checks it, and asks the hub to run the mapped job.

Advertisement (manufacturer data, company id from config; 0xFFFF is the Bluetooth SIG test id):

    byte 0-1  "SQ"            magic
    byte 2    version (1)
    byte 3    counter         increments every press (0-255, wraps)
    byte 4    code            which job (mapped in config)
    byte 5-8  tag (optional)  first 4 bytes of HMAC-SHA256(key, mac|counter|code) when the tag has a key

Safety
- Only tags listed in config are heard; codes map to job ids; jobs that need a spoken confirm are refused.
- A counter that does not move forward is ignored (stops replays and repeated advertisements).
- Tags with a key must sign every press; unsigned or badly signed presses are ignored.

    pip install bleak
    python -m squawk.ble --config ~/.squawk-ble.json

config:
{
  "hub": "http://127.0.0.1:8650", "hub_key": "",
  "company_id": 65535,
  "tags": {"AA:BB:CC:DD:EE:01": {"name": "bench button", "key": "", "codes": {"1": "pi5/uptime", "2": "pi5/backup"}}}
}
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import hmac
import json
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

MAGIC = b"SQ"
VERSION = 1


@dataclass
class Press:
    address: str
    counter: int
    code: int
    signed: bool


def sign(key: str, address: str, counter: int, code: int) -> bytes:
    msg = address.upper().encode() + bytes([counter & 0xFF, code & 0xFF])
    return hmac.new(key.encode(), msg, hashlib.sha256).digest()[:4]


def encode(counter: int, code: int, key: str = "", address: str = "") -> bytes:
    """What a tag broadcasts (used by tests and by firmware authors as the reference)."""
    body = MAGIC + bytes([VERSION, counter & 0xFF, code & 0xFF])
    return body + (sign(key, address, counter, code) if key else b"")


def decode(address: str, data: bytes, key: str = "") -> Press | None:
    if len(data) < 5 or data[:2] != MAGIC or data[2] != VERSION:
        return None
    counter, code = data[3], data[4]
    if key:
        if len(data) < 9 or not hmac.compare_digest(data[5:9], sign(key, address, counter, code)):
            return None
    return Press(address.upper(), counter, code, bool(key))


def newer(counter: int, last: int | None) -> bool:
    """True if counter moved forward from last, allowing the 255 -> 0 wrap."""
    if last is None:
        return True
    d = (counter - last) & 0xFF
    return 0 < d < 128


class Relay:
    def __init__(self, cfg: dict, post=None):
        self.cfg = cfg
        self.tags = {k.upper(): v for k, v in cfg.get("tags", {}).items()}
        self.last: dict[str, int] = {}
        self.post = post or self._post

    def _post(self, job: str) -> dict:
        req = urllib.request.Request(self.cfg.get("hub", "http://127.0.0.1:8650") + "/api/job",
                                     data=json.dumps({"job": job}).encode(),
                                     headers={"Content-Type": "application/json", "X-Squawk-Key": self.cfg.get("hub_key", "")})
        try:
            with urllib.request.urlopen(req, timeout=900) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            return {"error": f"hub said {e.code}"}
        except Exception as e:  # noqa: BLE001
            return {"error": str(e)}

    def heard(self, address: str, data: bytes) -> dict | None:
        tag = self.tags.get(address.upper())
        if not tag:
            return None
        p = decode(address, data, tag.get("key", ""))
        if not p or not newer(p.counter, self.last.get(p.address)):
            return None
        self.last[p.address] = p.counter
        job = tag.get("codes", {}).get(str(p.code))
        if not job:
            return {"tag": tag.get("name", address), "code": p.code, "error": "no job for this code"}
        return {"tag": tag.get("name", address), "code": p.code, "job": job, "result": self.post(job)}


async def listen(relay: Relay):
    from bleak import BleakScanner  # optional dependency: pip install bleak

    company = int(relay.cfg.get("company_id", 0xFFFF))

    def cb(device, adv):
        data = (adv.manufacturer_data or {}).get(company)
        if data:
            out = relay.heard(device.address, bytes(data))
            if out:
                print(time.strftime("%H:%M:%S"), json.dumps(out)[:300])

    async with BleakScanner(detection_callback=cb):
        print(f"Listening for Squawk Tags ({len(relay.tags)} known)…")
        while True:
            await asyncio.sleep(3600)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="squawk.ble", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default=str(Path.home() / ".squawk-ble.json"))
    a = ap.parse_args(argv)
    asyncio.run(listen(Relay(json.loads(Path(a.config).read_text(encoding="utf-8")))))


if __name__ == "__main__":
    main()
