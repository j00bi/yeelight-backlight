"""
Yeelight Monitor Backlight (Final Optimized Version)
- Fixes Lag: Throttles FPS to prevent network backlog.
- Fixes Brightness: Uses White LEDs for white/grey screens.
"""

import argparse
import socket
import time
import json
import sys
import math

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
    try:
        sock.sendall(cmd.encode())
    except (BrokenPipeError, OSError):
        pass

def set_rgb_color(sock, rgb, brightness, smooth_ms):
    """Switches bulb to RGB mode."""
    r, g, b = rgb
    rgb_int = (r << 16) | (g << 8) | b
    send_command(sock, "set_scene", ["color", rgb_int, brightness, smooth_ms])

def set_white_mode(sock, brightness, temp=4000, smooth_ms=30):
    """
    Switches bulb to White/CT mode.
    Temp: 2700 (Warm) to 6500 (Cool). 4000 is neutral white.
    """
    send_command(sock, "set_scene", ["ct", temp, brightness, smooth_ms])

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
            print(f"\r[reconnected]  ", flush=True)
            return sock
        except (ConnectionRefusedError, socket.timeout, OSError):
            print(f"\r[reconnect attempt {attempt}/5...]  ", end="", flush=True)
            time.sleep(2 * attempt)
    print("\nCould not reconnect. Exiting.")
    sys.exit(1)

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

def capture_analysis(sct, regions, gamma, saturation):
    """
    Captures screen and returns color + saturation metrics.
    Returns: (r, g, b, avg_saturation)
    """
    all_pixels = []
    for region in regions:
        img = sct.grab(region)
        px = np.array(img, dtype=np.float32)[:, :, :3]
        flat = px.reshape(-1, 3)
        if len(flat) > 2000: flat = flat[:: len(flat) // 2000]
        all_pixels.append(flat)

    if not all_pixels: return (128, 128, 128, 0.5)

    combined = np.concatenate(all_pixels, axis=0) / 255.0

    # Linear average for Color
    linear = np.power(combined, gamma)
    avg_linear = linear.mean(axis=0)
    avg = np.power(np.clip(avg_linear, 0, 1), 1.0 / gamma)
    b, g, r = avg.tolist()

    # Calculate Saturation metric (0.0 = Grey, 1.0 = Vivid)
    # We calculate this in linear space to be accurate to human perception
    max_c = max(r, g, b)
    min_c = min(r, g, b)
    luma = (max_c + min_c) / 2.0
    
    # Saturation approximation
    if max_c == 0:
        sat = 0
    else:
        sat = (max_c - min_c) / max_c

    # Normalize RGB
    if max_c > 0:
        r, g, b = r / max_c, g / max_c, b / max_c

    # Apply saturation boost
    grey = (r + g + b) / 3.0
    r = grey + (r - grey) * saturation
    g = grey + (g - grey) * saturation
    b = grey + (b - grey) * saturation

    r = int(np.clip(r, 0, 1) * 255)
    g = int(np.clip(g, 0, 1) * 255)
    b = int(np.clip(b, 0, 1) * 255)

    return (r, g, b, sat)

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
    parser.add_argument("--smooth", type=int, default=30, help="Transition duration ms (Low = Snappier)")
    parser.add_argument("--saturation", type=float, default=1.5, help="Saturation boost")
    parser.add_argument("--gamma", type=float, default=2.2)
    parser.add_argument("--whitemode", action="store_true", help="Enable switching to White LEDs for grey screens")
    # Lag Fix: Target FPS
    parser.add_argument("--fps", type=int, default=30, help="Target FPS (Limit this to prevent lag)")
    
    args = parser.parse_args()

    if not args.ip: parser.error("--ip is required")

    # Resolve monitor
    with mss.mss() as _sct:
        monitor_idx = args.monitor if args.monitor >= 0 else len(_sct.monitors) - 1
        if monitor_idx == 0 or monitor_idx >= len(_sct.monitors): sys.exit(1)
        mon = _sct.monitors[monitor_idx]

    edges = ["top", "bottom", "left", "right"]
    regions = build_regions(mon, args.edge, edges)

    print(f"Connecting to {args.ip}...")
    try: sock = connect_yeelight(args.ip, args.port)
    except Exception as e: sys.exit(f"Failed: {e}")

    set_power(sock, on=True)
    time.sleep(0.1)

    last_rgb = None
    last_mode = None # 'rgb' or 'white'
    
    # LAG FIX: Calculate minimum loop time
    min_loop_time = 1.0 / args.fps
    
    print(f"Running at {args.fps} FPS. White Mode Boost: {'ON' if args.whitemode else 'OFF'}. Ctrl+C to stop.\n")

    try:
        with mss.mss() as sct:
            while True:
                start_time = time.time()

                # 1. Analyze Screen
                r, g, b, raw_sat = capture_analysis(sct, regions, args.gamma, args.saturation)
                
                # 2. Decide Mode
                # If raw saturation is low (grey/white) and whitemode is enabled, use White LED
                # Threshold 0.1 means "if it's mostly greyish"
                if args.whitemode and raw_sat < 0.1:
                    current_mode = 'white'
                else:
                    current_mode = 'rgb'

                # 3. Send Update
                try:
                    # Switch Logic
                    if current_mode == 'white':
                        if last_mode != 'white':
                            # Switching to White (Use Neutral White 4000K, or Warm 3200K)
                            set_white_mode(sock, args.brightness, 4000, args.smooth)
                            last_rgb = None # Reset RGB cache
                    else:
                        # RGB Mode
                        # Only send if color changed significantly
                        if last_rgb is None or last_mode != 'rgb' or color_distance((r,g,b), last_rgb) > 15:
                            set_rgb_color(sock, (r,g,b), args.brightness, args.smooth)
                            last_rgb = (r,g,b)
                    
                    last_mode = current_mode

                except (OSError, BrokenPipeError):
                    sock = ensure_connected(args.ip, args.port)

                # 4. FPS Throttle (Lag Fix)
                elapsed = time.time() - start_time
                if elapsed < min_loop_time:
                    time.sleep(min_loop_time - elapsed)

                # Status Print
                mode_str = "WHITE" if current_mode == 'white' else "RGB  "
                print(f"\r  [{mode_str}] RGB({r:3d},{g:3d},{b:3d}) Sat: {raw_sat:.2f}  ", end="", flush=True)

    except KeyboardInterrupt:
        print("\nStopping...")
    finally:
        try: sock.close()
        except: pass

if __name__ == "__main__":
    main()