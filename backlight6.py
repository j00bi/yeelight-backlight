"""
Yeelight Monitor Backlight (Ambilight)
- Threaded sender with rate limiting and write-timeout socket (no non-blocking).
- Smooth is always >= command interval — bulb stays in continuous transition.
- Temporal weighted averaging for flicker suppression.
- Dark Mode fallback to warm white.
- Adaptive White (kelvin estimation) and saturation boost.
"""

import argparse
import socket
import time
import json
import sys
import threading
import queue

import mss
import numpy as np

# ---------------------------------------------------------------------------
# Yeelight comms
# ---------------------------------------------------------------------------

def connect_yeelight(ip, port, connect_timeout=5, write_timeout=0.25):
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(connect_timeout)
    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    sock.connect((ip, port))
    sock.settimeout(write_timeout)   # switch to write timeout after connect
    return sock

def send_command(sock, method, params):
    cmd = json.dumps({"id": 1, "method": method, "params": params}) + "\r\n"
    sock.sendall(cmd.encode())
    # Drain the bulb's response from our receive buffer.
    # The bulb sends {"id":1,"result":["ok"]}\r\n for every command.
    # If we never read it, our recv buffer fills → TCP flow control →
    # bulb blocks trying to deliver ACKs → stops accepting commands → stuck.
    _drain(sock)

def _drain(sock):
    """Read and discard all pending bytes from the socket receive buffer."""
    try:
        while True:
            data = sock.recv(4096)
            if not data:
                raise OSError("Connection closed by bulb")
    except socket.timeout:
        pass  # nothing left to read — good

def set_power(sock, on=True, smooth_ms=500):
    state = "on" if on else "off"
    send_command(sock, "set_power", [state, "smooth", smooth_ms])

# ---------------------------------------------------------------------------
# Threaded sender — rate-limited, 1-slot drop queue
# ---------------------------------------------------------------------------

class YeelightSender(threading.Thread):
    """
    Background thread that drains a 1-slot queue at a controlled rate.
    Only the latest command matters — stale ones are replaced.
    Uses a write-timeout socket instead of non-blocking to avoid
    half-written TCP frames that corrupt the bulb's command parser.
    """

    def __init__(self, ip, port, max_rate=10):
        super().__init__(daemon=True)
        self.ip        = ip
        self.port      = port
        self.max_rate  = max_rate
        self.min_interval = 1.0 / max_rate
        self.cmd_queue = queue.Queue(maxsize=1)
        self.sock      = None
        self.error     = None
        self._stop     = threading.Event()

    def connect(self):
        self.sock = connect_yeelight(self.ip, self.port)
        set_power(self.sock, on=True)
        time.sleep(0.15)

    def put(self, method, params):
        """Replace queued command with the latest one."""
        try:
            self.cmd_queue.put_nowait((method, params))
        except queue.Full:
            try:
                self.cmd_queue.get_nowait()
            except queue.Empty:
                pass
            try:
                self.cmd_queue.put_nowait((method, params))
            except queue.Full:
                pass

    def stop(self):
        self._stop.set()

    def _reconnect(self):
        try: self.sock.close()
        except: pass
        for delay in (1, 2, 4):
            try:
                self.sock = connect_yeelight(self.ip, self.port)
                return True
            except Exception:
                time.sleep(delay)
        return False

    def run(self):
        last_send = 0.0
        while not self._stop.is_set():
            try:
                method, params = self.cmd_queue.get(timeout=0.1)
            except queue.Empty:
                continue

            # Rate limit — enforce minimum interval between commands
            now  = time.time()
            wait = self.min_interval - (now - last_send)
            if wait > 0:
                time.sleep(wait)

            try:
                send_command(self.sock, method, params)
                last_send = time.time()
            except socket.timeout:
                # Bulb TCP buffer temporarily full — drop this frame safely.
                # The write-timeout socket won't leave a partial frame in the
                # buffer (sendall raises before any bytes are sent or after
                # the full write; timeout mid-write is handled by the OS).
                pass
            except (OSError, BrokenPipeError, ConnectionResetError):
                if self._reconnect():
                    try:
                        send_command(self.sock, method, params)
                        last_send = time.time()
                    except Exception:
                        pass
                else:
                    self.error = "Reconnect failed after 3 attempts"

# ---------------------------------------------------------------------------
# Screen capture & analysis
# ---------------------------------------------------------------------------

