# Installation Guide

How to turn a bare machine into a working photo booth, and how to do it again
for the next one without remembering any of this.

## What this runs on

Any Debian-based Linux. A Raspberry Pi 5 (8 GB) on Raspberry Pi OS is the
reference build, but a Pi 4 or a small x86 machine with an SSD works too: the
installer decides what to do from what the host can actually do, not from which
board it is. On a machine with no firmware config file, the device-tree steps
(Pi camera, SPI, HDMI timings) are skipped and everything else - printer,
autostart - is installed normally.

What varies per booth is described in `setup/booth.conf`, so the same repository
builds a DSLR booth with a printer and a webcam booth without one.

## Building a booth

Flash Raspberry Pi OS (or install Debian), get the machine on the network, then:

```bash
git clone https://github.com/lou270/photobooth-simple.git
cd photobooth-simple
./install.sh
```

The installer asks what hardware this booth has, installs accordingly, and saves
your answers to `setup/booth.conf`. Run again, it shows those answers and asks
whether to reuse them or answer again. Then check it:

```bash
./setup/doctor.sh
```

### The second booth, and every one after

`setup/booth.conf` is the whole interview, written down. Copy it to the next
machine and there are no questions left to answer:

```bash
./install.sh --profile setup/booth.conf --yes
```

Start from `setup/booth.conf.example` to write one by hand; every value is
documented there.

### Seeing what it would do first

```bash
./install.sh --profile setup/booth.conf --dry-run
```

Prints every command and the full content of every file it would write, and
changes nothing.

### Re-running it

The installer is idempotent. Host files are written either as a delimited block:

```
# >>> photobooth:led-spi >>>
[all]
dtparam=spi=on
# <<< photobooth:led-spi <<<
```

or as a whole file rendered from `setup/templates/`. Running it twice rewrites
the same block instead of appending a second copy, so a re-run after changing
one answer is safe.

## What each step does

| Step | Needs | Effect |
| --- | --- | --- |
| Base packages | - | Build tools, curl, ffmpeg, `libgl1` for Kivy and OpenCV, `gettext-base` for templating |
| Python | - | Creates `.venv` and installs `requirements.txt` into it |
| Configuration | - | Creates `config.ini`, generates an admin password if none is set, sets `FULLSCREEN = True` in kiosk mode, `PRINTER = None` and `RINGLED = False` when the booth has neither |
| Kiosk | labwc or Wayfire | Hides the panel, stops the media-mount dialog; the booth hides the pointer itself in fullscreen |
| Screen | firmware config | `video=HDMI-A-1:1024x600M@60D` on the kernel command line for the Ingcool 7" panel |
| Pi camera | firmware config | `camera_auto_detect=1`, the CMA bump libcamera needs, `python3-picamera2`, and a `simplejpeg` built for the venv's numpy |
| DSLR | - | `libgphoto2` and its tools, and disables the gvfs claim on the camera |
| Printer | - | CUPS, then the printer chosen from those found, as the queue `photobooth` |
| LED ring | firmware config | Enables SPI, installs `python3-spidev` |
| Service screen | systemd, polkit | Lets the booth's user set the clock, switch off and reboot from the booth's own screen |
| Autostart | systemd | `photobooth.service`: the booth alone on the screen from the console, in `cage`; the desktop is no longer started; USB drives mounted for the photo dump |
| Boot splash | firmware config or GRUB | Plymouth theme from the welcome picture, quiet kernel, same picture as wallpaper |
| Debug hotspot | NetworkManager, WiFi | The WiFi becomes a password-protected network for the operator's laptop; the booth is `10.42.0.1` on it |

### The boot splash

From power-on to the welcome screen, a booth goes through three things guests
would otherwise watch: kernel messages, the desktop, and the application
loading. With `BOOT_SPLASH=yes` all three show the welcome picture, dimmed:

- **Plymouth** draws it in place of the messages. The theme is built by
  `tools/boot_splash.py` from `config.ini` - the welcome photo, `WINDOW_WIDTH`
  and `WINDOW_HEIGHT`, and `ROTATION`, since Plymouth draws on the panel as it is
  mounted - and installed in `/usr/share/plymouth/themes/photobooth`.
