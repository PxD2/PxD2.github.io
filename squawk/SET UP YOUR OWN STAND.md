# Set up your own Lemonade Stand

Pool the computers you already have into one local AI you can talk to. Nothing here needs the internet once
Lemonade and its models are installed, and nothing leaves your network.

## What you need

- One or more computers with [Lemonade](https://lemonade-server.ai/) installed. Any mix works: AMD, Intel or
  NVIDIA, Windows, macOS, Linux or a Raspberry Pi. One machine is enough to start.
- Python 3.10 or newer on each machine. Pitcher installs no packages.
- A microphone and speakers on the machine you talk to (or an AiPi Lite handheld, see the README).

## 1. Start the hub (the machine you talk to)

1. Start Lemonade and load a chat model. For voice, also load `Whisper-Base` and `kokoro-v1`.
2. Unzip Pitcher and double-click **Start Pitcher** (`.bat` on Windows, `.command` on macOS; on Linux or a Pi,
   double-click `install-pitcher.pxd2` once, then open Pitcher from the app menu).
3. Your browser opens `http://localhost:8650`. Hold **TALK** (or the space bar), ask a question, and let go.

That is a working one-machine stand. The page shows your **stand code**, like `K7QM-2RXT`.

## 2. Add your other machines

On each extra computer:

1. Start Lemonade so other machines on your network can reach it: `lemonade-server serve --host 0.0.0.0`.
2. Unzip Pitcher and double-click **Join Lemonade Stand**. Type the stand code from the hub's page.
3. It appears in the hub's fleet list within a few seconds.

Windows hub only: if nothing joins, double-click **Allow Lemonade Stand** once on the hub and approve it. It adds
one firewall rule (UDP 8651, your local network only).

## 3. Check it works

- Ask the same question twice. The page shows which machine answered and how fast.
- Turn one machine off and ask again. Another machine answers.
- Ask something it might get wrong, then say **"look it up"**. It reads a source and names it.

## 4. Test your stand and send the results back (Suga)

Double-click **Test My Stand** (`.bat` on Windows, `.command` on macOS; on Linux or a Pi it is in the app menu
after you install). Or run `python -m squawk.suga`. It takes a minute or two and checks, in order:

| Check | What it does |
|---|---|
| system | Your OS, CPU, RAM and GPUs (names only) |
| install | Every Pitcher file is present; whether handheld audio (Opus) is available |
| tests | Runs Pitcher's 109 built-in tests on your machine |
| lemonade | Which of your Lemonade servers answer, and that a chat model is loaded |
| speed | Tokens per second on each machine, two timed runs after a warm-up |
| pool | All machines answering at once, if you have two or more |
| suga_vote | Eight fact questions, three tries each across your machines: are the tries in agreement, and did any wrong answer get said with confidence? |

Every check ends PASS, SKIP (with the reason) or FAIL (with what to do). One check failing never stops the rest.

The report goes to a **Pitcher Reports** folder in your home folder, as `.json` (for us) and `.md` (for you). It
holds no IP addresses, computer names, user names or file paths, and it is sealed: if it is cut off or changed on
the way, we will know. A page then opens with the summary filled in: drag the `.json` file into the box and
press Submit, or post the `.json` in the PXD2 Discord.

To check a report yourself: `python -m squawk.suga verify stand-report-....json`.

## 5. Measure your own setup in more depth

```
python -m squawk.bench          # tokens per second on every machine in your stand
python -m squawk.truthbench     # how often it is right, flagged, or wrong and sure
```

Put a plug-in power meter on a machine and the bench can report tokens per watt-hour too (see the README).

## Staying safe

- Joining machines announce themselves on your local network only, signed with your stand code. Keep the code
  private, the way you would a Wi-Fi password.
- `--host 0.0.0.0` lets anything on your network use that machine's Lemonade. Only do this on a network you trust.
- If handhelds or other devices use the hub, set a `hub_key` in `~/.squawk.json` (see the README).

## Tell us what broke

This is early software from a one-person studio. The quickest way is **Test My Stand** above. Or open an issue at
https://github.com/PxD2/PxD2.github.io/issues with what you ran, what you expected and what happened.

Pitcher and The Lemonade Stand are PXD2 names. Lemonade is AMD's local AI server. MIT license.
