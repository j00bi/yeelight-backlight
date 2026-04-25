"""
Yeelight Monitor Backlight (Adaptive White + Lag Fix)
- Smart White: Matches screen color temperature (Warm/Cool) using White LEDs.
- Lag Fix: Detects scene changes and snaps instantly to prevent "stuck" colors.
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
    r, g, b = rgb
    rgb_int = (r << 16) | (g << 8) | b
    send_command(sock, "set_scene", ["color", rgb_int, brightness, smooth_ms])

def set_white_temp(sock, brightness, kelvin, smooth_ms):
    """
    Set Color Temperature (White Mode).
    Yeelight range is typically 2700K (Warm) to 6500K (Cool).
    """
    # Clamp kelvin to safe range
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

def capture_analysis(sct, regions, gamma, saturation_boost):
    all_pixels = []
    for region in regions:
        img = sct.grab(region)
        px = np.array(img, dtype=np.float32)[:, :, :3]
        flat = px.reshape(-1, 3)
        if len(flat) > 2000: flat = flat[:: len(flat) // 2000]
        all_pixels.append(flat)

    if not all_pixels: return (128, 128, 128, 0.5, 4000)

    combined = np.concatenate(all_pixels, axis=0) / 255.0

    # 1. Linear Average for Color
    linear = np.power(combined, gamma)
    avg_linear = linear.mean(axis=0)
    avg = np.power(np.clip(avg_linear, 0, 1), 1.0 / gamma)
    b, g, r = avg.tolist()

    # 2. Calculate Saturation
    max_c = max(r, g, b)
    min_c = min(r, g, b)
    luma = (max_c + min_c) / 2.0
    
    if max_c == 0:
        current_sat = 0
    else:
        current_sat = (max_c - min_c) / max_c

    # 3. Estimate Kelvin Temperature (For White Mode)
    # Approximation based on Red/Blue ratio.
    # High Red / Low Blue = Warm (Low K)
    # Low Red / High Blue = Cool (High K)
    k = 4000 # Default Neutral
    if max_c > 0.05: # Only calc if not black
        # Normalize R and B relative to Green to determine tint
        r_norm = r / (g + 0.01)
        b_norm = b / (g + 0.01)
        
        # Empirical mapping to Kelvin (2700 - 6500)
        # This formula skews Warm if Red is high, Cool if Blue is high
        kelvin_est = 4000 + (b_norm - r_norm) * 4000
        k = np.clip(kelvin_est, 2700, 6500)

    # 4. Apply Saturation Boost for RGB Mode
    norm_r, norm_g, norm_b = r, g, b
    if max_c > 0:
        norm_r, norm_g, norm_b = r/max_c, g/max_c, b/max_c

    grey = (norm_r + norm_g + norm_b) / 3.0
    norm_r = grey + (norm_r - grey) * saturation_boost
    norm_g = grey + (norm_g - grey) * saturation_boost
    norm_b = grey + (norm_b - grey) * saturation_boost

    fin_r = int(np.clip(norm_r, 0, 1) * 255)
    fin_g = int(np.clip(norm_g, 0, 1) * 255)
    fin_b = int(np.clip(norm_b, 0, 1) * 255)

    return (fin_r, fin_g, fin_b, current_sat, k)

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
    parser.add_argument("--smooth", type=int, default=50, help="Transition duration ms (Default 50)")
    parser.add_argument("--saturation", type=float, default=1.5, help="Saturation boost for RGB")
    parser.add_argument("--gamma", type=float, default=2.2)
    parser.add_argument("--fps", type=int, default=30, help="Target FPS limit (Prevents buffer lag)")
    
    args = parser.parse_args()
    if not args.ip: parser.error("--ip is required")

    # Resolve monitor
    with mss.mss() as _sct:
        monitor_idx = args.monitor if args.monitor >= 0 else len(_sct.monitors) - 1
        if monitor_idx == 0 or monitor_idx >= len(_sct.monitors): sys.exit(1)
        mon = _sct.monitors[monitor_idx]

    regions = build_regions(mon, args.edge, ["top", "bottom", "left", "right"])

    print(f"Connecting to {args.ip}...")
    try: sock = connect_yeelight(args.ip, args.port)
    except Exception as e: sys.exit(f"Failed: {e}")

    set_power(sock, on=True)
    time.sleep(0.1)

    last_rgb = None
    last_mode = None # 'rgb' or 'white'
    last_kelvin = 4000
    
    min_loop_time = 1.0 / args.fps
    
    print(f"Running. Adaptive White Enabled. Ctrl+C to stop.\n")

    try:
        with mss.mss() as sct:
            while True:
                start_time = time.time()

                # 1. Analyze Screen
                r, g, b, raw_sat, kelvin = capture_analysis(sct, regions, args.gamma, args.saturation)
                
                # 2. Determine Mode
                # Threshold 0.15: Low saturation = White/Grey. High = Color.
                if raw_sat < 0.15:
                    current_mode = 'white'
                else:
                    current_mode = 'rgb'

                # 3. Determine Smooth Time
                # LOGIC TO FIX "STUCK" LAG:
                # If the color changes DRASTICALLY (Scene Change), use 0ms smooth.
                # This prevents the light from trailing behind during alt-tabs or video closes.
                smooth_time = args.smooth
                
                # Calculate distance from last sent color
                dist = 0
                if last_rgb:
                    dist = color_distance((r,g,b), last_rgb)
                
                # If huge jump (Scene Change), force instant transition
                if dist > 150: 
                    smooth_time = 0

                # 4. Send Update
                try:
                    if current_mode == 'white':
                        # Only send if temp changed significantly or mode switched
                        if last_mode != 'white' or abs(kelvin - last_kelvin) > 100:
                            set_white_temp(sock, args.brightness, kelvin, smooth_time)
                            last_kelvin = kelvin
                            last_rgb = (r, g, b) # Update cache to prevent instant jump back
                    else:
                        # RGB Mode
                        if last_mode != 'rgb' or dist > 15:
                            set_rgb_color(sock, (r,g,b), args.brightness, smooth_time)
                            last_rgb = (r,g,b)
                    
                    last_mode = current_mode

                except (OSError, BrokenPipeError):
                    sock = ensure_connected(args.ip, args.port)

                # 5. Throttle FPS
                elapsed = time.time() - start_time
                if elapsed < min_loop_time:
                    time.sleep(min_loop_time - elapsed)

                # Status Print
                k_str = f"{int(kelvin)}K" if current_mode == 'white' else "   "
                print(f"\r  [{current_mode.upper():5}] RGB({r:3d},{g:3d},{b:3d}) Temp: {k_str} Dist:{int(dist):3d}  ", end="", flush=True)

    except KeyboardInterrupt:
        print("\nStopping...")
    finally:
        try: sock.close()
        except: pass

if __name__ == "__main__":
    main()