"""
Yeelight Monitor Backlight (Optimized)
Captures screen edges and sets Yeelight bulb color to match.

Requirements:
    pip install mss numpy

Usage:
    python backlight.py --ip 192.168.1.239
"""

import argparse
import socket
import time
import json
import sys

import mss
import numpy as np

# ---------------------------------------------------------------------------
# Yeelight comms (Optimized for speed)
# ---------------------------------------------------------------------------

def connect_yeelight(ip, port, timeout=5):
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    # Disable Nagle's algorithm for faster small packet delivery
    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    sock.connect((ip, port))
    return sock


def send_command(sock, method, params, cmd_id=1):
    """
    Sends JSON command. 
    OPTIMIZATION: Does NOT wait for response (Fire and Forget) to increase FPS.
    """
    cmd = json.dumps({"id": cmd_id, "method": method, "params": params}) + "\r\n"
    try:
        sock.sendall(cmd.encode())
    except (BrokenPipeError, OSError):
        # Caller will handle reconnection if this fails
        pass
    return None


def set_color(sock, rgb, brightness, smooth_ms, cmd_id):
    """Use set_scene to set RGB color + brightness independently."""
    r, g, b = rgb
    rgb_int = (r << 16) | (g << 8) | b
    # set_scene params: ["color", rgb_int, brightness, duration_ms]
    return send_command(sock, "set_scene", ["color", rgb_int, brightness, smooth_ms], cmd_id)


def set_power(sock, on=True, smooth_ms=500):
    state = "on" if on else "off"
    return send_command(sock, "set_power", [state, "smooth", smooth_ms], cmd_id=999)


def ensure_connected(ip, port, existing_sock=None):
    """Return a live socket, reconnecting if needed."""
    if existing_sock is not None:
        try:
            # Check if socket is writable (simple liveness check)
            existing_sock.sendall(b"")
            return existing_sock
        except OSError:
            try:
                existing_sock.close()
            except OSError:
                pass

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
# Screen capture
# ---------------------------------------------------------------------------

def build_regions(mon, edge_width, edges):
    ox = mon["left"]
    oy = mon["top"]
    w  = mon["width"]
    h  = mon["height"]
    regions = []

    if "top" in edges:
        regions.append({"left": ox, "top": oy, "width": w, "height": edge_width})
    if "bottom" in edges:
        regions.append({"left": ox, "top": oy + h - edge_width, "width": w, "height": edge_width})
    if "left" in edges:
        regions.append({"left": ox, "top": oy + edge_width, "width": edge_width, "height": h - 2 * edge_width})
    if "right" in edges:
        regions.append({"left": ox + w - edge_width, "top": oy + edge_width, "width": edge_width, "height": h - 2 * edge_width})

    return regions


