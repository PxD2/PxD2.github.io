<p align="center"><img src="squawk/web/pxd2-logo.webp" alt="PXD2" height="56"></p>

# Squawk

**One easy screen for local AI and the machines and gadgets around you, on [Lemonade](https://lemonade-server.ai/).**

Squawk is the public, software-only edition of PXD2's ASTRO COMS: no PXD2 hardware, accounts or services needed. It runs entirely on your own computers and devices.

Squawk is a simple push-to-talk app. Hold the button (or a $10 handheld, or a Bluetooth button), say what you
want, and the right machine answers out loud or runs the job you set up. It works on a home or classroom
network with no internet, and keeps working when one machine goes down.

| Today's local AI setup | Squawk on Lemonade |
|---|---|
| One server, one desk | A fleet: ESP32 handhelds, Pi 5 nodes, GPU workstations, datacenter GPUs |
| Needs the internet | Works on a local network with no internet |
| If the box goes down, it's down | Live health checks and automatic failover to the next machine |
| One model for every job | Routes each job by size: small on the edge, large on the big GPUs |
| Keyboard and screen | Push-to-talk voice in and out, in a browser or from a $10 handheld |
| Speed numbers only | Tokens per second and tokens per watt-hour, from your own power meter |
| Chat only | Runs the jobs you whitelist on each machine, with a spoken confirm for anything risky |

## Run it

Needs Python 3.10+ and nothing else. No packages to install.

Download [squawk-0.1.0.zip](https://pxd2.github.io/squawk/squawk-0.1.0.zip) and unzip it.

**One click:** Windows, double-click `Start Squawk.bat`. macOS, `Start Squawk.command`. Linux and Raspberry Pi,
double-click `install-squawk.pxd2` once (it adds Squawk to your app menu and desktop; add `--autostart` to start it
at login). Or from a terminal in the folder:

1. Start [Lemonade](https://lemonade-server.ai/) on one or more machines and load a chat model.
   For voice, also load `Whisper-Base` and `kokoro-v1`.
2. Run the hub:

   ```
   python -m squawk
   ```

3. Open `http://localhost:8650` and hold **SQUAWK** (or the space bar) to talk.

The first run writes a starter config to `~/.squawk.json`. Add your Lemonade machines there, or use
**Add node** in the page, or let Squawk look for them:

```
python -m squawk --scan 192.168.1       # probes .1–.254 on port 13305
```

```json
{
  "bind": "127.0.0.1",
  "port": 8650,
  "hub_key": "",
  "nodes": [
    {"name": "this computer", "url": "http://127.0.0.1:13305/api/v1"},
    {"name": "gpu box",       "url": "http://gpu-box.local:13305/api/v1", "weight": 2}
  ]
}
```

To let handhelds and other devices on the network use the hub, set `"bind": "0.0.0.0"` and a `hub_key`.
Devices send the key in an `X-Squawk-Key` header.

## Jobs: run your workflows by voice, from anywhere on the network

Put a **Squawk Agent** on any machine (a Pi 5, a workstation, a server). It runs only the jobs written in its own
local file: the hub sends a job *name*, never a command.

```
python -m squawk.agent --jobs ~/.squawk-jobs.json --bind 0.0.0.0
```

```json
{
  "key": "a-long-random-key",
  "jobs": {
    "uptime": {"say": "system uptime",         "cmd": ["uptime", "-p"]},
    "backup": {"say": "back up the projects",  "cmd": ["/home/pi/bin/backup.sh"], "timeout": 600},
    "reboot": {"say": "reboot this machine",   "cmd": ["sudo", "systemctl", "reboot"], "confirm": true}
  }
}
```

Add the agent to the hub config: `"agents": [{"name": "pi5", "url": "http://pi5.local:8651", "key": "a-long-random-key"}]`.
Then say "run the backup on pi5". Squawk matches the job by its words, or asks a small model to pick from the list,
runs it, and reads back the result. Jobs marked `confirm` wait for a spoken "confirm" from the same device within
60 seconds.

## Handhelds: AiPi Lite and other xiaozhi-esp32 devices

Squawk speaks the device protocol of the open-source [xiaozhi-esp32](https://github.com/78/xiaozhi-esp32)
firmware, so an AiPi Lite (or any of the dozens of ESP32-S3 boards that firmware supports) becomes a Squawk
handheld: you talk, Lemonade transcribes, Squawk runs a job or answers, and the reply plays on the device. Push-to-talk
and hands-free both work. Nothing goes to a vendor cloud.

1. **Back up the device first.** With the AiPi on USB:
   `esptool.py --chip esp32s3 read_flash 0x0 0x1000000 aipi-lite-backup.bin`
   Keep that file: it holds the factory partition, and it lets you restore the stock firmware.
2. Flash the open xiaozhi-esp32 firmware for the `xorigin/aipi-lite` board (see that project's build guide).
3. In the device's Wi-Fi setup page, set the OTA address to your hub: `http://<hub-host>:8650/xiaozhi/ota/`
4. In the hub config, turn the bridge on and lock it to your devices:

```json
"bind": "0.0.0.0",
"xiaozhi": {"token": "a-long-random-token", "devices": ["aa:bb:cc:dd:ee:ff"], "tier": "small", "mode": "assist"}
```

The hub needs `libopus` (Raspberry Pi OS and most Linux systems have it; elsewhere install `libopus0` or put the
Opus library on the path). The device's spoken "confirm" works for jobs, tied to that device.

## Squawk Tags: Bluetooth buttons far below ESP32 level

A coin-cell BLE button or an nRF52 sensor only has to broadcast five bytes. A Pi running the relay hears it and
runs the mapped job.

```
pip install bleak
python -m squawk.ble --config ~/.squawk-ble.json
```

Advertisement: manufacturer data `"SQ"`, version `1`, a press counter, a job code, and optionally a 4-byte
HMAC-SHA256 signature. Only listed tags are heard, counters must move forward (no replays), keyed tags must sign
every press, and Tags can never run jobs that need a spoken confirm. `squawk/ble.py` has the reference encoder for
firmware authors.

## Benchmark: speed and energy

```
python -m squawk.bench --watts "gpu box=310" "pi5=11" --out bench
```

Runs the same prompts on every live node and model after a warm-up and writes `bench.md` (a table ready to publish)
and `bench.json`. Tokens per watt-hour uses the watts you read from your meter for each node. See
[DEMO.md](DEMO.md) for the first real run and a demo video shot list.

## Modes

- **Assist**: short spoken answers.
- **Short**: one-line answers for small devices.

## Job sizes

Squawk reads model sizes from their names (`Qwen3-14B-GGUF` is 14B) and routes:
**small** under 4.5B, **medium** 4.5–16B, **large** 16B and up. If the best machine fails, the job moves to
the next one and the failed machine is marked offline until it answers a health check again.

## API for small nodes

| Call | What it does |
|---|---|
| `POST /api/ask` `{"text", "tier", "mode"}` | Text in, answer out (JSON) |
| `POST /api/voice?tier=small&mode=assist` (WAV body) | Voice in, JSON with transcript, answer and base64 WAV |
| `POST /api/voice?format=wav` (WAV body) | Voice in, raw WAV back, text in `X-Squawk-Transcript` / `X-Squawk-Answer` headers (for microcontrollers) |
| `GET /api/nodes`, `POST /api/nodes/refresh`, `POST /api/nodes/add` | The fleet |
| `POST /api/scan` `{"hosts": ["192.168.1"]}` | Find Lemonade servers |
| `GET /api/stats`, `POST /api/power` `{"watts"}` | Speed and energy |
| `GET /api/jobs`, `POST /api/job` `{"job": "pi5/uptime"}` | Agent jobs (buttons and Tags cannot run confirm jobs) |
| `/xiaozhi/ota/`, `/xiaozhi/v1/` (WebSocket) | xiaozhi-esp32 handhelds such as the AiPi Lite |

## Tests

```
python -m unittest -v
```

The tests run a mock fleet (an edge node, a workstation and a GPU server) and check routing, failover, voice in
both formats, the hub key, the energy math, the agent's safety rules, spoken confirmation and the Tag wire format.

See [ROADMAP.md](ROADMAP.md) for where Squawk is going.

## License

Open source in two layers (see [LICENSE](LICENSE)):
- **Apache-2.0** for the building blocks other projects use: the Lemonade client, the Squawk Tag format, the Opus and WebSocket helpers and the xiaozhi device bridge.
- **AGPL-3.0** for the hub, routing, jobs, agent and UI, with a [commercial license](COMMERCIAL.md) for closed use.

"Squawk" and the PXD2 logo are trademarks; see [TRADEMARKS.md](TRADEMARKS.md). Contributions: [CONTRIBUTING.md](CONTRIBUTING.md).

Created by Chad Peters · PXD2.
