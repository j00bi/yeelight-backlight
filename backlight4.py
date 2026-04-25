"""
Yeelight Monitor Backlight (Dark Mode Fallback)
- Detects dark screens and switches to a configurable warm white.
- Prevents the light from turning off in Dark Mode.
- Includes Adaptive White and Lag Fix.
- Threaded sender with rate limiting to prevent bulb queue overflow.
"""

import argparse
import socket
import time
import json
import sys
import math
import threading
import queue

import mss
import numpy as np

# ---------------------------------------------------------------------------
# Yeelight comms
# ---------------------------------------------------------------------------

def connect_yeelight(ip, port, timeout=5):
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    sock.connect((ip, port))
    return sock

def send_command(sock, method, params):
    cmd = json.dumps({"id": 1, "method": method, "params": params}) + "\r\n"
    sock.sendall(cmd.encode())

def set_rgb_color(sock, rgb, brightness, smooth_ms):
    r, g, b = rgb
    rgb_int = (r << 16) | (g << 8) | b
    send_command(sock, "set_scene", ["color", rgb_int, brightness, smooth_ms])

def set_white_temp(sock, brightness, kelvin, smooth_ms):
    kelvin = max(2700, min(6500, int(kelvin)))
    send_command(sock, "set_scene", ["ct", kelvin, brightness, smooth_ms])

def set_power(sock, on=True, smooth_ms=500):
    state = "on" if on else "off"
    send_command(sock, "set_power", [state, "smooth", smooth_ms])

def ensure_connected(ip, port, existing_sock=None):
    if existing_sock is not None:
        try:
            existing_sock.sendall(b"")
            return existing_sock
        except OSError:
            try: existing_sock.close()
            except: pass

    for attempt in range(1, 6):
        try:
            sock = connect_yeelight(ip, port)
            return sock
        except (ConnectionRefusedError, socket.timeout, OSError):
            time.sleep(2 * attempt)
    sys.exit(1)

# ---------------------------------------------------------------------------
# Threaded sender — rate-limits commands to the bulb
# ---------------------------------------------------------------------------

class YeelightSender(threading.Thread):
    """
    Runs in a background thread. Consumes commands from a queue at a
    controlled rate so the bulb never gets overloaded.
    Uses a 1-slot queue — only the latest command matters.
    """
    def __init__(self, ip, port, max_rate=15):
        super().__init__(daemon=True)
        self.ip = ip
        self.port = port
        self.max_rate = max_rate          # max commands per second
        self.min_interval = 1.0 / max_rate
        self.cmd_queue = queue.Queue(maxsize=1)
        self.sock = None
        self.error = None
        self._stop_event = threading.Event()

    def connect(self):
        self.sock = connect_yeelight(self.ip, self.port)
        self.sock.setblocking(False)  # non-blocking: never freeze on full buffer
        set_power(self.sock, on=True)
        time.sleep(0.1)

    def put(self, method, params):
        """Drop stale command if any, queue the new one."""
        try:
            self.cmd_queue.put_nowait((method, params))
        except queue.Full:
            # Drop the old one, put the new one
            try:
                self.cmd_queue.get_nowait()
            except queue.Empty:
                pass
            try:
                self.cmd_queue.put_nowait((method, params))
            except queue.Full:
                pass  # just skip this frame

    def stop(self):
        self._stop_event.set()

    def run(self):
        last_send = 0
        while not self._stop_event.is_set():
            try:
                method, params = self.cmd_queue.get(timeout=0.1)
            except queue.Empty:
                continue

            # Rate limit
            now = time.time()
            wait = self.min_interval - (now - last_send)
            if wait > 0:
                time.sleep(wait)

            try:
                send_command(self.sock, method, params)
                last_send = time.time()
            except BlockingIOError:
                # TCP buffer full — bulb is slow, skip this frame
                # Next iteration will send the latest color instead
                pass
            except (OSError, BrokenPipeError):
                # Try reconnect once
                try:
                    self.sock.close()
                except:
                    pass
                try:
                    self.sock = connect_yeelight(self.ip, self.port)
                    self.sock.setblocking(False)
                    send_command(self.sock, method, params)
                    last_send = time.time()
                except BlockingIOError:
                    pass
                except Exception as e:
                    self.error = e

# ---------------------------------------------------------------------------
# Screen capture & Logic
# ---------------------------------------------------------------------------

def build_regions(mon, edge_width, edges):
    ox, oy = mon["left"], mon["top"]
    w, h = mon["width"], mon["height"]
    regions = []
    if "top" in edges: regions.append({"left": ox, "top": oy, "width": w, "height": edge_width})
    if "bottom" in edges: regions.append({"left": ox, "top": oy + h - edge_width, "width": w, "height": edge_width})
    if "left" in edges: regions.append({"left": ox, "top": oy + edge_width, "width": edge_width, "height": h - 2 * edge_width})
    if "right" in edges: regions.append({"left": ox + w - edge_width, "top": oy + edge_width, "width": edge_width, "height": h - 2 * edge_width})
    return regions

