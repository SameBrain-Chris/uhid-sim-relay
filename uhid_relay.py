#!/usr/bin/env python3
"""
uhid-sim-relay: present a Linux input device to Wine/Proton games as a REAL
kernel HID joystick, via /dev/uhid.

Some sim-racing peripherals don't reach games cleanly through Wine/Proton:
  - Button-only devices (H-pattern shifters) have no axis, so some Wine winebus
    backends drop them entirely.
  - A uinput virtual joystick only reaches Wine through the SDL backend, which
    Proton uses only for *recognized game controllers*, and generic joysticks are
    dropped.
  - Posing as an Xbox pad reaches Wine as XInput, but then it's a gamepad, not a
    DirectInput axis/shifter device.

This tool reads a real device's evdev events and re-presents them as a brand-new
HID device created with /dev/uhid: a clean Joystick report descriptor with its
own /dev/hidrawN + /dev/input/{event,js}N nodes. Proton's HIDRAW backend (the
same path a Logitech G29 uses) reads it and builds a proper DirectInput joystick.

Behaviour is driven entirely by a JSON config (see configs/). The virtual device
identity is whatever you put in the config, and nothing here is tied to a machine.

  sudo python3 uhid_relay.py configs/your-device.json

Requires: python3, python-evdev, and root (/dev/uhid is root-only). Install the
udev rule (udev/) so the resulting nodes are readable by your user/group.

NOTE: while running, this GRABS the source device's evdev node (so games don't
see a duplicate), which hides the real device from other evdev readers. Run it
on-demand and stop it after, or set it to auto-start on plug-in (see the udev and
systemd files, and the README).
"""

import argparse
import glob
import json
import math
import os
import select
import signal
import struct
import sys
import time

try:
    import evdev
    from evdev import ecodes
except ImportError:
    sys.exit("python-evdev is required:  pip install evdev   (or apt install python3-evdev)")

# ---- uhid event type numbers (linux/uhid.h) --------------------------------
UHID_DESTROY          = 1
UHID_GET_REPORT       = 9
UHID_GET_REPORT_REPLY = 10
UHID_CREATE2          = 11
UHID_INPUT2           = 12


def build_descriptor(num_buttons, has_axis):
    """Joystick: dummy X/Y (so DInput reliably builds a joystick) + optional Z
    analog axis + N buttons. Report bytes: [X][Y]([Z])[button bytes...]."""
    d = [
        0x05, 0x01,        # Usage Page (Generic Desktop)
        0x09, 0x04,        # Usage (Joystick)
        0xA1, 0x01,        # Collection (Application)
        0x09, 0x01,        #   Usage (Pointer)
        0xA1, 0x00,        #   Collection (Physical)
        0x09, 0x30,        #     Usage (X)
        0x09, 0x31,        #     Usage (Y)
        0x15, 0x81,        #     Logical Minimum (-127)
        0x25, 0x7F,        #     Logical Maximum (127)
        0x75, 0x08,        #     Report Size (8)
        0x95, 0x02,        #     Report Count (2)
        0x81, 0x02,        #     Input (Data,Var,Abs)
        0xC0,              #   End Collection
    ]
    if has_axis:
        d += [
            0x09, 0x32,        # Usage (Z)
            0x15, 0x00,        # Logical Minimum (0)
            0x26, 0xFF, 0x00,  # Logical Maximum (255)
            0x75, 0x08,        # Report Size (8)
            0x95, 0x01,        # Report Count (1)
            0x81, 0x02,        # Input (Data,Var,Abs)
        ]
    if num_buttons > 0:
        d += [
            0x05, 0x09,            # Usage Page (Button)
            0x19, 0x01,            # Usage Minimum (Button 1)
            0x29, num_buttons,     # Usage Maximum (Button N)
            0x15, 0x00,            # Logical Minimum (0)
            0x25, 0x01,            # Logical Maximum (1)
            0x75, 0x01,            # Report Size (1)
            0x95, num_buttons,     # Report Count (N)
            0x81, 0x02,            # Input (Data,Var,Abs)
        ]
        pad = (8 - (num_buttons % 8)) % 8
        if pad:
            d += [
                0x75, 0x01,        # Report Size (1)
                0x95, pad,         # Report Count (pad)
                0x81, 0x03,        # Input (Const,Var,Abs) ; padding
            ]
    d += [0xC0]                    # End Collection
    return bytes(d)


def find_device(match):
    """match: {"name_contains": "..."} and/or {"vid": "0x..", "pid": "0x.."}."""
    name_sub = (match.get("name_contains") or "").upper()
    vid = int(match["vid"], 0) if "vid" in match else None
    pid = int(match["pid"], 0) if "pid" in match else None

    # by-id symlinks first (stable), then a scan
    candidates = sorted(glob.glob('/dev/input/by-id/*event*')) + evdev.list_devices()
    for path in candidates:
        try:
            d = evdev.InputDevice(path)
        except Exception:
            continue
        if vid is not None and pid is not None:
            if d.info.vendor == vid and d.info.product == pid:
                return path
        if name_sub and name_sub in (d.name or '').upper():
            return path
    return None


def uhid_create2(fd, name, vendor, product, version, rd):
    name_b = name.encode()[:127].ljust(128, b'\0')
    ev  = struct.pack('<I', UHID_CREATE2)
    ev += name_b + b'\0' * 64 + b'\0' * 64               # name, phys, uniq
    ev += struct.pack('<HHIIII', len(rd), 0x03, vendor, product, version, 0)
    ev += rd
    os.write(fd, ev)


def uhid_input2(fd, data):
    ev = struct.pack('<I', UHID_INPUT2) + struct.pack('<H', len(data)) + data
    ev += b'\0' * (4096 - len(data))
    os.write(fd, ev)


