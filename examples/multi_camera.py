#!/usr/bin/env python3
"""
Drive several HC-X2 / HC-X20 bodies at once.

The official HC ROP app can list up to 8 cameras but only controls one at a
time (switching takes seconds). Because each HCROPClient is independent, you can
issue a command to every body in the same instant - which is the whole point for
multi-camera live production and matched color grading.

Usage:
    python3 multi_camera.py
Edit the CAMERAS list below with your own IPs and HC-ROP USER ACCOUNT creds.
"""

import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from hcrop_client import HCROPClient  # noqa: E402

# (ip, username, password) - your HC-ROP USER ACCOUNT on each camera
CAMERAS = [
    ("192.168.1.51", "your_user", "your_password"),
    ("192.168.1.52", "your_user", "your_password"),
    ("192.168.1.53", "your_user", "your_password"),
    ("192.168.1.54", "your_user", "your_password"),
]

# per-camera color offset (relative to a reference camera)
GRADES = [
    {"r": 0,   "b": 0},
    {"r": 20,  "b": -10},
    {"r": -5,  "b": 15},
    {"r": 10,  "b": -20},
]


def main():
    clients = [HCROPClient(ip, user, pw) for (ip, user, pw) in CAMERAS]

    for c in clients:
        try:
            c.connect()
            print(f"connected {c.ip}  {c.device_info.get('model')}  sid={c.session_id}")
        except Exception as e:
            print(f"FAILED {c.ip}: {e}")

    # apply a matched color grade to every camera
    for c, g in zip(clients, GRADES):
        if not c.is_connected():
            continue
        c.set_red_gain(g["r"])
        c.set_blue_gain(g["b"])
        print(f"{c.ip}  RGain={g['r']}  BGain={g['b']}")

    # synchronized record start/stop across all bodies
    for c in clients:
        if c.is_connected():
            c.rec_toggle()

    for c in clients:
        try:
            c.disconnect()
        except Exception:
            pass


if __name__ == "__main__":
    main()
