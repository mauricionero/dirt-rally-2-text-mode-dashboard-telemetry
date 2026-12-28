Single file python3 script to run a curses in text mode interface for a Dirt Rally 2 dashboard. It runs in any command line.

The advantage of this is that you can easily run in any device through SSH, including iPhone and Android.

The buttons on the right are to be implemented yet.


This features:
* RPM horizontal display in colors
* Big red shiftlight on top for high RPM
* GEAR display in ascii bigger numbers
* Small minor informations like
  * Speed
  * Lap time
  * Total time
  * Current lap / Total laps


I only tested this in Linux (yes, I'm running Dirt Rally 2 with a logitech G923 on linux flawlessly)

To enable telemetry readings for Dirt Rally 2, at least in Linux, go to some folder like this:
`~/.local/share/Steam/steamapps/compatdata/690790/pfx/drive_c/users/steamuser/Documents/My Games/DiRT Rally 2.0/hardwaresettings/hardware_settings_config.xml`
and look for the udp tag and enable it, also change extradata to 3
```
<udp enabled="true" extradata="3" ip="127.0.0.1" port="20777" delay="1" />
```

RUNNING: 
```
python .\telemetry_read
```

By default this opens the compact Windows UI. The UI observes the same
`telemetry_read` process that updates the physical panel. To use the original
terminal/curses view explicitly:
```powershell
python .\telemetry_read --terminal
```

OLED game mode (loads the first playable `.wad` found in `wad`):
```powershell
python .\telemetry_read --doom
```

Put an IWAD such as `doom2.wad` in the `wad` directory. The WAD itself is
ignored by Git and is never bundled into the executable. PWAD patches are not
complete games and need their original IWAD.

Controls are read continuously from the Windows console: `W/S` move, `Shift`
runs, `A/D` strafe, arrow keys turn, mouse movement turns, left click fires, `Space` uses,
and `Esc` opens the game menu. Number `1` alternates fist/chainsaw after the
chainsaw is collected; `2` selects the pistol. `-`/`=` adjust the game image
brightness without changing the OLED contrast. `Q` exits. The mode tries the CH341 750 kHz
setting from
`DOOM_I2C_SPEED`; use `0x62` there if the wiring is unstable.

The WAD view uses `DOOM_FOV_DEGREES` in `doom_wad_mode.py`; lower values make
the view more zoomed in. `DOOM_SIMULATION_SPEED` adjusts the game clock
without changing input or OLED rendering speed.

With `pygame` installed, the WAD mode also detects a Logitech G923. The
accelerator controls forward speed proportionally, the brake pedal moves
backward proportionally, the steering wheel reaches full turn input at about
90 degrees in either direction, the wheel D-pad strafes, circle fires, X uses
doors, and the shift paddles cycle through available weapons. Axis/button
mappings and pedal direction are constants near the top of `doom_wad_mode.py`; set
`DOOM_WHEEL_DEBUG = True` there to inspect raw values.

The real WAD renderer is the vendored pure-Python Duum engine. Its source and
MPL-2.0 license are kept under `vendor/duum`; the game WAD remains user-owned.
