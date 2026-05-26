# uhid-sim-relay

*Make sim racing peripherals like an H-pattern shifter or a handbrake work on
Linux under Steam Proton and Wine, by presenting them to games as a standard HID
joystick through `/dev/uhid`. Tested with a SIMSONN HS Pro shifter and a FigoTech
handbrake in DiRT Rally 2.0 and Richard Burns Rally (RallySimFans / RSF).*

I run a few sim racing peripherals on Linux that Wine and Proton don't handle
well. This is the workaround I settled on: a small relay that takes a real input
device and re-presents it to games as a brand new kernel HID joystick, using
`/dev/uhid`.

## The problem

Two of my devices wouldn't show up properly in Wine/Proton games.

My H-pattern shifter (a SIMSONN HS Pro) reports as buttons only, with no axis.
Several of Wine's winebus backends drop any device that has no axis, so the
shifter simply wasn't there. My handbrake (a FigoTech) is a single analog axis,
and its firmware declares the USB interface as a boot keyboard, so it never got
tagged as a joystick and games ignored it too.

I tried the two obvious workarounds and neither was good enough:

- A uinput virtual joystick only reaches Wine through the SDL backend. Proton
  only uses SDL for devices it already recognizes as game controllers, so a
  generic virtual joystick gets dropped.
- Posing as an Xbox 360 pad does reach Wine, but only as an XInput controller.
  That is fine for a trigger axis, but it is a gamepad, not a DirectInput
  joystick, so I can't use it as an H-pattern shifter.

There was also a per-game catch I hit with DiRT Rally 2.0. DR2 only binds a
DirectInput device if it both enumerates the device and has the device's product
GUID listed in `input/devices/device_defines.xml`. So even after the device was
present, DR2 ignored it until I registered the GUID. There is a section on that
below.

## The solution

`uhid` lets you create a brand new HID device from userspace. The relay reads the
real device's evdev events and feeds them into a fresh `/dev/uhid` device that
has a clean joystick report descriptor. That virtual device gets its own
`/dev/hidrawN` node plus its own `/dev/input/event*` and `js*` nodes, exactly
like a real USB joystick would.

The key part is that it is a real kernel HID device with axes, so Proton's HIDRAW
backend reads it and builds a proper DirectInput joystick. That is the same path
a Logitech G29 uses, and it works everywhere the G29 does. The button-only and
odd-axis problems go away because the virtual device looks completely normal to
the game.

| Approach | What the game sees | Which backends pick it up |
|---|---|---|
| uinput virtual joystick | evdev/js only, no hidraw | SDL only, and Proton drops generic joysticks |
| Xbox pad pose | an XInput controller | Wine, but only as a gamepad |
| uhid (this tool) | a real HID joystick | HIDRAW (Proton), SDL, and DirectInput |

Behavior is driven by a JSON config, so the same script handles the shifter (10
buttons), the handbrake (one axis plus a threshold button), or anything else you
point it at. Nothing in the script is tied to my machine. It finds the source
device by name or USB id, and the virtual device's identity is made up (I use the
pid.codes prototype vendor id).

## What I have tested it on

My machine is Pop!_OS 24.04 (kernel 6.18.7, Wayland with the COSMIC desktop, AMD
780M / RADV), running python-evdev 1.7.0. The devices are a SIMSONN HS Pro
shifter, a FigoTech ANNX handbrake, and a Logitech G29 wheel.

Games where I have confirmed the shifter and handbrake both bind and work:

- DiRT Rally 2.0 (Steam, Proton 11.0-100). This one needs the virtual device
  GUIDs added to device_defines.xml, see the note further down.
- Richard Burns Rally via RallySimFans, under system wine 9.0 (the Ubuntu 9.0
  repack), with the RBR Controls plugin 5.3.4.0. Bind the shifter by name in the
  RBR Controls plugin, and bind the handbrake to the axis with RBR's
  invert-handbrake-axis option turned on (the axis works fine, it just reads
  inverted).
- Forza Horizon 5 (Steam, Proton 11.0-100). The H-pattern gears bind as buttons,
  and it reads the handbrake as an analog axis directly, so no threshold button is
  needed here.

Other games and other hardware should behave the same way, since the virtual
device is just a standard HID joystick, but those are what I have actually run.

## Requirements