def uhid_get_report_reply(fd, rid, data):
    ev  = struct.pack('<I', UHID_GET_REPORT_REPLY)
    ev += struct.pack('<IHH', rid, 0, len(data)) + data
    ev += b'\0' * (4096 - len(data))
    os.write(fd, ev)


def main():
    ap = argparse.ArgumentParser(description="uhid sim-peripheral relay")
    ap.add_argument("config", help="path to a JSON device config (see configs/)")
    args = ap.parse_args()

    with open(args.config) as f:
        cfg = json.load(f)

    name    = cfg["name"]
    vendor  = int(str(cfg.get("vendor", "0x1209")), 0)
    product = int(str(cfg["product"]), 0)
    version = int(str(cfg.get("version", "0x0100")), 0)

    # source buttons -> HID button bits 0..n-1, in config order
    src_buttons = [getattr(ecodes, b) for b in cfg.get("buttons", [])]
    btn_bit = {code: i for i, code in enumerate(src_buttons)}

    axis_cfg = cfg.get("axis")               # {"code": "ABS_THROTTLE", ...} or None
    thr_cfg  = cfg.get("threshold_button")   # {"on_frac":.., "off_frac":..} or None
    has_axis = axis_cfg is not None
    src_axis = getattr(ecodes, axis_cfg["code"]) if has_axis else None

    # button count = real buttons + 1 synthetic threshold button (if configured)
    thr_index = len(src_buttons) if thr_cfg else None
    num_buttons = len(src_buttons) + (1 if thr_cfg else 0)
    num_btn_bytes = math.ceil(num_buttons / 8)

    rd = build_descriptor(num_buttons, has_axis)

    def report_bytes(axis_val, buttons):
        out = bytearray([0, 0])              # X, Y centered
        if has_axis:
            out.append(axis_val & 0xFF)
        for i in range(num_btn_bytes):
            out.append((buttons >> (8 * i)) & 0xFF)
        return bytes(out)

    # wait for the real device
    path, announced = None, False
    while path is None:
        path = find_device(cfg["match"])
        if path is None:
            if not announced:
                print(f"waiting for source device {cfg['match']} ..."); announced = True
            time.sleep(2)

    source = evdev.InputDevice(path)
    print(f"Reading from: {source.name}  ({path})")

    # axis range: prefer the device's own AbsInfo, fall back to config "max"
    axis_lo = axis_hi = 0
    if has_axis:
        try:
            ai = dict(source.capabilities().get(ecodes.EV_ABS, [])).get(src_axis)
            axis_lo, axis_hi = (ai.min, ai.max) if ai else (0, int(axis_cfg.get("max", 65535)))
        except Exception:
            axis_lo, axis_hi = 0, int(axis_cfg.get("max", 65535))
        if axis_hi <= axis_lo:
            axis_hi = axis_lo + 1

    uhid_fd = os.open('/dev/uhid', os.O_RDWR | os.O_CLOEXEC)
    uhid_create2(uhid_fd, name, vendor, product, version, rd)
    print(f"Created uhid device '{name}'  VID:PID {vendor:04x}:{product:04x}  "
          f"({num_buttons} buttons, axis={'yes' if has_axis else 'no'})")

    axis_val, buttons = 0, 0
    uhid_input2(uhid_fd, report_bytes(axis_val, buttons))

    grabbed = False
    try:
        source.grab(); grabbed = True
    except OSError as e:
        print(f"(could not grab source: {e})")

    def shutdown(*_):
        try:
            if grabbed:
                source.ungrab()
        except Exception:
            pass
        try:
            os.write(uhid_fd, struct.pack('<I', UHID_DESTROY))
        except Exception:
            pass
        os.close(uhid_fd); source.close()
        print("\nrelay stopped"); sys.exit(0)

    signal.signal(signal.SIGINT, shutdown)
    signal.signal(signal.SIGTERM, shutdown)
    print("Relaying. Ctrl+C to stop.")

    src_fd = source.fd
    while True:
        r, _, _ = select.select([uhid_fd, src_fd], [], [])
        if uhid_fd in r:
            try:
                buf = os.read(uhid_fd, 4380)
            except BlockingIOError:
                buf = b''
            if buf and struct.unpack('<I', buf[:4])[0] == UHID_GET_REPORT:
                rid = struct.unpack('<I', buf[4:8])[0]
                uhid_get_report_reply(uhid_fd, rid, report_bytes(axis_val, buttons))
        if src_fd in r:
            try:
                for event in source.read():
                    changed = False
                    if event.type == ecodes.EV_KEY and event.code in btn_bit:
                        bit = btn_bit[event.code]
                        buttons = (buttons | (1 << bit)) if event.value else (buttons & ~(1 << bit))
                        changed = True
                    elif has_axis and event.type == ecodes.EV_ABS and event.code == src_axis:
                        norm = (event.value - axis_lo) / (axis_hi - axis_lo)
                        norm = 0.0 if norm < 0 else 1.0 if norm > 1 else norm
                        axis_val = int(round(norm * 255))
                        if thr_cfg:
                            on, off = thr_cfg["on_frac"], thr_cfg["off_frac"]
                            pressed = bool(buttons & (1 << thr_index))
                            if not pressed and norm > on:
                                buttons |= (1 << thr_index)
                            elif pressed and norm < off:
                                buttons &= ~(1 << thr_index)
                        changed = True
                    if changed:
                        uhid_input2(uhid_fd, report_bytes(axis_val, buttons))
            except OSError:
                print("source disconnected"); shutdown()


if __name__ == '__main__':
    main()
