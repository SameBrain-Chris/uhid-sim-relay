# uhid-sim-relay

Present a Linux input device to Wine/Proton games as a **real kernel HID
joystick**, using `/dev/uhid`.

Some sim-racing peripherals don't reach games cleanly through Wine/Proton:

- **Button-only devices** (H-pattern shifters) have no axis, and some Wine
  `winebus` backends drop axis-less devices entirely.
- A **uinput** virtual joystick only reaches Wine through the **SDL** backend,
  which Proton uses only for *recognized game controllers* — generic joysticks
  get dropped.
- Posing as an **Xbox pad** reaches Wine as **XInput**, but then it's a gamepad,
  not a DirectInput axis/shifter device.

`uhid-sim-relay` reads a real device's evdev events and re-presents them as a
brand-new HID device created via `/dev/uhid`, with a clean Joystick report
descriptor and its own `/dev/hidrawN` + `/dev/input/{event,js}N` nodes. Proton's
**HIDRAW backend** — the same path a Logitech G29 uses — reads it and builds a
proper DirectInput joystick.

| Approach | What Wine sees | Backends that see it |
|---|---|---|
| uinput virtual joystick | evdev/js only, no hidraw | SDL only (Proton drops generic joysticks) |
| Xbox-pad pose | XInput "Controller" | Wine, but only as a gamepad |
| **uhid (this tool)** | **real HID joystick** | **HIDRAW (Proton), SDL/evdev, DirectInput** |

Because the virtual device carries axes, no backend drops it — which is the whole
problem with raw button-only shifters.

## Requirements

- Linux with the `uhid` module (standard in mainline kernels)
- `python3` and [`python-evdev`](https://python-evdev.readthedocs.io)
  (`pip install evdev`, or `apt install python3-evdev`)
- **root** to open `/dev/uhid`
- Your user in the `input` group (so games can read the resulting nodes via the
  udev rule below)

## Install

```bash
git clone https://github.com/<you>/uhid-sim-relay.git
cd uhid-sim-relay

# 1) udev rule: grant the virtual device's nodes to the `input` group.
#    Edit udev/99-uhid-relay.rules first if you use different vendor:product IDs.
sudo cp udev/99-uhid-relay.rules /etc/udev/rules.d/
sudo udevadm control --reload-rules
```

## Usage

Run on-demand, as root, pointing at a config:

```bash
sudo python3 uhid_relay.py configs/simsonn-shifter.json
# or
sudo python3 uhid_relay.py configs/figotech-handbrake.json
```

Then launch your game and bind gears/axes to the virtual device. Stop the relay
(`Ctrl+C`) when you're done.

> **On-demand only.** While running, the relay **grabs** the source device's
> evdev node so games don't see a duplicate. That hides the real device from
> everything else — so don't leave it running, and don't enable it at boot.

### Optional: run it as a service

A templated systemd **system** service is included (it must be a system service —
`/dev/uhid` is root-only):

```bash
sudo cp systemd/uhid-relay@.service /etc/systemd/system/   # edit the install path inside first
sudo systemctl daemon-reload
sudo systemctl start uhid-relay@figotech-handbrake          # instance = config basename
sudo systemctl stop  uhid-relay@figotech-handbrake
```

Leave it **disabled** (don't `enable` it) — start/stop per game.

## Config format

```jsonc
{
  "name":    "SIMSONN HS Pro Shifter",   // shown in-game
  "vendor":  "0x1209",                   // synthetic VID (default 0x1209 = pid.codes)
  "product": "0x5348",                   // synthetic PID — pick a unique one per device
  "version": "0x0100",

  // how to find the real source device (either or both):
  "match": { "name_contains": "SIMSONN" },
  // "match": { "vid": "0x8086", "pid": "0x0a01" },

  // button-only devices (e.g. shifters): evdev codes -> HID buttons 1..N in order
  "buttons": ["BTN_TRIGGER", "BTN_THUMB", "..."],

  // analog devices (e.g. handbrake/pedal): one evdev axis -> HID Z axis (0-255).
  // The device's own range is auto-detected; "max" is only a fallback.
  "axis": { "code": "ABS_THROTTLE", "max": 65535 },

  // optional: derive a digital button from the axis via hysteresis, for games
  // that can't bind an axis as on/off (e.g. Richard Burns Rally).
  "threshold_button": { "on_frac": 0.30, "off_frac": 0.20 }
}
```

Button and axis names are [Linux `evdev` event codes](https://www.kernel.org/doc/html/latest/input/event-codes.html).
To discover what your device emits:

```bash
python3 -c "import evdev; [print(p, evdev.InputDevice(p).name) for p in evdev.list_devices()]"
sudo evtest   # pick the device, watch which BTN_*/ABS_* fire
```

## Caveats

- **Pick a unique `product` (PID) per device**, and add a matching pair of lines
  to the udev rule. The default `vendor` is `0x1209` (the [pid.codes](https://pid.codes)
  open prototype VID) — fine for local use; don't ship hardware with it.
- **Per-game recognition varies.** Most sim titles will see the virtual device as
  a generic joystick you can bind manually. Some games only expose devices that
  are in their own controller database — e.g. **DiRT Rally 2.0** uses
  `device_defines.xml`, so a device with an unknown VID/PID may not appear in the
  bind list until it's registered there (or until you reuse a VID/PID the game
  already knows). See that game's controller config docs.
- The relay grabs the **evdev** node only, not the source's `hidraw` node. If a
  game reads the *real* device directly via hidraw, it may see both — run the
  relay only for games that actually need it.

## License

MIT — see [LICENSE](LICENSE).