def build_regions(mon, edge_width):
    ox, oy = mon["left"], mon["top"]
    w, h   = mon["width"], mon["height"]
    return [
        {"left": ox,             "top": oy,                  "width": w,          "height": edge_width},
        {"left": ox,             "top": oy + h - edge_width, "width": w,          "height": edge_width},
        {"left": ox,             "top": oy + edge_width,     "width": edge_width, "height": h - 2 * edge_width},
        {"left": ox + w - edge_width, "top": oy + edge_width,"width": edge_width, "height": h - 2 * edge_width},
    ]

def capture_analysis(sct, regions, gamma, saturation_boost):
    all_pixels = []
    for region in regions:
        img  = sct.grab(region)
        px   = np.frombuffer(img.rgb, dtype=np.uint8).reshape(-1, 3).astype(np.float32)
        step = max(1, len(px) // 2000)
        all_pixels.append(px[::step])

    if not all_pixels:
        return (128, 128, 128, 0.5, 4000, 0.5)

    combined = np.concatenate(all_pixels, axis=0) / 255.0  # RGB order (img.rgb)

    # Gamma-correct linear average
    linear     = np.power(combined, gamma)
    avg_linear = linear.mean(axis=0)
    avg        = np.power(np.clip(avg_linear, 0, 1), 1.0 / gamma)
    r_ch, g_ch, b_ch = avg.tolist()

    # Perceived luminance
    luminance = 0.2126 * r_ch + 0.7152 * g_ch + 0.0722 * b_ch

    # HSV-style saturation
    max_c = max(r_ch, g_ch, b_ch)
    min_c = min(r_ch, g_ch, b_ch)
    current_sat = (max_c - min_c) / max_c if max_c > 0 else 0.0

    # Kelvin estimate from colour temperature heuristic
    kelvin = 4000.0
    if max_c > 0.05:
        r_norm     = r_ch / (g_ch + 0.01)
        b_norm     = b_ch / (g_ch + 0.01)
        kelvin_est = 4000 + (b_norm - r_norm) * 4000
        kelvin     = float(np.clip(kelvin_est, 2700, 6500))

    # Saturation boost (normalise to max, then boost chroma)
    nr, ng, nb = (r_ch / max_c, g_ch / max_c, b_ch / max_c) if max_c > 0 else (r_ch, g_ch, b_ch)
    grey = (nr + ng + nb) / 3.0
    nr   = grey + (nr - grey) * saturation_boost
    ng   = grey + (ng - grey) * saturation_boost
    nb   = grey + (nb - grey) * saturation_boost

    fin_r = int(np.clip(nr, 0, 1) * 255)
    fin_g = int(np.clip(ng, 0, 1) * 255)
    fin_b = int(np.clip(nb, 0, 1) * 255)

    return (fin_r, fin_g, fin_b, current_sat, kelvin, luminance)

def color_distance(c1, c2):
    return sum((a - b) ** 2 for a, b in zip(c1, c2)) ** 0.5

# ---------------------------------------------------------------------------
# Main loop
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description="Yeelight Ambilight")
    parser.add_argument("--ip",            required=True,           help="Bulb IP")
    parser.add_argument("--port",          type=int,   default=55443)
    parser.add_argument("--monitor",       type=int,   default=-1,   help="Monitor index (-1 = last)")
    parser.add_argument("--edge",          type=int,   default=80,   help="Edge capture thickness px")
    parser.add_argument("--brightness",    type=int,   default=100,  help="Brightness 1-100")
    parser.add_argument("--smooth",        type=int,   default=120,  help="Base transition ms (never goes below cmd interval)")
    parser.add_argument("--saturation",    type=float, default=1.5,  help="Saturation boost")
    parser.add_argument("--gamma",         type=float, default=2.2)
    parser.add_argument("--fps",           type=int,   default=30,   help="Capture loop FPS")
    parser.add_argument("--max-rate",      type=int,   default=10,   help="Max commands/sec to bulb")
    parser.add_argument("--smooth-frames", type=int,   default=5,    help="Temporal averaging window")
    parser.add_argument("--rgb-threshold", type=int,   default=25,   help="Min color distance to send RGB update")
    parser.add_argument("--dark-threshold",type=float, default=0.10, help="Luminance below this → Dark Mode")
    parser.add_argument("--dark-kelvin",   type=int,   default=2700, help="Kelvin in Dark Mode")
    args = parser.parse_args()

    # smooth must be >= command interval so bulb is always mid-transition
    cmd_interval_ms = int(1000 / args.max_rate)
    safe_smooth     = max(args.smooth, cmd_interval_ms + 20)
    if safe_smooth != args.smooth:
        print(f"[info] smooth raised from {args.smooth}ms → {safe_smooth}ms to match max-rate ({args.max_rate} cmd/s)")

    with mss.mss() as _sct:
        monitor_idx = args.monitor if args.monitor >= 0 else len(_sct.monitors) - 1
        if monitor_idx == 0 or monitor_idx >= len(_sct.monitors):
            sys.exit(f"Invalid monitor index {monitor_idx}")
        mon = _sct.monitors[monitor_idx]

    regions = build_regions(mon, args.edge)

    print(f"Connecting to {args.ip}:{args.port} ...")
    sender = YeelightSender(args.ip, args.port, max_rate=args.max_rate)
    try:
        sender.connect()
    except Exception as e:
        sys.exit(f"Connection failed: {e}")
    sender.start()
    print(f"Connected. smooth={safe_smooth}ms  max-rate={args.max_rate}/s  fps={args.fps}  avg-frames={args.smooth_frames}")
    print("Ctrl+C to stop.\n")

    color_history  = []
    last_mode      = None
    last_kelvin    = 4000.0
    last_sent_rgb  = None
    min_loop_time  = 1.0 / args.fps

    try:
        with mss.mss() as sct:
            while True:
                t0 = time.time()

                # --- Capture & analyse ---
                r, g, b, raw_sat, kelvin, luminance = capture_analysis(
                    sct, regions, args.gamma, args.saturation
                )

                # --- Temporal weighted average ---
                color_history.append((r, g, b, luminance, kelvin, raw_sat))
                if len(color_history) > args.smooth_frames:
                    color_history.pop(0)

                n       = len(color_history)
                weights = list(range(1, n + 1))
                total_w = sum(weights)

                avg_r   = sum(c[0] * w for c, w in zip(color_history, weights)) / total_w
                avg_g   = sum(c[1] * w for c, w in zip(color_history, weights)) / total_w
                avg_b   = sum(c[2] * w for c, w in zip(color_history, weights)) / total_w
                avg_lum = sum(c[3] * w for c, w in zip(color_history, weights)) / total_w
                avg_k   = sum(c[4] * w for c, w in zip(color_history, weights)) / total_w
                avg_sat = sum(c[5] * w for c, w in zip(color_history, weights)) / total_w

                r_avg = int(np.clip(avg_r, 0, 255))
                g_avg = int(np.clip(avg_g, 0, 255))
                b_avg = int(np.clip(avg_b, 0, 255))

                # --- Mode decision ---
                if avg_lum < args.dark_threshold:
                    current_mode = 'dark'
                elif avg_sat < 0.15:
                    current_mode = 'white'
                else:
                    current_mode = 'rgb'

                # --- Distance from last sent colour ---
                dist = color_distance((r_avg, g_avg, b_avg), last_sent_rgb) if last_sent_rgb else 999.0

                # --- Send to bulb ---
                # smooth is ALWAYS >= safe_smooth — never 0.
                # This keeps the bulb continuously transitioning rather than
                # getting slammed with instant jumps that overflow its queue.
                if current_mode == 'dark':
                    if last_mode != 'dark':
                        sender.put("set_scene", ["ct", args.dark_kelvin, args.brightness, safe_smooth])
                        last_kelvin   = float(args.dark_kelvin)
                        last_sent_rgb = (r_avg, g_avg, b_avg)

                elif current_mode == 'white':
                    if last_mode != 'white' or abs(avg_k - last_kelvin) > 100:
                        sender.put("set_scene", ["ct", int(avg_k), args.brightness, safe_smooth])
                        last_kelvin   = avg_k
                        last_sent_rgb = (r_avg, g_avg, b_avg)

                else:  # rgb
                    if last_mode != 'rgb' or dist > args.rgb_threshold:
                        rgb_int = (r_avg << 16) | (g_avg << 8) | b_avg
                        sender.put("set_scene", ["color", rgb_int, args.brightness, safe_smooth])
                        last_sent_rgb = (r_avg, g_avg, b_avg)

                last_mode = current_mode

                # --- Sender error reporting ---
                if sender.error:
                    print(f"\n[warn] {sender.error}")
                    sender.error = None

                # --- FPS throttle ---
                elapsed = time.time() - t0
                sleep   = min_loop_time - elapsed
                if sleep > 0:
                    time.sleep(sleep)

                # --- Status line ---
                mode_label = f"DARK {args.dark_kelvin}K" if current_mode == 'dark' else current_mode.upper()
                print(
                    f"\r  [{mode_label:<10}] lum={avg_lum:.2f} sat={avg_sat:.2f} "
                    f"RGB({r_avg:3d},{g_avg:3d},{b_avg:3d}) dist={dist:5.1f}  ",
                    end="", flush=True,
                )

    except KeyboardInterrupt:
        print("\nStopping...")
    finally:
        sender.stop()
        try: sender.sock.close()
        except: pass

if __name__ == "__main__":
    main()
