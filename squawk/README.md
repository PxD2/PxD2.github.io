<p align="center"><img src="squawk/web/pxd2-logo.webp" alt="PXD2" height="56"></p>

# Pitcher · The Lemonade Stand

**One easy screen for local AI and the machines and gadgets around you, on [Lemonade](https://lemonade-server.ai/).**

Pitcher is the public, software-only edition of PXD2's ASTRO COMS: no PXD2 hardware, accounts or services needed. It runs entirely on your own computers and devices.

Pitcher is a simple push-to-talk app. Hold the button (or a $10 handheld, or a Bluetooth button), say what you
want, and the right machine answers out loud or runs the job you set up. It works on a home or classroom
network with no internet, and keeps working when one machine goes down.

| Today's local AI setup | Pitcher on Lemonade |
|---|---|
| One server, one desk | A fleet: ESP32 handhelds, Pi 5 nodes, GPU workstations, datacenter GPUs |
| A week of networking to pool machines | **The Lemonade Stand:** each machine double-clicks Join and types a code. No addresses, no port forwarding |
| Needs the internet | Works on a local network with no internet |
| A local model can sound sure and be wrong | Every answer is a 3-sample vote; when they disagree it says so and can **look it up** in a locked-down reader |
| If the box goes down, it's down | Live health checks and automatic failover to the next machine |
| One model for every job | Routes each job by size: small on the edge, large on the big GPUs |
| Keyboard and screen | Push-to-talk voice in and out, in a browser or from a $10 handheld |
| Speed numbers only | Tokens per second and tokens per watt-hour, from your own power meter |
| Chat only | Runs the jobs you whitelist on each machine, with a spoken confirm for anything risky |

## Run it

Needs Python 3.10+ and nothing else. No packages to install.

Download [pitcher-0.2.0.zip](https://pxd2.github.io/squawk/pitcher-0.2.0.zip) and unzip it.

**One click:** Windows, double-click `Start Pitcher.bat`. macOS, `Start Pitcher.command`. Linux and Raspberry Pi,
double-click `install-pitcher.pxd2` once (it adds Pitcher to your app menu and desktop; add `--autostart` to start it
at login). Or from a terminal in the folder:

1. Start [Lemonade](https://lemonade-server.ai/) on one or more machines and load a chat model.
   For voice, also load `Whisper-Base` and `kokoro-v1`.
2. Run the hub:

   ```
   python -m squawk
   ```

3. Open `http://localhost:8650` and hold **SQUAWK** (or the space bar) to talk.

The first run writes a starter config to `~/.squawk.json`. Add your Lemonade machines there, or use
**Add node** in the page, or let Pitcher look for them:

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

## The Lemonade Stand: pool the machines you already have

No IP addresses, no port forwarding, no networking week.

1. Start Pitcher on the machine you'll talk to. The page shows a **stand code** like `K7QM-2RXT`.
2. On every other machine with a GPU or NPU: start Lemonade so the network can reach it
   (`lemonade-server serve --host 0.0.0.0`), then double-click **Join Lemonade Stand**
   (`Join Lemonade Stand.bat` on Windows, `.command` on macOS, "Join Lemonade Stand" in the Linux/Pi app menu)
   and type the code.
3. It appears in the hub's fleet within seconds. (Windows hub: the first time, double-click
   **Allow Lemonade Stand** once and approve it. It adds a single firewall rule: UDP 8651, local subnet only.)
4. That's it. Answers are now voted across every joined GPU, and if one
   machine drops, the others carry on.

Each machine also reports its GPU (name, VRAM, load) from `nvidia-smi` on NVIDIA or `amd-smi` / `rocm-smi` on
AMD, and the hub sends work to the least busy card that still has VRAM free, so a box that's busy rendering
isn't handed the next answer. Same code for NVIDIA and AMD; machines without either tool are routed by speed.

How it stays safe: joining machines announce themselves on your local network only (UDP 8651), each
announcement is signed with the stand code and time-stamped, the hub uses the address the announcement really
came from, and only private network addresses can join. Nothing is opened to the internet.

### Machines that aren't on your network (a laptop on the road, a cloud GPU)

Announcements stay on the local network on purpose. For a machine somewhere else, such as a laptop away from
home or a cloud GPU (for example an AMD Developer Cloud MI300X), open an SSH tunnel from the hub to it and add
the tunnel's local address as a node; the traffic stays encrypted and nothing is exposed to the internet:

```
ssh -N -L 13306:127.0.0.1:13305 you@your-cloud-box      # then, in Pitcher: Add node -> http://127.0.0.1:13306/api/v1
```

It then votes, fails over and reports like any other machine in the stand.

## Look it up: the follow-up when Pitcher isn't sure

Each answer is asked three times, spread across your machines. If the three agree, Pitcher answers. If not, it
says it isn't sure and offers to check: say **"look it up"** (or ask **"look up ..."**). Pitcher then reads a
trusted source in a sandboxed reader and answers from it, naming the source.

The reader only opens `https` pages on an allowlist (default: `en.wikipedia.org`, redirects included), resolves
them to public addresses only, sends no cookies, runs no scripts and reads at most 1 MB in 8 seconds.
Set `"lookup": "auto"` to follow up on its own whenever the samples disagree, `"verify"` to check every answer
against a source (slower, and it catches the mistakes all three tries share), `"off"` to turn it off, and
`"lookup_allow"` to change the allowlist.

**Checked facts are remembered.** An answer a source confirmed is kept in `~/.squawk_facts.json` with its sources and
reused next time, instantly and without a model. Only confirmed look-ups go in, never a model's guess. Delete the
file to forget, or set `"remember_facts": false`.

## Jobs: run your workflows by voice, from anywhere on the network

Put a **Pitcher Agent** on any machine (a Pi 5, a workstation, a server). It runs only the jobs written in its own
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
Then say "run the backup on pi5". Pitcher matches the job by its words, or asks a small model to pick from the list,
runs it, and reads back the result. Jobs marked `confirm` wait for a spoken "confirm" from the same device within
60 seconds.

## Handhelds: AiPi Lite and other xiaozhi-esp32 devices

Pitcher speaks the device protocol of the open-source [xiaozhi-esp32](https://github.com/78/xiaozhi-esp32)
firmware, so an AiPi Lite (or any of the dozens of ESP32-S3 boards that firmware supports) becomes a Pitcher
handheld: you talk, Lemonade transcribes, Pitcher runs a job or answers, and the reply plays on the device. Push-to-talk
and hands-free both work. Nothing goes to a vendor cloud.

**Flash it in one step.** Plug the AiPi into your computer with a data USB-C cable and double-click
**Flash AiPi Handheld.bat** (Windows) / **Flash AiPi Handheld.command** (macOS), or run
`python -m squawk.handheld flash --wait 300`. It finds the handheld (waiting while you replug it, and reconnecting if
it drops off USB while resetting), saves a full 16 MB backup, checks the firmware against a pinned SHA-256, writes the
official MIT-licensed xiaozhi-esp32 v2.6.0 build for `xorigin/aipi-lite`, and prints your setup steps. Nothing from
your computer is copied onto the handheld. Undo: `python -m squawk.handheld restore <backup>`. Or flash from Chrome
or Edge with no install at **https://pxd2.github.io/squawk/flash/** (no backup there).

1. Start Pitcher on the network: `python -m squawk --bind 0.0.0.0` (Windows: run **Allow Lemonade Stand.bat** once).
   `python -m squawk.handheld hub` prints your OTA address and checks the handheld can reach it.
2. Join the handheld's **Xiaozhi-XXXX** hotspot from a phone (mobile data off) and open `http://192.168.4.1`.
3. **First** set Advanced → OTA URL to `http://<hub-host>:8650/xiaozhi/ota/`, **then** pick your own Wi-Fi and save.
4. In the hub config, turn the bridge on and lock it to your devices:

```json
"bind": "0.0.0.0",
"xiaozhi": {"token": "a-long-random-token", "devices": ["aa:bb:cc:dd:ee:ff"], "tier": "small", "mode": "assist"}
```

The hub needs `libopus` (Raspberry Pi OS and most Linux systems have it; elsewhere install `libopus0` or put the
Opus library on the path; on Windows, put `opus.dll` or `libopus-0.x64.dll` in the `squawk` folder). The device's spoken "confirm" works for jobs, tied to that device.

## Pitcher Tags: Bluetooth buttons far below ESP32 level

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

## Truth bench: how often is it wrong *and sure*?

```
python -m squawk.truthbench --out truth                 # 135 public fact questions, four modes
python -m squawk.truthbench --modes verify --limit 20   # quick look
python -m squawk.truthbench --questions mine.json       # your own: [["question", ["accepted", "answers"]], ...]
```

A voice assistant is heard, not read, so a confident wrong answer is the worst thing it can do. The truth bench asks
every question in four modes on whatever machines your config or Stand lists: **single** (one try, what most local
assistants do), **vote** (three tries spread over the pooled GPUs; any disagreement is said out loud), **auto** (vote,
then look it up when the tries disagree) and **verify** (vote, then check every answer against a source). Each answer
is scored right, flagged, couldn't-confirm, or **wrong and sure**. `truth.md` leads with a verdict: **PASS** when the
best mode is at least 96% right with zero wrong-and-sure (change it with `--target`).

It writes `truth.json` (every answer, so anyone can re-score it) and `truth-train.jsonl`: every answer a source
confirmed, as chat pairs a local model can be fine-tuned on. Until the models know these facts on their own, Pitcher
keeps them right by checking a source and remembering what it confirmed.

### On AMD hardware in one command

On an AMD Developer Cloud MI300X, a Strix Halo laptop or any Radeon/Instinct box running Lemonade on Linux:

```
bash amd-run.sh
```

It records the AMD hardware (amd-smi / rocm-smi), pulls the same models as the published runs, then runs the speed
bench and the truth bench and leaves everything in one `results-<host>-<date>/` folder. Nothing is uploaded.

## Over LoRa: say it, send a few bytes, hear it on the far side

```
python -m squawk.radio pack "battery at 40 percent"     # 14 bytes on air; far side hears "Battery at 40 percent."
python -m squawk.radio send "on my way" --port COM5      # through any Meshtastic node on USB (pip install meshtastic)
python -m squawk.radio listen --speak                   # say what arrives, in Pitcher's Kokoro voice
```

LoRa carries about 237 bytes a packet, slowly, so Pitcher sends **numbers, not words**. Both ends keep the same
*book* of numbered sentences (with the phrasings that mean each one, and number slots for things like battery
percent). A spoken line becomes an id plus its numbers, 13 to 16 bytes; the receiver expands it from its copy and
speaks it. Each frame names its book by CRC-32 and is refused if the books differ. The frame format (WRB1) is the
open one from encyc-lex, so either side can read the other's frames. A general book ships in `squawk/books/basic.json`.

## Relay: hand a message to another assistant and hear its answer

Say **"ask the assistant …"** (your own trigger words) and Pitcher drops the message as a small JSON file in a folder
another agent watches (a desktop assistant with a file-queue tool, a script, anything). When a reply file comes back
addressed to Pitcher, it is spoken on the handheld, right away if it is connected or the next time it wakes. Ask
"any new messages?" any time. The files are the whole interface; nothing else is sent anywhere.

```json
"relay": {"name": "squawk", "agent": "Assistant", "outbox": "C:/agent/outbox", "inbox": "C:/agent/inbox",
          "triggers": ["ask the assistant", "tell the assistant"]}
```

Settings that belong to one install only (relay folders, agents and keys) can go in `local.json` next to Pitcher;
it is read after your config and never shipped.

## Workshop: real work by the offline models, by voice

Say **"workshop: write the patrol spec for the training map"** and the offline models do it: Pitcher picks the project
from your notes (`CUE - <project>.md` primers plus the library), picks a model by the kind of work (a coder for code,
a bigger model for writing, the biggest for "think hard"), runs it on whichever machine is free **and has room on its
GPU** (it never spills a model onto the CPU), and saves the finished work as a Markdown note. The handheld reads back a
short summary. "open the coder" loads a model, "what models are open" and "workshop status" tell you where things stand.

If the local model can't finish it, it says so and offers to pass the task, **with its draft**, to a stronger AI
through the relay, as a full work order: goal and steps, the project's notes (as paths, read only as needed), the
machines that are up with their free GPU memory, your rules, and where results go. The cheap part stays local.

## The handheld routes itself

In persona mode the answer call also decides where a request goes, in the same model call (no extra model, no model
swap): answer it, run a job, hand it to the workshop, schedule it, look it up, or offer the stronger AI. Asked what it
can do, it reads its real feature list instead of guessing. While it works, the handheld's face cycles like a loading
spinner and it says "Working." when an answer takes more than a couple of seconds.

## Schedules, help and sit rep

- **"every morning at 7, workshop: plan the day"**, **"in 20 minutes check disk space"**, **"remind me every evening to
  practice"**: read back, kept only after "confirm", run one at a time, never in the quiet hours (22:00-06:00).
- **"help"**: what this hub can really do, out loud.
- **"sit rep"** or **/sitrep**: every link (handheld USB or Wi-Fi, each model server with its GPU memory, workshop
  machines, jobs agents, the relay) with a green/amber/red light, what is running and waiting, and a live feed of
  what was heard, what answered it and how many milliseconds it took. Every Pitcher process on a computer writes to
  one feed, so the page shows the whole picture.

## Modes

- **Assist**: short spoken answers.
- **Short**: one-line answers for small devices.

## Job sizes

Pitcher reads model sizes from their names (`Qwen3-14B-GGUF` is 14B) and routes:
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
both formats, the hub key, the energy math, the agent's safety rules, spoken confirmation, the Tag wire format, Stand beacons, GPU telemetry, the
look-it-up guards and the truth-bench scoring.

See [ROADMAP.md](ROADMAP.md) for where Pitcher is going.

## License

MIT. See [LICENSE](LICENSE).

"Pitcher" and the PXD2 logo are trademarks; see [TRADEMARKS.md](TRADEMARKS.md). Contributions: [CONTRIBUTING.md](CONTRIBUTING.md).

Created by Chad Peters · PXD2.
