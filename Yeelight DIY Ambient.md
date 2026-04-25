# Yeelight Monitor Backlight

DIY bias lighting that matches your screen content. Captures screen edges and sends the dominant color to a Yeelight bulb over LAN (no cloud, low latency).

## Requirements

```
pip install mss numpy
```

## Quick Start

### 1. Find your bulb

```
python discover.py
```

This sends a multicast search and prints any Yeelight bulbs found on your network. Note the IP address.

### 2. Run the backlight

```
python backlight6.py --ip 192.168.100.200 --monitor 1
```

The bulb will turn on and start matching your screen edge colors.

## Versions

### backlight6.py (current)

Threaded sender with rate limiting, temporal smoothing, dark mode, and adaptive white. Stable for fast content (anime, gaming).

Key features:
- Dedicated sender thread with 1-slot drop queue (latest command wins)
- Rate limiting (`--max-rate`) prevents bulb queue overflow
- Temporal weighted averaging (`--smooth-frames`) filters flashes
- Dark mode fallback to warm white when screen is dim
- Adaptive white — uses kelvin estimation for low-saturation scenes
- Proper ACK draining — reads bulb responses to prevent TCP deadlock

### backlight.py (legacy)

Single-threaded, fire-and-forget. Works fine for slow content but can overflow the bulb queue during fast scene cuts.

## Options (backlight6.py)

```
--ip IP              Yeelight bulb IP (required)
--port PORT          TCP port, default 55443
--monitor N          Monitor index (-1 = last), default -1
--edge N             Edge capture width in pixels, default 80
--brightness N       Brightness 1-100, default 100
--smooth N           Base transition ms, default 120 (auto-raised to match max-rate)
--saturation N       Saturation boost multiplier, default 1.5
--gamma N            Gamma correction, default 2.2
--fps N              Capture loop FPS, default 30
--max-rate N         Max commands/sec to bulb, default 10
--smooth-frames N    Temporal averaging window, default 5
--rgb-threshold N    Min color distance to send RGB update, default 25
--dark-threshold N   Luminance below this triggers Dark Mode, default 0.10
--dark-kelvin N      Kelvin temperature in Dark Mode, default 2700
```

## Examples

Snappier response (less smoothing):
```
python backlight6.py --ip 192.168.100.200 --monitor 1 --max-rate 8 --smooth-frames 2 --smooth 60
```

More saturation, earlier dark mode trigger:
```
python backlight6.py --ip 192.168.100.200 --monitor 1 --saturation 2.0 --dark-threshold 0.15
```

Anime-friendly (recommended):
```
python backlight6.py --ip 192.168.100.200 --monitor 1 --max-rate 8 --smooth-frames 4
```

## How It Works

1. Opens TCP connection to Yeelight bulb on port 55443
2. Sender thread runs in background, rate-limited to prevent queue overflow
3. `mss` grabs screen edge regions (all 4 edges)
4. Pixels averaged in linear light with gamma correction
5. Temporal weighted averaging over recent frames filters flashes
6. Mode decision: dark (warm white) / white (adaptive kelvin) / rgb (full color)
7. Only sends when color distance exceeds threshold
8. Bulb ACKs are drained from socket to prevent TCP deadlock

## Notes

- Bulb and laptop must be on the same WiFi network
- The LAN protocol supports up to 4 simultaneous connections
- Rate limit: 60 commands/min per connection — `--max-rate 8` stays well under
- `set_scene` format: `["color", 0x00RRGGBB, brightness, smooth_ms]`
- Smooth is always auto-raised to be ≥ cmd interval + 20ms to keep bulb in continuous transition
- On exit, bulb keeps the last color (doesn't turn off)
