# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Chad Peters · PXD2
"""Put an AiPi Lite (ESP32-S3) on Squawk: back it up, flash the official open xiaozhi-esp32 release, set it up.

    python -m squawk.handheld check            # find the handheld on USB and show the chip
    python -m squawk.handheld flash            # back up the whole chip, then flash (asks first)
    python -m squawk.handheld restore FILE     # put a backup back
    python -m squawk.handheld hub              # is this computer's Squawk reachable by the handheld?

Nothing from this computer goes onto the handheld: no Wi-Fi name, no password, no account. After flashing, the
handheld makes its own setup hotspot and its owner types in their own Wi-Fi and their own Squawk address there.
The firmware is the unmodified MIT-licensed xiaozhi-esp32 release for the xorigin/aipi-lite board, checked against
a pinned SHA-256 before it is written. Flashing needs `esptool` (installed on first use).
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import socket
import subprocess
import sys
import time
import urllib.request
import zipfile
from pathlib import Path

RELEASE = "v2.6.0"
ZIP_URL = f"https://github.com/78/xiaozhi-esp32/releases/download/{RELEASE}/{RELEASE}_xorigin-aipi-lite.zip"
SHA256 = "17987cf3d884c77aaa4bda0b0eedd0607df1428c52f395c61c4f5676ecb965d0"   # merged-binary.bin inside that zip
FLASH_SIZE = 0x1000000          # AiPi Lite: 16 MB
ESPRESSIF_VID = 0x303A


def lan_ip() -> str:
    """This computer's address on the local network (no packet is sent)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def ota_url(ip: str, port: int = 8650) -> str:
    return f"http://{ip}:{port}/xiaozhi/ota/"


def setup_steps(ip: str, port: int = 8650) -> str:
    return (f"""
Set it up (about a minute, from a phone or laptop):
  1. Join the Wi-Fi hotspot the handheld shows (named like "Xiaozhi-XXXX"). Turn mobile data off.
  2. Open http://192.168.4.1
  3. FIRST open the Advanced tab and set the OTA URL to:   {ota_url(ip, port)}
     (that is this computer's Squawk; without it the stock firmware calls its vendor's cloud)
  4. Then pick YOUR Wi-Fi, type YOUR password, and save. The handheld restarts and talks to Squawk.
Squawk must be running with --bind 0.0.0.0 and TCP {port} allowed (Windows: Allow Lemonade Stand.bat).""")


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def firmware_bytes(path: str | None) -> bytes:
    """The merged image from a local .bin/.zip, or the pinned release downloaded from GitHub. Always hash-checked
    unless the caller passed their own .bin on purpose."""
    if path and path.lower().endswith(".bin"):
        return Path(path).read_bytes()
    if path:
        raw = Path(path).read_bytes()
    else:
        print(f"downloading {RELEASE} aipi-lite firmware from github.com/78/xiaozhi-esp32 ...")
        raw = urllib.request.urlopen(urllib.request.Request(ZIP_URL, headers={"User-Agent": "Squawk"}), timeout=300).read()
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        if z.namelist() != ["merged-binary.bin"]:
            raise SystemExit(f"unexpected zip contents: {z.namelist()}")
        data = z.read("merged-binary.bin")
    if sha256(data) != SHA256:
        raise SystemExit(f"firmware hash doesn't match {RELEASE}; nothing was written.")
    return data


def _esptool(*args: str) -> int:
    try:
        import esptool  # noqa: F401
    except ImportError:
        subprocess.run([sys.executable, "-m", "pip", "install", "-q", "esptool", "pyserial"], check=True)
    cmd = [sys.executable, "-m", "esptool", *args]
    print(">", "esptool", " ".join(args))
    return subprocess.run(cmd).returncode


def find_port() -> str | None:
    try:
        from serial.tools import list_ports
    except ImportError:
        subprocess.run([sys.executable, "-m", "pip", "install", "-q", "pyserial"], check=True)
        from serial.tools import list_ports
    ports = list(list_ports.comports())
    for p in ports:
        if p.vid == ESPRESSIF_VID:
            return p.device
    usb = [p for p in ports if p.vid]
    if len(usb) == 1:
        return usb[0].device
    print("serial ports seen:" if ports else "no serial ports at all")
    for p in ports:
        print(f"  {p.device}  vid={p.vid and hex(p.vid)} pid={p.pid and hex(p.pid)}  {p.description}")
    return None


def _quiet_find() -> str | None:
    import contextlib
    import io as _io
    with contextlib.redirect_stdout(_io.StringIO()):
        return find_port()


