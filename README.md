# 💡 Yeelight Monitor Backlight

**DIY bias lighting that matches your screen content in real-time.**

Captures screen edges and sends the dominant color to a Yeelight bulb over LAN — no cloud, low latency, privacy-first. Built for fast content like anime and gaming with threaded processing and temporal smoothing.

[![Python 3.10+](https://img.shields.io/badge/python-3.10+-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

---

## ✨ Features

- **Real-time color matching** — Screen edge colors reflected on your Yeelight bulb
- **Threaded architecture** — Dedicated sender thread with drop queue for smooth performance
- **Rate limiting** — Prevents bulb queue overflow during fast scene cuts
- **Temporal smoothing** — Weighted averaging filters flashes and transitions
- **Dark mode** — Automatic warm white fallback when screen is dim
- **Adaptive white** — Kelvin estimation for low-saturation scenes
- **Multi-monitor support** — Capture from any connected display
- **LAN only** — No cloud dependency, works offline

## 🚀 Quick Start

### 1. Find your bulb

```bash
python discover.py
```

This sends a multicast search and prints any Yeelight bulbs found on your network. Note the IP address.

### 2. Run the backlight

```bash
python backlight6.py --ip 192.168.100.200 --monitor 1
```

The bulb will turn on and start matching your screen edge colors.

## ⚙️ Options

```
--ip IP              Yeelight bulb IP (required)
--port PORT          TCP port, default 55443
--monitor N          Monitor index (-1 = last), default -1
--edge N             Edge capture width in pixels, default 80
--brightness N       Brightness 1-100, default 100
--smooth N           Base transition ms, default 120
--saturation N       Saturation boost multiplier, default 1.5
--gamma N            Gamma correction, default 2.2
--fps N              Capture loop FPS, default 30
--max-rate N         Max commands/sec to bulb, default 10
--smooth-frames N    Temporal averaging window, default 5
--rgb-threshold N    Min color distance to send RGB update, default 25
--dark-threshold N   Luminance below this triggers Dark Mode, default 0.10
--dark-kelvin N      Kelvin temperature in Dark Mode, default 2700
```

## 🎯 Presets

**Snappier response (less smoothing):**
```bash
python backlight6.py --ip 192.168.100.200 --monitor 1 --max-rate 8 --smooth-frames 2 --smooth 60
```

**More saturation, earlier dark mode trigger:**
```bash
python backlight6.py --ip 192.168.100.200 --monitor 1 --saturation 2.0 --dark-threshold 0.15
```

**Anime-friendly (recommended):**
```bash
python backlight6.py --ip 192.168.100.200 --monitor 1 --max-rate 8 --smooth-frames 4
```

## 🏗️ How It Works

1. Opens TCP connection to Yeelight bulb on port 55443
2. Sender thread runs in background, rate-limited to prevent queue overflow
3. `mss` grabs screen edge regions (all 4 edges)
4. Pixels averaged in linear light with gamma correction
5. Temporal weighted averaging over recent frames filters flashes
6. Mode decision: dark (warm white) / white (adaptive kelvin) / rgb (full color)
7. Only sends when color distance exceeds threshold
8. Bulb ACKs are drained from socket to prevent TCP deadlock

## 📁 Project Structure

```
yeelight-backlight/
├── backlight6.py      # Current version (threaded, rate-limited)
├── backlight5.py      # Previous iteration
├── backlight4.py      # Dark mode fallback version
├── backlight3.py      # Temporal smoothing version
├── backlight2.py      # Multi-edge capture version
├── backlight.py       # Original single-threaded version
├── discover.py        # Yeelight bulb discovery tool
├── LICENSE            # MIT License
└── README.md          # This file
```

## 🔧 Tech Stack

- **Language:** Python 3.10+
- **Screen Capture:** `mss` (fast, cross-platform)
- **Color Processing:** NumPy (linear light, gamma correction)
- **Protocol:** Yeelight LAN (TCP, port 55443)

## 📋 Requirements

```bash
pip install mss numpy
```

## ⚠️ Notes

- Bulb and laptop must be on the same WiFi network
- The LAN protocol supports up to 4 simultaneous connections
- Rate limit: 60 commands/min per connection — `--max-rate 8` stays well under
- On exit, bulb keeps the last color (doesn't turn off)

## 📄 License

MIT License — see [LICENSE](LICENSE) for details.

## 🤝 Contributing

Contributions welcome! Feel free to open issues or submit PRs.

---

**Built with ❤️ by [Husni Sarafi](https://github.com/j00bi)**