- Linux with the `uhid` module (standard in mainline kernels)
- `python3` and [`python-evdev`](https://python-evdev.readthedocs.io)
  (`pip install evdev`, or `apt install python3-evdev`)
- root, because `/dev/uhid` is root only
- your user in the `input` group, so games can read the resulting nodes through
  the udev rule below

## Install

```bash
git clone https://github.com/SameBrain-Chris/uhid-sim-relay.git
cd uhid-sim-relay

# Grant the virtual device's nodes to the `input` group. Edit the IDs in
# udev/99-uhid-relay.rules first if you use different vendor:product values.
sudo cp udev/99-uhid-relay.rules /etc/udev/rules.d/
sudo udevadm control --reload-rules
```

## Usage

Run it as root, pointing at a config:

```bash
sudo python3 uhid_relay.py configs/simsonn-shifter.json
# or
sudo python3 uhid_relay.py configs/figotech-handbrake.json
```

Then start your game and bind gears or axes to the virtual device. Stop the relay
with Ctrl+C when you are done.

One thing to know: while it runs, the relay grabs the source device's evdev node
so games don't see a duplicate. That hides the real device from other evdev
readers (the device's own hidraw config interface is untouched, so a vendor
config app still works). If you run it on demand, stop it when you are done.

## Auto-start on plug-in (how I actually run it)

I don't want to start the relay by hand every time, so I let udev and systemd
bring it up when the device is plugged in, and at boot. The relay self-exits when
the device is unplugged, so the service just goes idle until the next plug-in.

```bash
# 1. install the templated system service (it must be a system service, not
#    --user, because /dev/uhid is root only). Edit the install path inside first.
sudo cp systemd/uhid-relay@.service /etc/systemd/system/
sudo systemctl daemon-reload

# 2. install the auto-start udev rule (edit the IDs and @instance names for your
#    own devices first). It matches the REAL device and pulls in the service.
sudo cp udev/75-uhid-autostart.rules.example /etc/udev/rules.d/75-uhid-autostart.rules
sudo udevadm control --reload-rules
```

The instance name after the `@` is the config file basename, for example
`uhid-relay@figotech-handbrake` runs `configs/figotech-handbrake.json`.

Leave the service disabled (do not `enable` it). The udev rule is what starts it,
both on hotplug and at boot.

Trade-off to be aware of: with auto-start on, the relay always grabs the real
device when it is plugged, so the uhid device becomes the one the games use. If
you also rely on a different relay for one game (for example an Xbox-pad relay for
a title that wants XInput), the two cannot run at once, since both grab the same
real device. Stop the uhid service first in that case.

## Config format

```jsonc
{
  "name":    "SIMSONN HS Pro Shifter",   // shown in-game
  "vendor":  "0x1209",                   // synthetic vendor id (default 0x1209 = pid.codes)
  "product": "0x5348",                   // synthetic product id, pick a unique one per device
  "version": "0x0100",

  // how to find the real source device (either or both):
  "match": { "name_contains": "SIMSONN" },
  // "match": { "vid": "0x8086", "pid": "0x0a01" },

  // button-only devices like shifters: evdev codes mapped to HID buttons 1..N in order
  "buttons": ["BTN_TRIGGER", "BTN_THUMB", "..."],

  // analog devices like a handbrake or pedal: one evdev axis mapped to HID Z (0..255).
  // The device's own range is auto-detected, so "max" is only a fallback.
  "axis": { "code": "ABS_THROTTLE", "max": 65535 },

  // optional: derive a digital button from the axis with a hysteresis threshold,
  // a fallback for the rare game that cannot bind an analog axis as on/off. Every
  // game I have tested reads the axis fine, including RBR with its invert option on.
  "threshold_button": { "on_frac": 0.30, "off_frac": 0.20 }
}
```

Button and axis names are
[Linux evdev event codes](https://www.kernel.org/doc/html/latest/input/event-codes.html).
To see what your device emits:

```bash
python3 -c "import evdev; [print(p, evdev.InputDevice(p).name) for p in evdev.list_devices()]"
sudo evtest   # pick the device, watch which BTN_* / ABS_* fire
```

## The DiRT Rally 2.0 note

DR2 keeps a controller whitelist in
`.../DiRT Rally 2.0/input/devices/device_defines.xml`. A DirectInput device only
appears in the bind list if its product GUID is in that file. The GUID is built
from the vendor and product id, so for my handbrake's virtual id `1209:4842` the
entry is:

```xml
<device id="{48421209-0000-0000-0000-504944564944}" name="my_handbrake" priority="100" type="handbrake" />
```

The first block of the GUID is the product id and vendor id swapped into a single
value (product high, vendor low), and the trailing `504944564944` is the ASCII for
`PIDVID`. Add a line like that for each virtual device, then the device shows up.

## Caveats

- Pick a unique product id per device and add a matching pair of lines to the
  udev rule. The default vendor id is `0x1209`, the pid.codes prototype id, which
  is fine for local use. Do not ship hardware with it.
- Recognition varies per game. Most sim titles see the virtual device as a
  generic joystick you can bind by hand. Some, like DR2, only expose devices that
  are in their own controller database (see the section above).
- The relay grabs the evdev node only, not the source's hidraw node. If a game
  reads the real device directly through hidraw, it may see both, so run the
  relay only for the devices and games that need it.

## If you found this by searching

I wrote this up because I could not find a clear answer when I was setting up my
own rig, so here are the kinds of things I was searching for, in case they help
the next Linux convert:

SIMSONN HS Pro shifter on Linux, H-pattern shifter not detected in Proton, sim
racing shifter shows up as buttons only with no axis, sequential shifter not
recognized, FigoTech ANNX handbrake not working on Linux, handbrake axis not
recognized in Proton, DiRT Rally 2.0 shifter or handbrake missing from the bind
list on Linux, DR2 device_defines.xml on Linux, Richard Burns Rally RSF shifter
and handbrake under Wine, Assetto Corsa and Assetto Corsa Competizione and
Assetto Corsa EVO sim peripherals on Linux, Wine winebus dropping axis-less
devices, uinput versus uhid virtual joystick, how to create a virtual HID
joystick on Linux, mapping one input device to another for Wine, sim racing on
Steam Proton on Pop!_OS, Ubuntu, Bazzite, SteamOS, or Arch.

Short version: if a wheel, pedals, shifter, or handbrake works in Linux but a
game under Proton or Wine refuses to see it, turning it into a real HID joystick
with uhid is often the fix.

## License

MIT, see [LICENSE](LICENSE).