def hub_reachable(ip: str, port: int = 8650, timeout: float = 3) -> tuple[bool, str]:
    try:
        body = urllib.request.urlopen(urllib.request.Request(
            ota_url(ip, port), data=b"{}", headers={"Content-Type": "application/json"}), timeout=timeout).read()
        j = json.loads(body)
        return ("websocket" in j), j.get("websocket", {}).get("url", "")
    except Exception as e:   # noqa: BLE001 - any failure means "not reachable"; say why
        return False, str(e)[:120]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="squawk.handheld", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("action", choices=["check", "flash", "restore", "hub"])
    ap.add_argument("file", nargs="?", help="restore: the backup .bin")
    ap.add_argument("--port", help="serial port (found automatically)")
    ap.add_argument("--firmware", help="use a local release .zip (hash-checked) or your own merged .bin")
    ap.add_argument("--hub-port", type=int, default=8650)
    ap.add_argument("--yes", action="store_true", help="don't ask before writing")
    ap.add_argument("--wait", type=int, default=0, help="seconds to keep looking for the handheld (replug it meanwhile)")
    a = ap.parse_args(argv)
    ip = lan_ip()

    if a.action == "hub":
        ok, info = hub_reachable(ip, a.hub_port)
        print(f"Squawk at {ota_url(ip, a.hub_port)}: {'reachable' if ok else 'NOT reachable'} ({info})")
        if not ok:
            print("Start Pitcher with:  python -m squawk --bind 0.0.0.0   and allow TCP", a.hub_port, "on this network.")
        return 0 if ok else 1

    port = a.port or find_port()
    deadline = time.time() + a.wait
    if not port and a.wait:
        print(f"Waiting up to {a.wait} s for the handheld: plug it in (hold its button while plugging in) ...")
    while not port and time.time() < deadline:
        time.sleep(2)
        port = _quiet_find()
    if not port:
        print("No handheld found on USB. Hold the AiPi's button while plugging in USB-C, then try again.")
        return 1
    print(f"handheld on {port}")
    if a.action == "check":
        return _esptool("--chip", "esp32s3", "--port", port, "chip-id")
    if a.action == "restore":
        if not a.file:
            ap.error("restore needs the backup file")
        return _esptool("--chip", "esp32s3", "--port", port, "--baud", "921600", "write-flash", "0x0", a.file)

    data = firmware_bytes(a.firmware)
    print(f"firmware ready: xiaozhi-esp32 {RELEASE} for AiPi Lite ({len(data) // 1024} KB, sha256 {sha256(data)[:12]}...)")
    if not a.yes and input("Back up the handheld, then replace its firmware? Type yes: ").strip().lower() != "yes":
        print("Nothing was written.")
        return 1
    backup = Path(f"aipi-backup-{time.strftime('%Y%m%d-%H%M%S')}.bin").resolve()
    # The handheld can drop off USB for a moment as it resets: find it again and retry, slower each time.
    ok = False
    for attempt, baud in enumerate(("921600", "460800", "115200", "115200", "115200", "115200")):
        if attempt:
            print(f"retry {attempt}: waiting for the handheld to come back ...")
            t_end = time.time() + 60
            port = None
            while not port and time.time() < t_end:
                time.sleep(1)
                port = a.port or _quiet_find()
            if not port:
                break
            time.sleep(1.5)
        rc = _esptool("--chip", "esp32s3", "--port", port, "--baud", baud, "read-flash", "0x0", hex(FLASH_SIZE), str(backup))
        if rc == 0 and backup.is_file() and backup.stat().st_size == FLASH_SIZE:
            ok = True
            break
    if not ok:
        print("Backup failed, so nothing was written. Hold the button while plugging in, and try again.")
        return 1
    print(f"backup saved: {backup}  (undo any time: python -m squawk.handheld restore \"{backup}\")")
    fw = backup.with_name(f"xiaozhi-{RELEASE}-aipi-lite.bin")
    fw.write_bytes(data)
    for attempt, baud in enumerate(("460800", "115200", "115200", "115200")):
        if attempt:
            print(f"write retry {attempt}: waiting for the handheld ...")
            t_end, port = time.time() + 60, None
            while not port and time.time() < t_end:
                time.sleep(1)
                port = a.port or _quiet_find()
            if not port:
                break
            time.sleep(1.5)
        rc = _esptool("--chip", "esp32s3", "--port", port, "--baud", baud, "write-flash", "0x0", str(fw))
        if rc == 0:
            break
    if rc != 0:
        print("Write failed. Your backup is safe; restore it with the command above.")
        return rc
    print("\nFlashed. Nothing from this computer was copied to the handheld." + setup_steps(ip, a.hub_port))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
