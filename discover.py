"""
Yeelight LAN Discovery
Run once to find your bulb(s) on the network.
Sends SSDP-like multicast search and prints responses.
"""

import socket
import struct

MULTICAST_ADDR = "239.255.255.250"
MULTICAST_PORT = 1982
SEARCH_MSG = (
    "M-SEARCH * HTTP/1.1\r\n"
    "HOST: 239.255.255.250:1982\r\n"
    "MAN: \"ssdp:discover\"\r\n"
    "ST: wifi_bulb\r\n"
    "\r\n"
)


def discover_bulbs(timeout=3):
    """Send multicast search and collect responses."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.settimeout(timeout)

    # Send search
    sock.sendto(SEARCH_MSG.encode(), (MULTICAST_ADDR, MULTICAST_PORT))
    print(f"Searching for Yeelight bulbs (timeout {timeout}s)...\n")

    bulbs = []
    try:
        while True:
            data, addr = sock.recvfrom(4096)
            info = parse_response(data.decode())
            info["ip"] = addr[0]
            bulbs.append(info)
            print(f"Found: {info.get('model', '?')} at {info.get('location', addr)}")
            print(f"  ID:      {info.get('id', '?')}")
            print(f"  FW:      {info.get('fw_ver', '?')}")
            print(f"  Support: {info.get('support', '?')}")
            print(f"  Power:   {info.get('power', '?')}")
            print(f"  Bright:  {info.get('bright', '?')}")
            print(f"  Name:    {info.get('name', '?')}")
            print()
    except socket.timeout:
        pass
    finally:
        sock.close()

    if not bulbs:
        print("No bulbs found. Make sure your laptop and bulb are on the same WiFi network.")
    else:
        print(f"Found {len(bulbs)} bulb(s). Use the IP and port from 'location' in your backlight config.")

    return bulbs


def parse_response(raw):
    """Parse Yeelight discovery response headers into a dict."""
    info = {}
    for line in raw.split("\r\n"):
        if ":" in line:
            key, _, value = line.partition(":")
            info[key.strip().lower()] = value.strip()
    return info


if __name__ == "__main__":
    discover_bulbs()
