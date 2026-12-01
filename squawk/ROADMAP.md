# Pitcher roadmap

Pitcher is built to be maintained for years, not for one demo. Each release ships with tests, a changelog and
benchmark numbers from real hardware.

## 0.1 (now)
- Hub: fleet discovery, health checks, routing by job size, automatic failover
- Push-to-talk web UI, text fallback, power panel (tokens per second and per watt-hour)
- Agents: whitelisted jobs on any machine, spoken confirmation
- Pitcher Tags: signed, replay-proof Bluetooth job buttons
- Handhelds: AiPi Lite and other xiaozhi-esp32 devices, push-to-talk and hands-free
- One-click start on Windows, macOS, Linux and Raspberry Pi (.pxd2 installer)
- `squawk bench`: speed and energy report across the fleet

## 0.2
- Simpler handheld setup: a guided flash page for xiaozhi-esp32 boards
- Lemonade NPU path: always-on small model and speech on Ryzen AI
- Published benchmark results: ROCm, Vulkan, NPU and CUDA nodes, speed and energy

## 0.3
- More plug-ins: smart plugs, printers, cameras and other gadgets as one-tap jobs
- Signed agent results and an audit log of every job
- Classroom kit: Pi 5 + handheld + Lemonade, with lesson plans for makerspaces and workforce programs

## Working with Lemonade
Pitcher is a downstream user of [Lemonade](https://lemonade-server.ai/) and tries to give back where it overlaps
Lemonade's working groups:
- **Remote Use**: offline fleets, failover and small-device access patterns
- **Cross-Vendor Support**: ARM (Raspberry Pi 5) and microcontroller clients
- **Auto-Tune**: real-world speed and energy data
- **Enterprise Grade**: a tested, versioned client API
