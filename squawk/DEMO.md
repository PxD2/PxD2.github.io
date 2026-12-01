# Real run and demo video

A checklist for the first run on real hardware, and a shot list for a three-minute video.

## 1. The AI machine (Windows or Linux PC)
1. Install [Lemonade](https://lemonade-server.ai/) and start it so web pages and other devices may use it:
   `LEMONADE_ALLOWED_ORIGINS=https://pxd2.github.io lemonade-server serve`
   To let other machines reach it, also set the host to `0.0.0.0` (see `lemonade-server serve --help`).
   (On Windows, set `LEMONADE_ALLOWED_ORIGINS` in System Properties → Environment Variables, then start Lemonade.)
2. In Lemonade's model manager, load: one small chat model (around 1–4B), one medium (8–14B), `Whisper-Base` and `kokoro-v1`.
3. Check it answers: open `http://localhost:13305` and chat once.

## 2. The hub
- Windows: double-click **Start Pitcher.bat**. macOS: **Start Pitcher.command**. Linux or Pi: double-click **install-pitcher.pxd2** once, then open Pitcher from the app menu.
- The page opens at `http://localhost:8650`. The Fleet panel should show your Lemonade machine in green.
- Hold **SQUAWK** and ask "what is a solar charge controller?" You should hear the answer.

## 3. A Pi 5 as a job runner
1. Copy the Pitcher folder to the Pi. Make `~/.squawk-jobs.json` with a long random `key` and two jobs, one safe
   (`uptime`) and one with `"confirm": true`.
2. Start the agent: `python3 -m squawk.agent --bind 0.0.0.0`
3. Add it to the hub config under `"agents"` with the same key, and restart the hub.
4. Say "what's the system uptime on pi5". Then try the confirm job: Pitcher asks; say "confirm".

## 4. The AiPi Lite handheld
1. Back up the chip: `esptool.py --chip esp32s3 read_flash 0x0 0x1000000 aipi-lite-backup.bin` and keep the file.
2. Flash the open xiaozhi-esp32 firmware for `xorigin/aipi-lite`.
3. In its Wi-Fi setup page, set the OTA address to `http://<hub-computer>:8650/xiaozhi/ota/`.
4. In the hub config set `"bind": "0.0.0.0"` and `"xiaozhi": {"token": "<long random>", "devices": ["<the AiPi's MAC>"]}`.
5. Press and talk. Then ask it to run the Pi job.

## 5. Numbers
Read your power meter while each machine is working, then:
`python -m squawk.bench --watts "this computer=<watts>" --out bench`
Publish `bench.md` with the video and in the Lemonade challenge entry.

## Video shot list (about three minutes)
1. **0:00 The problem** (15 s). One sentence: local AI is one box on one desk; this shop runs on solar with no internet.
2. **0:15 The fleet** (20 s). The Pitcher page: fleet panel with machines in green, power panel.
3. **0:35 Voice on the desk** (30 s). Hold SQUAWK, ask a question, hear the answer. Show which machine answered.
4. **1:05 The handheld** (30 s). The AiPi Lite: ask a question across the room, hear it answer.
5. **1:35 Jobs** (30 s). "Run the backup on pi5", then the confirm flow on a risky job.
6. **2:05 Failover** (20 s). Unplug or stop one machine; ask again; another machine answers.
7. **2:25 Numbers** (20 s). The bench table: tokens per second and tokens per watt-hour, on solar.
8. **2:45 Close** (15 s). Open source, runs on Lemonade, link to pxd2.github.io/squawk.