def capture_analysis(sct, regions, gamma, saturation_boost):
    all_pixels = []
    for region in regions:
        img = sct.grab(region)
        px = np.array(img, dtype=np.float32)[:, :, :3]
        flat = px.reshape(-1, 3)
        if len(flat) > 2000: flat = flat[:: len(flat) // 2000]
        all_pixels.append(flat)

    if not all_pixels: return (128, 128, 128, 0.5, 4000, 0.5)

    combined = np.concatenate(all_pixels, axis=0) / 255.0

    # 1. Linear Average for Color
    linear = np.power(combined, gamma)
    avg_linear = linear.mean(axis=0)
    avg = np.power(np.clip(avg_linear, 0, 1), 1.0 / gamma)
    # mss returns BGR order
    b_ch, g_ch, r_ch = avg.tolist()

    # 2. Calculate Luminance (Perceived Brightness)
    luminance = 0.2126 * r_ch + 0.7152 * g_ch + 0.0722 * b_ch

    # 3. Calculate Saturation
    max_c = max(r_ch, g_ch, b_ch)
    min_c = min(r_ch, g_ch, b_ch)
    
    if max_c == 0:
        current_sat = 0
    else:
        current_sat = (max_c - min_c) / max_c

    # 4. Estimate Kelvin Temperature
    k = 4000
    if max_c > 0.05:
        r_norm = r_ch / (g_ch + 0.01)
        b_norm = b_ch / (g_ch + 0.01)
        kelvin_est = 4000 + (b_norm - r_norm) * 4000
        k = np.clip(kelvin_est, 2700, 6500)

    # 5. Apply Saturation Boost for RGB Mode
    norm_r, norm_g, norm_b = r_ch, g_ch, b_ch
    if max_c > 0:
        norm_r, norm_g, norm_b = r_ch/max_c, g_ch/max_c, b_ch/max_c

    grey = (norm_r + norm_g + norm_b) / 3.0
    norm_r = grey + (norm_r - grey) * saturation_boost
    norm_g = grey + (norm_g - grey) * saturation_boost
    norm_b = grey + (norm_b - grey) * saturation_boost

    fin_r = int(np.clip(norm_r, 0, 1) * 255)
    fin_g = int(np.clip(norm_g, 0, 1) * 255)
    fin_b = int(np.clip(norm_b, 0, 1) * 255)

    return (fin_r, fin_g, fin_b, current_sat, k, luminance)

def color_distance(c1, c2):
    return sum((a - b) ** 2 for a, b in zip(c1, c2)) ** 0.5

# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description="Yeelight Monitor Backlight")
    parser.add_argument("--ip", default=None, help="Yeelight bulb IP address")
    parser.add_argument("--port", type=int, default=55443)
    parser.add_argument("--monitor", type=int, default=-1)
    parser.add_argument("--edge", type=int, default=80)
    parser.add_argument("--brightness", type=int, default=100, help="Brightness 1-100")
    parser.add_argument("--smooth", type=int, default=50, help="Transition duration ms")
    parser.add_argument("--saturation", type=float, default=1.5, help="Saturation boost for RGB")
    parser.add_argument("--gamma", type=float, default=2.2)
    parser.add_argument("--fps", type=int, default=30, help="Target FPS limit")
    parser.add_argument("--max-rate", type=int, default=15, help="Max commands/sec to bulb (prevents queue overflow)")
    parser.add_argument("--smooth-cut", type=int, default=80, help="Color distance threshold for instant updates (smooth=0 above this)")
    parser.add_argument("--smooth-frames", type=int, default=4, help="Temporal averaging window (frames). Higher = smoother, less flicker.")
    
    # Dark Mode Fallback Args
    parser.add_argument("--dark-threshold", type=float, default=0.10, help="Luminance level to trigger Dark Mode (0.0-1.0)")
    parser.add_argument("--dark-kelvin", type=int, default=2700, help="Kelvin temp for Dark Mode (Warmth)")
    
    args = parser.parse_args()
    if not args.ip: parser.error("--ip is required")

    # Resolve monitor
    with mss.mss() as _sct:
        monitor_idx = args.monitor if args.monitor >= 0 else len(_sct.monitors) - 1
        if monitor_idx == 0 or monitor_idx >= len(_sct.monitors): sys.exit(1)
        mon = _sct.monitors[monitor_idx]

    regions = build_regions(mon, args.edge, ["top", "bottom", "left", "right"])

    print(f"Connecting to {args.ip}...")
    sender = YeelightSender(args.ip, args.port, max_rate=args.max_rate)
    try:
        sender.connect()
    except Exception as e:
        sys.exit(f"Failed: {e}")
    sender.start()

    last_rgb = None
    last_mode = None 
    last_kelvin = 4000
    last_sent_rgb = None  # color last sent to bulb
    
    # Temporal averaging buffer — weighted, newer frames count more
    color_history = []  # list of (r, g, b, luminance, kelvin, raw_sat)
    
    min_loop_time = 1.0 / args.fps
    
    print(f"Running. Dark Mode Fallback: {args.dark_kelvin}K (Threshold: {args.dark_threshold}). Max rate: {args.max_rate} cmd/s. Temporal avg: {args.smooth_frames} frames. Ctrl+C to stop.\n")

    try:
        with mss.mss() as sct:
            while True:
                start_time = time.time()

                # 1. Analyze Screen
                r, g, b, raw_sat, kelvin, luminance = capture_analysis(sct, regions, args.gamma, args.saturation)
                
                # 2. Add to temporal buffer
                color_history.append((r, g, b, luminance, kelvin, raw_sat))
                if len(color_history) > args.smooth_frames:
                    color_history.pop(0)
                
                # 3. Compute weighted average (newer frames weighted more)
                #    Weights: [1, 2, 3, 4] for 4 frames — latest frame has weight 4
                n = len(color_history)
                weights = list(range(1, n + 1))
                total_w = sum(weights)
                
                avg_r = sum(c[0] * w for c, w in zip(color_history, weights)) / total_w
                avg_g = sum(c[1] * w for c, w in zip(color_history, weights)) / total_w
                avg_b = sum(c[2] * w for c, w in zip(color_history, weights)) / total_w
                avg_lum = sum(c[3] * w for c, w in zip(color_history, weights)) / total_w
                avg_kelvin = sum(c[4] * w for c, w in zip(color_history, weights)) / total_w
                avg_sat = sum(c[5] * w for c, w in zip(color_history, weights)) / total_w
                
                r_avg = int(np.clip(avg_r, 0, 255))
                g_avg = int(np.clip(avg_g, 0, 255))
                b_avg = int(np.clip(avg_b, 0, 255))
                
                # 4. Determine Mode (using averaged values)
                if avg_lum < args.dark_threshold:
                    current_mode = 'dark'
                elif avg_sat < 0.15:
                    current_mode = 'white'
                else:
                    current_mode = 'rgb'

                # 5. Compute color distance from last SENT color
                dist = 0
                if last_sent_rgb:
                    dist = color_distance((r_avg, g_avg, b_avg), last_sent_rgb)

                # 6. Queue command — dynamic smooth + temporal filtering
                try:
                    smooth = 0 if dist > args.smooth_cut else args.smooth

                    if current_mode == 'dark':
                        if last_mode != 'dark':
                            sender.put("set_scene", ["ct", args.dark_kelvin, args.brightness, smooth])
                            last_kelvin = args.dark_kelvin
                            last_sent_rgb = (r_avg, g_avg, b_avg)
                    
                    elif current_mode == 'white':
                        if last_mode != 'white' or abs(avg_kelvin - last_kelvin) > 100:
                            sender.put("set_scene", ["ct", int(avg_kelvin), args.brightness, smooth])
                            last_kelvin = avg_kelvin
                            last_sent_rgb = (r_avg, g_avg, b_avg)
                    
                    else:  # RGB
                        if last_mode != 'rgb' or dist > 15:
                            rgb_int = (r_avg << 16) | (g_avg << 8) | b_avg
                            sender.put("set_scene", ["color", rgb_int, args.brightness, smooth])
                            last_sent_rgb = (r_avg, g_avg, b_avg)
                    
                    last_mode = current_mode
                    last_rgb = (r_avg, g_avg, b_avg)

                except Exception:
                    pass  # sender thread handles reconnect

                # Check for sender errors
                if sender.error:
                    print(f"\nSender error: {sender.error}")
                    sender.error = None

                # 5. Throttle FPS
                elapsed = time.time() - start_time
                if elapsed < min_loop_time:
                    time.sleep(min_loop_time - elapsed)

                # Status Print
                mode_str = f" DARK ({args.dark_kelvin}K)" if current_mode == 'dark' else f" {current_mode.upper()}"
                print(f"\r  [{mode_str:9}] Lum: {avg_lum:.2f} RGB({r_avg:3d},{g_avg:3d},{b_avg:3d})  ", end="", flush=True)

    except KeyboardInterrupt:
        print("\nStopping...")
    finally:
        sender.stop()
        try: sender.sock.close()
        except: pass

if __name__ == "__main__":
    main()