- **The kernel** is told to stay quiet. On a Pi, `quiet splash loglevel=3
  logo.nologo vt.global_cursor_default=0 plymouth.ignore-serial-consoles` is
  added to `cmdline.txt` and `disable_splash=1` to the firmware config (block
  `photobooth:boot-splash`). On a mini PC, the same arguments and a hidden menu
  go into `/etc/default/grub.d/photobooth-splash.cfg`; hold Shift or press Esc
  during boot to reach the GRUB menu. The maker's logo before that belongs to
  the firmware: turn on its "quiet boot" option.
- **The desktop**, on a booth that still starts one (no `AUTOSTART`), gets the
  picture as wallpaper, wherever pcmanfm already has a settings file.
- **The application** then shows its own loading screen on the same picture,
  with each step it is at, until the welcome screen is ready.

The picture is copied into the initramfs, so a new welcome photo reaches the
boot splash only when the installer runs again:

```bash
./install.sh --profile setup/booth.conf --yes
```

To go back to the boot messages on a Pi, remove the `photobooth:boot-splash`
block and the arguments above from `cmdline.txt`; on a mini PC, delete the GRUB
drop-in and run `sudo update-grub`.

### Without a desktop

With `AUTOSTART=yes` the booth starts straight from the console, alone on the
screen: `photobooth.service` takes tty1 in place of the login prompt and runs
the application inside [cage](https://github.com/cage-kiosk/cage), a compositor
that shows one application fullscreen and nothing else. No taskbar, no "update
available" notice, no dialog can draw over the booth, and Raspberry Pi OS Lite
is enough.

The desktop, if the image has one, stays installed but is no longer started,
and the machine boots to `multi-user.target`. For maintenance:

- Ctrl+Alt+F2 gives a login console beside the booth, Ctrl+Alt+F1 goes back;
- `sudo systemctl stop photobooth && sudo systemctl start lightdm` brings the
  desktop back until the next boot;
- to keep the desktop for good, `sudo systemctl disable photobooth`, then
  `sudo raspi-config nonint do_boot_behaviour B4` and reboot.

Since nothing else mounts USB drives without a desktop, the installer adds a
udev rule (`/etc/udev/rules.d/99-photobooth-usb.rules`) mounting FAT32 and exFAT
drives under `/media/<user>/` for the photo dump.

To run the booth by hand from the console, stop the service first, then
`cage -- .venv/bin/python photoboothapp.py`.

### The virtual environment

Dependencies go into `.venv` rather than into the system Python. The environment
is created with `--system-site-packages`, which is required rather than
cosmetic: `picamera2`, `libcamera` and `python3-cups` are apt packages with no
usable pip equivalent, and `libs/device_utils.py` imports them by name.

Run the booth by hand from a desktop with:

```bash
.venv/bin/python photoboothapp.py
```

### The admin password

`config.ini` ships with `ADMIN_PASSWORD = None`, which leaves the admin pages
disabled. If it is still unset when the installer runs, a 16-character password
is generated and printed once. It is stored only in `config.ini` - write it
down. To choose your own, set it before running the installer, or edit
`config.ini` afterwards; it must be at least 10 characters and not a well-known
value.

### The service screen

The booth's own [service screen](README.md#service-screen) sets the clock,
switches the machine off and reboots it. The booth runs as an ordinary user
with no keyboard to type a password on, so the installer writes a polkit rule,
`/etc/polkit-1/rules.d/49-photobooth-service.rules`, that allows the user who
ran the installer exactly those actions: setting the time and holding the time
synchronisation (`org.freedesktop.timedate1.set-time`, `set-ntp`), powering
off and rebooting (`org.freedesktop.login1.power-off`, `reboot`, and the
variants asked for while someone else is logged in). It needs polkit's `.rules`
files, as Raspberry Pi OS and Debian have them from Bookworm on.

Without the rule the service screen still opens and reports on the booth; the
three buttons then say the booth is not allowed. `./setup/doctor.sh` says
whether the user may. To take the rights back, delete the file.

A clock set by hand holds through restarts of the application, saving the
settings from the admin page included. The host's time synchronisation
(`systemd-timesyncd`) has to be stopped while the clock is set, and when it
starts it puts the clock back to the time it saved as it stopped, whenever the
clock reads earlier than that. So the booth gives it back at once after a clock
set forwards - the usual case, a Pi that kept no clock while unplugged - and
after a clock set backwards only once the clock has passed its old reading: an
hour later for a clock that was an hour ahead. Until then it stays stopped,
through restarts and reboots, and the booth does not follow network time.

With internet, the time service sets the clock from the network as soon as it
runs again: a clock set by hand is for a booth that has none.

The code asked before the screen opens is `SERVICE_PIN` in `config.ini`, 4 to 8
digits; the installer does not set one.

### The guest network

The installer sets up no network for guests. Their phones reach the booth over a
network it joins like any other machine: a travel router beside it (no internet
needed) or the venue's WiFi, provided that one lets devices talk to each other.
Connect the booth with the usual system tools, and give it a stable address,
ideally a DHCP reservation on the router. With the debug hotspot on, the WiFi is
taken, so the booth joins that network through its ethernet port: a cable to the
travel router.

To spare guests from typing the network's credentials, describe it in the
`[WiFi]` section of `config.ini` (`WIFI_SSID`, `WIFI_PASSWORD`, `WIFI_HIDDEN`):
the booth then shows a code that joins it before the code that opens the page.
These values describe the network, they do not configure it. See
[Guest network and QR codes](README.md#guest-network-and-qr-codes).

### The debug hotspot

With `DEBUG_HOTSPOT=yes` the WiFi becomes a network of the booth's own, for a
laptop to reach it wherever it stands, with or without the guests' network:

```bash
ssh <user>@10.42.0.1
```

and the web pages, admin included, on `http://10.42.0.1`. The booth hands the
laptop an address, and when its ethernet port is connected the laptop reaches
that network - the travel router, the guests' phones, the internet if there is
any - through the booth. No QR code points at the hotspot, and `[WiFi]` in
`config.ini` keeps describing the guests' network.

- **Name**: `DEBUG_HOTSPOT_SSID` in `setup/booth.conf`, or the hostname followed
  by `-debug`. `DEBUG_HOTSPOT_COUNTRY` (`FR` by default) is where it is used.
- **Password**: generated on the first run and kept by NetworkManager only. A
  re-run keeps it. It is not `WIFI_PASSWORD` in `config.ini`, which describes
  the guests' network. The booth shows it on its
  [service screen](README.md#service-screen): **Debug WiFi**, on the network
  row. To read it over SSH, or change it (the last line restarts the hotspot,
  which keeps the old password until then):

  ```bash
  sudo nmcli -s -g 802-11-wireless-security.psk connection show photobooth-debug
  sudo nmcli connection modify photobooth-debug wifi-sec.psk '<new password>'
  sudo nmcli connection up photobooth-debug
  ```

- **The WiFi belongs to the hotspot**: the booth no longer joins a WiFi network
  with it, so updates (`apt`, `git pull`) need the cable. Installed over SSH
  through the WiFi, the session is not cut: the installer leaves the WiFi
  alone and the hotspot takes over at the next boot, so come back through it.
- **Changing it**: edit `setup/booth.conf` and run the installer again. It
  rewrites `/etc/NetworkManager/system-connections/photobooth-debug.nmconnection`;
  a hotspot already running picks the change up at the next boot.
- **Removing it**: `sudo nmcli connection delete photobooth-debug`, and
  `DEBUG_HOTSPOT=no` so the next run does not bring it back.

NetworkManager runs the hotspot itself: nothing is installed but its DHCP server
(`dnsmasq-base`), and no `hostapd` or `dnsmasq` service is enabled, so it is
not one of the old access point's leftovers that `./setup/doctor.sh` warns
about. It needs Raspberry Pi OS Bookworm or later, or any Debian on
NetworkManager; elsewhere the step is skipped.

### Upgrading a booth that ran its own access point

Earlier versions turned the booth into an access point with a captive portal.
The application no longer answers that portal, so on a booth installed that way
the old services hand phones a network that leads nowhere, and
`./setup/doctor.sh` warns about each one still running. Remove them:

```bash
sudo systemctl disable --now photobooth-http-redirect.service photobooth-ap-network.service hostapd dnsmasq
sudo rm -f /etc/systemd/system/photobooth-http-redirect.service /etc/systemd/system/photobooth-ap-network.service
sudo rm -f /etc/systemd/system/hostapd.service.d/photobooth-ap.conf
sudo rm -f /etc/NetworkManager/conf.d/photobooth-unmanaged.conf /etc/NetworkManager/conf.d/unmanaged-wlan0.conf
sudo systemctl daemon-reload
```

Stopping `photobooth-http-redirect.service` also removes its port 80 NAT rule.
On a system without NetworkManager, delete the `photobooth:ap-address` block
from `/etc/dhcpcd.conf` instead of the NetworkManager file. Then reboot, join the
booth to its network, and drop the `WIFI_*` lines from `setup/booth.conf`: the
installer no longer reads them. `sudo apt-get remove hostapd dnsmasq` is
optional once the services are disabled.

### The printer

The installer lists the printers CUPS can reach, USB first, and asks which one
the booth uses (`r` searches again, for a printer switched on late). It
registers it under the generic queue name `photobooth`, makes that the default
queue, and sets `PRINTER = photobooth` in `config.ini`, so changing printers
never means editing the configuration: run the installer again and pick the
new one.

A printer Gutenprint drives, as the DNP models do, gets Gutenprint's driver for
its own model. `doc/DS620.ppd` is used only for a DS620 Gutenprint does not
drive, and a network printer gets the driverless IPP Everywhere driver.

Unattended (`--yes`), the first printer found is taken. To pin one instead, set
`PRINTER_URI` in `setup/booth.conf` to a URI from `sudo lpinfo -v`. A printer
chosen from the list is not saved there: its URI carries the serial number, and
would follow the profile to the next booth.

CUPS's own web interface stays available at `https://<booth-ip>:631/admin/` for
anything unusual.

### DSLR support

The distribution's `libgphoto2` is used by default. A camera too recent for it
needs a build from source, which is available but opt-in, because it means
running a third-party script as root:

```ini
GPHOTO2_UPDATER=yes
GPHOTO2_UPDATER_REF=<a commit SHA from gonzalo/gphoto2-updater>
```

The commit is required rather than optional: the installer will not fetch a
moving branch and run it as root unattended.

### LED ring wiring

| WS2812 pin | Raspberry Pi pin |
| --- | --- |
| GND | 6, 9, 14, 20 or 25 |
| DIN | 19 (GPIO 10, MOSI) |
| VCC | 2 or 4 (5V) |

### LED chevrons wiring

Each row of chevrons (the left and right one of the same rank, in parallel)
switches its negative side through its own logic-level N-channel MOSFET, so the
booth dims the three rows independently. The strips' 12 V supply needs its own
fuse, and its ground must be tied to a ground pin of the Pi.

| Row | GPIO | Raspberry Pi pin |
| --- | --- | --- |
| Inner, next to the lens | 17 | 11 |
| Middle | 27 | 13 |
| Outer | 22 | 15 |
| MOSFET sources, 12 V ground | - | 9 (GND) |

Other pins can be set with `CHEVRONS_PINS` in `config.ini`, inner row first.

The Pi can only make PWM in software, and its jitter shows as a shimmer at low
levels (at 100 % there is no PWM, so the shot itself is unaffected). For a
steady ambient level, the gates can instead be driven by an RP2040 (a Waveshare
RP2040-Zero, say) wired to the Pi's UART3, which makes the PWM in hardware.
UART3 leaves the console port (pins 8 and 10) and Bluetooth alone, and its
pins clash with neither the LED ring's SPI bus nor the chevrons' own GPIO:

| Raspberry Pi pin | RP2040-Zero | |
| --- | --- | --- |
| 7 (GPIO 4, UART3 TX) | GP1 (RX) | levels from the booth |
| 1 (3V3) | 3V3 | powers the RP2040 |
| 9 (GND) | GND | also the 12 V ground |
| - | GP12 | gate of the inner row |
| - | GP13 | gate of the middle row |
| - | GP14 | gate of the outer row |

Other outputs can be set with `ROW_PINS` at the top of the firmware, inner row first.

Unplug the 3V3 wire while the RP2040 is on USB, so the Pi's regulator and the
board's own do not both drive the same rail.

1. Flash MicroPython onto the RP2040 (the Raspberry Pi Pico build works on the
   RP2040-Zero), then copy the firmware to it as `main.py`, with Thonny or
   `mpremote cp firmware/chevrons_rp2040/main.py :main.py`.
2. On the Pi, add `dtoverlay=uart3` to `/boot/firmware/config.txt` and reboot.
   `ls /dev/ttyAMA*` shows the port it got, normally `/dev/ttyAMA3`.
3. In `config.ini`: `CHEVRONS_DRIVER = serial`, and `CHEVRONS_SERIAL_PORT` if
   the port has another name. The booth's user must be in the `dialout` group,
   as the Pi's default user is.

The RP2040 keeps every row dark until the booth first speaks. If the booth goes
quiet, it returns to the ambient level after three seconds, and switches the
chevrons off after a minute.

## Checking a booth

```bash
./setup/doctor.sh            # everything
./setup/doctor.sh --quiet    # only what is wrong
```

It reports on the Python environment and imports, `config.ini` and the admin
password, which camera backends are actually available, whether CUPS knows the
printer named in the configuration, the SPI device, gpiozero for the chevrons, free disk space, the systemd
units (and any left from the old access point), whether the service screen may
set the clock and switch the machine off, whether the web server answers,
the address the QR codes will carry, and whether the debug hotspot is up. Exit
code is 1 if anything required is missing.

Once the booth runs, its [service screen](README.md#service-screen) says the
same about the printer and the lights, from the same checks (`libs/health.py`),
and adds what only a running booth knows: the camera's battery and mode dial,
what stopped the print queue, the address the codes carry right now.

What counts as required comes from `config.ini`: a booth with `PRINTER = None`
is not missing a printer, and one with `RINGLED = False` is not missing an LED
ring.

`tools/doctor.py` can be run on its own for the application-level checks only.

## Troubleshooting

**The booth does not start at boot.** `systemctl status photobooth.service`
and `/var/log/photobooth.log`. Ctrl+Alt+F2 opens a console beside the booth to
look.

**Camera not detected.** Run `./setup/doctor.sh` first: it says which backends
are present. For a Pi camera, `rpicam-still --list-cameras` after a reboot
(`libcamera-still` on older images).
For a DSLR, `gphoto2 --capture-image`; if it reports the device is busy, the
gvfs handlers are back - the installer disables them.

**DSLR preview stays black, or the log counts "Could not find the requested
device" (-52).** The booth takes the camera out of live view after a minute
with no guest, so nothing keeps the body awake any more: set its auto power off
to Disable. The booth reopens a camera that comes back on the USB bus by
itself, but a body that has switched itself off stays gone until someone
touches it.

**Printer not working.** `./setup/doctor.sh` reports whether CUPS has a queue
under the configured name and lists the ones it does have. A registered but
paused queue: `cupsenable <name>`.

**Printer out of paper.** The Gutenprint driver pauses the queue when the
printer reports an empty roll, an open cover or a jam, and CUPS never starts a
paused queue again by itself. The booth does: every 30 seconds it starts the
queue again, the guest's photo still in it, and either the driver finds the
printer still empty and pauses it again, or the photo comes out. Refilling the
printer is enough; the booth tells the guest the printer is out of paper as
soon as the queue stops. A queue paused by hand (`cupsdisable`, or Pause on
CUPS's web page) is left paused, until someone presses **Try again** on the
service screen's Printer row, which starts any queue at once. **Empty the
queue**, on the same row, cancels the sheets nobody is waiting for any more.
Starting a queue is a CUPS administrator's operation: the booth's user must be
in the `lpadmin` group, which `install.sh` sees to; otherwise the log says
`could not start <name> again`, and the button that it could not be started.

**Guests scan the code but nothing loads.** Check the address the doctor reports:
it is the one the codes carry, and the phone must be on that same network. On
the venue's WiFi, client isolation is the usual cause; a travel router avoids
it. A booth connected twice (ethernet and WiFi) may pick the wrong interface:
set `REMOTE_URL` to the right address. On a network without internet, Android
may quietly move the phone back onto mobile data - the capture page tells
guests how to stay connected.

**The booth says it cannot start.** **SERVICE**, beside **OK**, opens the
service screen as far as the booth got: its **Log** says what failed (a camera
switched off, a mistake in `config.ini`), and its Settings tab, the clock and
switching off all work. **OK** then restarts the booth.

**The service screen does not open.** It is a three-second hold on the top
right corner of the welcome screen, not a tap. A keypad that answers "SERVICE_PIN
must be 4 to 8 digits" means the code in `config.ini` is not one a keypad can
type: the screen stays closed until it is corrected, from the admin page or over
SSH. Five wrong codes lock the keypad for five minutes; restarting the booth
clears the count.

**The service screen says the booth is not allowed** to set the clock or switch
off. The polkit rule is missing: run `./install.sh` again, then
`./setup/doctor.sh` to check. "This machine has no clock the booth can set"
means `timedatectl` itself is missing, as on a development machine.

**A button of the service screen answers "see the log".** Its **Log** button,
at the bottom, shows the warnings and errors since the booth started, the
reason among them. What earlier runs logged is under `/admin/logs`.

**Reconnect restarts the booth.** The camera's driver would not let go of the
body, and freeing it by force would crash the application: the booth restarts
instead, which takes a few seconds and brings the camera back the same.

**The date on the prints is wrong.** The booth has no internet and the Pi kept
no clock while unplugged: set it from the service screen. The row "System"
stays amber until the clock is either synchronised or set by hand since
power-up.

**The debug hotspot does not show up.** `./setup/doctor.sh` says whether it
runs. `sudo nmcli connection up photobooth-debug` starts it and says why when it
cannot; `nmcli device` showing the WiFi `unavailable` means it is blocked:
`sudo rfkill unblock wifi`.

**The debug hotspot refuses the password.** `WIFI_PASSWORD` is not it: read it
on the service screen, **Debug WiFi** on the network row. Then make the phone or
laptop forget the network, in case it kept an older password.

**Screen resolution wrong.** For the Ingcool panel, confirm
`video=HDMI-A-1:1024x600M@60D` is on the line in `cmdline.txt` (beside
`config.txt`); the `hdmi_cvt` lines older versions wrote there are ignored by
the KMS display driver. Other panels usually negotiate their own mode; set
`SCREEN=none`. Then set
`WINDOW_WIDTH` and `WINDOW_HEIGHT` in `config.ini` to that same mode: the booth
asks for a real fullscreen rather than a desktop-sized one, so a panel running
1920x1080 has to be named there as well.

**Panel mounted on its side.** Set `ROTATION` to 90, 180 or 270 in `config.ini`
and leave the width and height at the panel's own mode. The installer does not
rotate the host, on purpose: that would mean Wayfire, labwc, X11 and bare KMS
each needing their own mechanism, plus a calibration matrix per touchscreen,
where the booth rotating its own display and its own touch input works the same
on every install.

One exception, and it is a development one: on Windows, Kivy computes its
viewport from the rotated size instead of the panel's, and draws the interface
into a corner of the window. `ROTATION` is therefore a booth setting, verified
on the Linux path the booth runs; leave it at 0 on a Windows workstation.

The orientation can also be set on the booth, from the service screen's
Settings tab. It is then on trial: after the restart the booth asks whether to
keep it, and goes back to the previous one by itself after twenty seconds. The
orientation to go back to waits in `.rotation_trial`, at the project's root,
until then.

## USB photo dump

Insert a FAT32-formatted USB drive and the booth copies every saved session onto
it, showing progress on screen. Wait for it to finish before removing the drive.
Controlled by `USB_EXPORT` in `config.ini`.