def capture_edge_color(sct, regions, gamma, saturation):
    """
    Grab pre-built regions, average in linear light.
    """
    all_pixels = []
    for region in regions:
        img = sct.grab(region)
        # Optimization: Use np.array directly on BGRA data
        px = np.array(img, dtype=np.float32)[:, :, :3] 
        
        # Downsample for speed
        flat = px.reshape(-1, 3)
        if len(flat) > 2000: # Reduced sample count for speed
            flat = flat[:: len(flat) // 2000]
        all_pixels.append(flat)

    if not all_pixels:
        return (128, 128, 128)

    combined = np.concatenate(all_pixels, axis=0) / 255.0

    # Gamma decode
    linear = np.power(combined, gamma)
    avg_linear = linear.mean(axis=0) # BGR

    # Gamma re-encode
    avg = np.power(np.clip(avg_linear, 0, 1), 1.0 / gamma)
    b, g, r = avg.tolist()

    # Normalise (Max Brightness Logic)
    # This ensures if the screen is pure Red, the Red LED is at 100%
    max_ch = max(r, g, b)
    if max_ch > 0:
        r, g, b = r / max_ch, g / max_ch, b / max_ch

    # Saturation boost
    grey = (r + g + b) / 3.0
    r = grey + (r - grey) * saturation
    g = grey + (g - grey) * saturation
    b = grey + (b - grey) * saturation

    r = int(np.clip(r, 0, 1) * 255)
    g = int(np.clip(g, 0, 1) * 255)
    b = int(np.clip(b, 0, 1) * 255)

    if r == 0 and g == 0 and b == 0:
        return (1, 1, 1)

    return (r, g, b)


def color_distance(c1, c2):
    return sum((a - b) ** 2 for a, b in zip(c1, c2)) ** 0.5


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description="Yeelight Monitor Backlight")
    parser.add_argument("--ip",           default=None,  help="Yeelight bulb IP address")
    parser.add_argument("--port",         type=int,   default=55443,  help="TCP port")
    parser.add_argument("--monitor",      type=int,   default=-1,     help="Monitor index (-1 = last)")
    # Changed defaults for speed:
    parser.add_argument("--edge",         type=int,   default=80,     help="Edge strip width px")
    parser.add_argument("--interval",     type=float, default=0.01,   help="Update interval s (Default 0.01 ~ 100fps cap)")
    parser.add_argument("--threshold",    type=float, default=15.0,   help="Min color distance to trigger update")
    parser.add_argument("--brightness",   type=int,   default=100,    help="Brightness 1-100 (default: 100)")
    parser.add_argument("--smooth",       type=int,   default=30,     help="Transition ms (Default: 30 for fast response)")
    parser.add_argument("--saturation",   type=float, default=1.5,    help="Saturation multiplier")
    parser.add_argument("--gamma",        type=float, default=2.2,    help="Gamma")
    parser.add_argument("--top",    action="store_true")
    parser.add_argument("--bottom", action="store_true")
    parser.add_argument("--left",   action="store_true")
    parser.add_argument("--right",  action="store_true")
    parser.add_argument("--list-monitors", action="store_true")
    args = parser.parse_args()

    if args.list_monitors:
        with mss.mss() as sct:
            print(f"  Index 0  — combined virtual screen")
            for i, m in enumerate(sct.monitors[1:], start=1):
                print(f"  Index {i}  — {m['width']}×{m['height']}")
        return

    if not args.ip:
        parser.error("--ip is required")

    # Resolve monitor
    with mss.mss() as _sct:
        n_monitors = len(_sct.monitors) - 1
    monitor_idx = args.monitor if args.monitor >= 0 else len(mss.mss().monitors) - 1
    if monitor_idx == 0 or monitor_idx >= len(mss.mss().monitors):
        print(f"Monitor index {monitor_idx} out of range.")
        sys.exit(1)

    edges = []
    if args.top or args.bottom or args.left or args.right:
        if args.top:    edges.append("top")
        if args.bottom: edges.append("bottom")
        if args.left:   edges.append("left")
        if args.right:  edges.append("right")
    else:
        edges = ["top", "bottom", "left", "right"]

    with mss.mss() as _sct:
        mon = _sct.monitors[monitor_idx]
    
    print(f"Target: {args.ip} | Brightness: {args.brightness}% | Smooth: {args.smooth}ms")
    print("NOTE: If brightness is still low, you are hitting the hardware limit of the RGB LEDs (RGB mode is dimmer than White mode).")

    # Connect
    try:
        sock = connect_yeelight(args.ip, args.port)
    except Exception as e:
        print(f"Failed to connect: {e}")
        sys.exit(1)

    set_power(sock, on=True)
    time.sleep(0.1)
    
    regions = build_regions(mon, args.edge, edges)
    last_color = None
    cmd_id = 0
    frames = 0
    last_fps_time = time.time()

    print("Running... Ctrl+C to stop.\n")

    try:
        with mss.mss() as sct:
            while True:
                t0 = time.time()

                rgb = capture_edge_color(sct, regions, args.gamma, args.saturation)

                # Optimization: Only send if color changed enough
                if last_color is None or color_distance(rgb, last_color) > args.threshold:
                    cmd_id = (cmd_id + 1) % 900
                    try:
                        set_color(sock, rgb, args.brightness, args.smooth, cmd_id)
                    except (OSError, BrokenPipeError):
                        sock = ensure_connected(args.ip, args.port)
                        set_color(sock, rgb, args.brightness, args.smooth, cmd_id)
                    
                    last_color = rgb
                    # Removed print to increase speed, uncomment if debugging
                    # print(f"\r  RGB{rgb}  ", end="", flush=True)

                frames += 1
                # FPS Counter
                elapsed_fps = time.time() - last_fps_time
                if elapsed_fps >= 2:
                    fps = frames / elapsed_fps
                    print(f"\r  FPS: {fps:.0f} | RGB{last_color or (0,0,0)}    ", end="", flush=True)
                    frames = 0
                    last_fps_time = time.time()

                # Loop limiter
                sleep_time = args.interval - (time.time() - t0)
                if sleep_time > 0:
                    time.sleep(sleep_time)

    except KeyboardInterrupt:
        print("\nStopping...")
    finally:
        try:
            set_power(sock, on=False, smooth_ms=500)
            sock.close()
        except:
            pass
        print("Done.")

if __name__ == "__main__":
    main()