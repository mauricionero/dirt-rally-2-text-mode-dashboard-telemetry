"""Real WAD-backed Doom mode for the small OLED panel.

The vendored Duum engine does the actual Doom map/texture/sprite/gameplay
work.  This module is only the adapter between that engine and our 128x64
1-bit display plus the non-blocking Windows console input.
"""

from __future__ import annotations

import sys
import time
import math
import queue
import re
from pathlib import Path


RESOURCE_ROOT = Path(getattr(sys, '_MEIPASS', Path(__file__).resolve().parent))
ROOT = Path(sys.executable).resolve().parent if getattr(sys, 'frozen', False) else RESOURCE_ROOT
DUUM_ROOT = RESOURCE_ROOT / 'vendor' / 'duum'
if str(DUUM_ROOT) not in sys.path:
    sys.path.insert(0, str(DUUM_ROOT))


try:
    from duum import engine
    from duum.hosts import desktop
    from duum.raster import Canvas
except ImportError as exc:  # pragma: no cover - useful error on a bad install
    engine = None
    desktop = None
    Canvas = None
    DUUM_IMPORT_ERROR = exc
else:
    DUUM_IMPORT_ERROR = None

from doom_mode import WindowsConsoleInput
from doom_wheel import G923Input


WAD_DIR = ROOT / 'wad'
SCREEN_WIDTH = 128
SCREEN_HEIGHT = 64
# The physical OLED has room for two readable 7-pixel text rows at the bottom.
# The game is rendered in the remaining 48 rows.
GAME_HEIGHT = 48
GAME_VERTICAL_OFFSET = 6  # move the game image up slightly in the OLED window
DOOM_FOV_DEGREES = 70.0  # narrower than Doom's 90 degrees: more zoom
# Slightly slower than the Duum native real-time values, which feel fast on
# the tiny OLED. This affects game entities/timers, not input or OLED FPS.
DOOM_SIMULATION_SPEED = 0.50
# The game/input simulation remains responsive; only OLED frame submissions
# are capped to reduce visible tearing while the I2C framebuffer is flushing.
DOOM_RENDER_FPS = 15.0
# The SSD1306 has no usable frame-sync signal exposed to the host. This is a
# logical vsync: do not start the next frame while the previous framebuffer
# still has bytes waiting on the CH341/I2C link.
DOOM_VSYNC_ENABLED = True
DOOM_VSYNC_MAX_FLUSH_PASSES = 4
DOOM_VSYNC_FLUSH_BUDGET_MS = 30.0
# Image-only brightness.  This changes the RGB-to-1-bit conversion, not the
# SSD1306 contrast/current setting.
DOOM_IMAGE_BRIGHTNESS_DEFAULT = 100
DOOM_IMAGE_BRIGHTNESS_STEP = 5
DOOM_IMAGE_BRIGHTNESS_MIN = 50
DOOM_IMAGE_BRIGHTNESS_MAX = 200
# SSD1306 hardware contrast/current control. This is separate from the game
# gamma-like threshold above: gamma changes which pixels become 1-bit, while
# contrast changes the panel's physical luminance.
DOOM_DISPLAY_BRIGHTNESS_DEFAULT = 0x60
DOOM_DISPLAY_BRIGHTNESS_STEP = 0x08
DOOM_DISPLAY_BRIGHTNESS_MIN = 0x00
DOOM_DISPLAY_BRIGHTNESS_MAX = 0x7F
FRAME_SLEEP = 0.001

# G923/SDL mapping. If a particular Windows driver exposes another axis or
# button order, these are the only values that need changing. Enable debug to
# print raw axes while tuning the accelerator direction.
DOOM_WHEEL_ENABLED = True
DOOM_WHEEL_NAME = 'G923'
DOOM_WHEEL_STEERING_AXIS = 0
DOOM_WHEEL_ACCELERATOR_AXIS = 1
DOOM_WHEEL_BRAKE_AXIS = 2
DOOM_WHEEL_ACCELERATOR_INVERT = True
DOOM_WHEEL_BRAKE_INVERT = True
DOOM_WHEEL_STEERING_INVERT = False
# Keep only a tiny electrical/calibration deadzone so the first degrees of
# steering remain useful for precise movement.
DOOM_WHEEL_STEERING_DEADZONE = 0.01
DOOM_WHEEL_STEERING_SATURATION = 0.20  # approx. 90 degrees from centre
DOOM_WHEEL_PEDAL_DEADZONE = 0.03
# Natural car-like behavior: wheel left/right changes are inverted in reverse.
INVERT_REVERSE = True
DOOM_WHEEL_FIRE_BUTTON = 2       # circle
DOOM_WHEEL_USE_BUTTON = 0        # X
DOOM_WHEEL_GEAR_UP_BUTTON = 4
DOOM_WHEEL_GEAR_DOWN_BUTTON = 5
DOOM_WHEEL_MENU_BUTTON = 6       # R2 on the G923 DirectInput mapping
DOOM_WHEEL_HAT = 0
DOOM_WHEEL_DPAD_UP_BUTTON = 11
DOOM_WHEEL_DPAD_DOWN_BUTTON = 12
DOOM_WHEEL_DPAD_LEFT_BUTTON = 13
DOOM_WHEEL_DPAD_RIGHT_BUTTON = 14
DOOM_WHEEL_DEBUG = False

# A small ordered dither keeps Doom's walls and floor readable without
# changing the SSD1306 driver or sending black pixels as individual writes.
BAYER_4 = (
    (0, 8, 2, 10),
    (12, 4, 14, 6),
    (3, 11, 1, 9),
    (15, 7, 13, 5),
)

_BRIGHTNESS_TABLES = {}


def _brightness_table(brightness):
    brightness = max(DOOM_IMAGE_BRIGHTNESS_MIN, min(DOOM_IMAGE_BRIGHTNESS_MAX, int(brightness)))
    table = _BRIGHTNESS_TABLES.get(brightness)
    if table is None:
        # Values above 100 reduce gamma and reveal dark details; values below
        # 100 make the scene darker. Cache the 256-entry LUT between frames.
        gamma = 100.0 / brightness
        table = tuple(round(255.0 * ((value / 255.0) ** gamma)) for value in range(256))
        _BRIGHTNESS_TABLES[brightness] = table
    return table


FONT_3X4 = {
    ' ': (0, 0, 0, 0),
    '-': (0, 0, 7, 0),
    ':': (0, 4, 0, 4),
    '/': (1, 2, 4, 8),
    '0': (7, 5, 5, 7),
    '1': (2, 6, 2, 7),
    '2': (6, 1, 2, 7),
    '3': (6, 2, 1, 7),
    '4': (5, 5, 7, 1),
    '5': (7, 4, 1, 7),
    '6': (3, 4, 7, 7),
    '7': (7, 1, 2, 2),
    '8': (7, 5, 7, 7),
    '9': (7, 7, 1, 6),
}
for _char, _rows in {
    'A': (6, 5, 7, 5), 'B': (6, 5, 6, 7), 'C': (7, 4, 4, 7),
    'D': (6, 5, 5, 6), 'E': (7, 4, 6, 7), 'F': (7, 4, 6, 4),
    'G': (7, 4, 5, 7), 'H': (5, 5, 7, 5), 'I': (7, 2, 2, 7),
    'J': (1, 1, 5, 2), 'K': (5, 6, 5, 5), 'L': (4, 4, 4, 7),
    'M': (5, 7, 5, 5), 'N': (5, 7, 7, 5), 'O': (7, 5, 5, 7),
    'P': (7, 5, 6, 4), 'Q': (7, 5, 3, 1), 'R': (7, 5, 6, 5),
    'S': (7, 4, 1, 7), 'T': (7, 2, 2, 2), 'U': (5, 5, 5, 7),
    'V': (5, 5, 5, 2), 'W': (5, 5, 7, 5), 'X': (5, 2, 2, 5),
    'Y': (5, 2, 2, 2), 'Z': (7, 1, 2, 7),
}.items():
    FONT_3X4[_char] = _rows


def _font_rows(*rows):
    return tuple(int(row, 2) for row in rows)


# A 5x7 font is intentionally used only for the two-line HUD.  Rendering the
# complete original 320x200 status bar would be unreadable after reducing it to
# 128x64; two large, high-contrast rows preserve the useful information.
FONT_5X7 = {
    ' ': _font_rows('00000', '00000', '00000', '00000', '00000', '00000', '00000'),
    '0': _font_rows('01110', '10001', '10011', '10101', '11001', '10001', '01110'),
    '1': _font_rows('00100', '01100', '00100', '00100', '00100', '00100', '01110'),
    '2': _font_rows('01110', '10001', '00001', '00010', '00100', '01000', '11111'),
    '3': _font_rows('11110', '00001', '00001', '01110', '00001', '00001', '11110'),
    '4': _font_rows('00010', '00110', '01010', '10010', '11111', '00010', '00010'),
    '5': _font_rows('11111', '10000', '10000', '11110', '00001', '00001', '11110'),
    '6': _font_rows('00110', '01000', '10000', '11110', '10001', '10001', '01110'),
    '7': _font_rows('11111', '00001', '00010', '00100', '01000', '01000', '01000'),
    '8': _font_rows('01110', '10001', '10001', '01110', '10001', '10001', '01110'),
    '9': _font_rows('01110', '10001', '10001', '01111', '00001', '00010', '11100'),
    'A': _font_rows('01110', '10001', '10001', '11111', '10001', '10001', '10001'),
    'H': _font_rows('10001', '10001', '10001', '11111', '10001', '10001', '10001'),
    'M': _font_rows('10001', '11011', '10101', '10101', '10001', '10001', '10001'),
    'P': _font_rows('11110', '10001', '10001', '11110', '10000', '10000', '10000'),
    'R': _font_rows('11110', '10001', '10001', '11110', '10100', '10010', '10001'),
    'W': _font_rows('10001', '10001', '10001', '10101', '10101', '11011', '10001'),
}


def _wad_entries(path):
    """Read only the WAD directory, not the potentially large lump data."""
    with path.open('rb') as wad:
        header = wad.read(12)
        if len(header) != 12 or header[:4] not in (b'IWAD', b'PWAD'):
            raise ValueError('arquivo nao tem cabecalho IWAD/PWAD')
        count = int.from_bytes(header[4:8], 'little', signed=False)
        directory = int.from_bytes(header[8:12], 'little', signed=False)
        wad.seek(directory)
        entries = []
        for _ in range(count):
            raw = wad.read(16)
            if len(raw) != 16:
                break
            entries.append(raw[8:16].rstrip(b'\0').decode('ascii', 'ignore').upper())
        return header[:4], entries


def find_wad(directory=WAD_DIR):
    """Choose a playable IWAD and its first map from ``wad``.

    A PWAD patch is not standalone: it normally needs its original IWAD.
    Therefore we prefer IWADs and report a clear error if only a patch is
    present.  The folder can still contain several IWADs; the conventional
    names get priority, then the first valid file.
    """
    candidates = sorted(directory.glob('*.wad'), key=lambda p: p.name.lower())
    if not candidates:
        return None, None, 'nenhum arquivo .wad encontrado em wad'

    preferred = ('doom2.wad', 'doom.wad', 'doom1.wad', 'freedoom2.wad', 'freedoom1.wad')
    candidates.sort(key=lambda p: (preferred.index(p.name.lower()) if p.name.lower() in preferred else len(preferred), p.name.lower()))
    patches = []
    for path in candidates:
        try:
            kind, entries = _wad_entries(path)
        except (OSError, ValueError) as exc:
            patches.append(f'{path.name}: {exc}')
            continue
        if kind != b'IWAD':
            patches.append(f'{path.name}: e um PWAD (patch, nao um jogo completo)')
            continue
        level = next((name for name in ('MAP01', 'E1M1') if name in entries), None)
        if level:
            return path, level, None
        patches.append(f'{path.name}: nao encontrei MAP01 nem E1M1')
    return None, None, '; '.join(patches) or 'nenhum IWAD jogavel encontrado'


def wad_level_order(path):
    """Return map markers in WAD order for campaign progression."""
    _kind, entries = _wad_entries(path)
    levels = []
    for name in entries:
        is_map = (
            len(name) == 5 and name.startswith('MAP') and name[3:].isdigit()
        )
        is_episode = (
            len(name) == 4 and name[0] == 'E' and name[1].isdigit() and
            name[2] == 'M' and name[3].isdigit()
        )
        if (is_map or is_episode) and name not in levels:
            levels.append(name)
    return levels


def _luma(r, g, b):
    return (r * 30 + g * 59 + b * 11) // 100


def canvas_to_pixels(canvas, brightness=DOOM_IMAGE_BRIGHTNESS_DEFAULT):
    """Convert Duum's RGB canvas into a 128x64 boolean framebuffer."""
    pixels = [[False] * SCREEN_WIDTH for _ in range(SCREEN_HEIGHT)]
    buf = canvas.buf
    width = canvas.width()
    height = canvas.height()
    brightness_lut = _brightness_table(brightness)
    for y in range(min(height, GAME_HEIGHT)):
        source_y = y + GAME_VERTICAL_OFFSET
        if source_y >= height:
            break
        for x in range(min(width, SCREEN_WIDTH)):
            base = (source_y * width + x) * 3
            level = brightness_lut[_luma(buf[base], buf[base + 1], buf[base + 2])]
            # A low threshold preserves the dark red/brown Doom palette.
            pixels[y][x] = level > 54 + BAYER_4[source_y & 3][x & 3] * 5
    # Duum deliberately leaves text to the host.  Reuse our tiny OLED font so
    # messages and the Escape menu remain understandable at this resolution.
    for x, y, text, _color in getattr(canvas, 'texts', ()):
        if y < GAME_HEIGHT:
            _draw_text(pixels, int(x), int(y), text)
    return pixels


def _set_pixel(pixels, x, y, value=True):
    if 0 <= x < SCREEN_WIDTH and 0 <= y < SCREEN_HEIGHT:
        pixels[y][x] = value


def _draw_text(pixels, x, y, text):
    """Draw the compact two-line OLED status using a 3x4 font."""
    for char in text.upper():
        rows = FONT_3X4.get(char, FONT_3X4[' '])
        for row, bits in enumerate(rows):
            for col in range(3):
                if bits & (1 << (2 - col)):
                    _set_pixel(pixels, x + col, y + row)
        x += 4
        if x >= SCREEN_WIDTH:
            break


def _draw_hud_text(pixels, x, y, text):
    for char in text.upper():
        rows = FONT_5X7.get(char, FONT_5X7[' '])
        for row, bits in enumerate(rows):
            for col in range(5):
                if bits & (1 << (4 - col)):
                    _set_pixel(pixels, x + col, y + row)
        x += 6
        if x >= SCREEN_WIDTH:
            break


def _draw_oled_menu(pixels, app):
    """Render Duum's menu in a compact form suited to the 128x64 OLED."""
    if getattr(app, 'menu', None) is None:
        return
    rows = list(app.menu_rows())
    if not rows:
        return

    # The original Duum menu targets 320x200. Replace the whole tiny display
    # while paused so no part of the oversized desktop panel leaks through.
    for y in range(SCREEN_HEIGHT):
        for x in range(SCREEN_WIDTH):
            pixels[y][x] = False

    for x in range(SCREEN_WIDTH):
        pixels[0][x] = True
        pixels[SCREEN_HEIGHT - 1][x] = True
    for y in range(SCREEN_HEIGHT):
        pixels[y][0] = True
        pixels[y][SCREEN_WIDTH - 1] = True

    screen = int(app.menu[0])
    title = ('DOOM', 'OPTIONS', 'CONTROLS')[screen] if 0 <= screen <= 2 else 'MENU'
    _draw_text(pixels, 5, 4, title)
    for x in range(4, SCREEN_WIDTH - 4):
        pixels[11][x] = True

    # Controls can contain long platform-specific labels. Keep the OLED menu
    # useful without trying to squeeze the desktop wording into 128 columns.
    compact = {
        'Resume': 'RESUME',
        'Options': 'OPTIONS',
        'Quit': 'QUIT',
        'Music': 'MUSIC',
        'FPS counter': 'FPS',
        'Controls': 'CONTROLS',
        'Back': 'BACK',
        'Reset to defaults': 'RESET',
        'this platform cannot remap keys': 'NO REMAP',
    }
    visible_rows = 5
    selected_index = max(0, min(int(app.menu[1]), len(rows) - 1))
    max_start = max(0, len(rows) - visible_rows)
    start = max(0, min(selected_index - visible_rows + 1, max_start))
    visible = rows[start:start + visible_rows]

    # Small chevrons indicate that the list continues outside the OLED.
    if start > 0:
        for offset in range(3):
            _set_pixel(pixels, 123 - offset, 13 + offset)
            _set_pixel(pixels, 124 + offset, 13 + offset)
    if start + visible_rows < len(rows):
        for offset in range(3):
            _set_pixel(pixels, 123 - offset, 59 - offset)
            _set_pixel(pixels, 124 + offset, 59 - offset)

    for offset, (label, value) in enumerate(visible):
        row_index = start + offset
        y = 15 + offset * 9
        selected = row_index == selected_index
        if selected:
            for x in range(3, SCREEN_WIDTH - 3):
                pixels[y - 2][x] = True
                pixels[y + 5][x] = True
        _draw_text(pixels, 6, y, compact.get(label, label.upper()))
        if value:
            _draw_text(pixels, 98, y, str(value).upper())


def draw_status(pixels, app):
    """Replace the bottom 16 pixels with two readable low-resolution rows."""
    for y in range(GAME_HEIGHT, SCREEN_HEIGHT):
        for x in range(SCREEN_WIDTH):
            pixels[y][x] = False
    health = max(0, int(getattr(app, 'health', 0)))
    armor = max(0, int(getattr(app, 'armor', 0)))
    ammo = max(0, int(getattr(app, 'ammo', [0, 0])[1] if getattr(app, 'ammo', None) else 0))
    weapon = int(getattr(app, 'weapon', 1))
    chainsaw = bool(getattr(app, 'chainsaw_active', False))
    weapon_names = {1: 'SAW' if chainsaw else 'FIST', 2: 'PIST', 3: 'SHOT', 4: 'CHAIN', 5: 'ROCK', 6: 'PLAS'}
    weapon_name = weapon_names.get(weapon, f'W{weapon}')
    _draw_hud_text(pixels, 1, 48, f'HP{health:03d} AR{armor:03d} W{weapon}')
    _draw_hud_text(pixels, 1, 56, f'AM{ammo:03d} {weapon_name}')


class DoomWadMode:
    """Run a real WAD through Duum and flush only the OLED framebuffer."""

    def __init__(self, display, flush, wad_path, level, frame_callback=None, stop_event=None, command_queue=None):
        self.display = display
        self.flush = flush
        self.wad_path = wad_path
        self.level = level
        self.frame_callback = frame_callback
        self.stop_event = stop_event
        self.command_queue = command_queue
        self.input = WindowsConsoleInput()
        self.wheel = G923Input(
            name_hint=DOOM_WHEEL_NAME,
            steering_axis=DOOM_WHEEL_STEERING_AXIS,
            accelerator_axis=DOOM_WHEEL_ACCELERATOR_AXIS,
            brake_axis=DOOM_WHEEL_BRAKE_AXIS,
            accelerator_invert=DOOM_WHEEL_ACCELERATOR_INVERT,
            brake_invert=DOOM_WHEEL_BRAKE_INVERT,
            steering_invert=DOOM_WHEEL_STEERING_INVERT,
            steering_deadzone=DOOM_WHEEL_STEERING_DEADZONE,
            steering_saturation=DOOM_WHEEL_STEERING_SATURATION,
            pedal_deadzone=DOOM_WHEEL_PEDAL_DEADZONE,
            fire_button=DOOM_WHEEL_FIRE_BUTTON,
            use_button=DOOM_WHEEL_USE_BUTTON,
            gear_up_button=DOOM_WHEEL_GEAR_UP_BUTTON,
            gear_down_button=DOOM_WHEEL_GEAR_DOWN_BUTTON,
            menu_button=DOOM_WHEEL_MENU_BUTTON,
            hat_index=DOOM_WHEEL_HAT,
            dpad_up_button=DOOM_WHEEL_DPAD_UP_BUTTON,
            dpad_down_button=DOOM_WHEEL_DPAD_DOWN_BUTTON,
            dpad_left_button=DOOM_WHEEL_DPAD_LEFT_BUTTON,
            dpad_right_button=DOOM_WHEEL_DPAD_RIGHT_BUTTON,
            debug=DOOM_WHEEL_DEBUG,
        ) if DOOM_WHEEL_ENABLED else None
        self.running = True
        self.image_brightness = DOOM_IMAGE_BRIGHTNESS_DEFAULT
        self.display_brightness = DOOM_DISPLAY_BRIGHTNESS_DEFAULT
        self.cheat_buffer = ''

    def _adjust_gamma(self, delta):
        self.image_brightness = max(
            DOOM_IMAGE_BRIGHTNESS_MIN,
            min(DOOM_IMAGE_BRIGHTNESS_MAX, self.image_brightness + int(delta)),
        )
        print(f'DOOM gamma: {self.image_brightness}%')

    def _adjust_display_brightness(self, delta):
        self.display_brightness = max(
            DOOM_DISPLAY_BRIGHTNESS_MIN,
            min(DOOM_DISPLAY_BRIGHTNESS_MAX, self.display_brightness + int(delta)),
        )
        try:
            self.display.set_contrast(self.display_brightness)
        except Exception as exc:
            print(f'DOOM display brightness: {exc}')
        else:
            print(f'DOOM display brightness: {self.display_brightness}/127')

    def _process_commands(self):
        if self.command_queue is None:
            return
        while True:
            try:
                command, value = self.command_queue.get_nowait()
            except queue.Empty:
                return
            if command == 'gamma':
                self._adjust_gamma(value)
            elif command == 'display_brightness':
                self._adjust_display_brightness(value)

    def _apply_cheat(self, app, code):
        if code == 'iddqd':
            app.god_mode = not getattr(app, 'god_mode', False)
            app.msgset('GOD MODE ' + ('ON' if app.god_mode else 'OFF'))
        elif code in ('idclip', 'idspispopd'):
            app.no_clip = not getattr(app, 'no_clip', False)
            app.msgset('NO CLIP ' + ('ON' if app.no_clip else 'OFF'))
        elif code in ('idfa', 'idkfa'):
            for weapon in range(2, 7):
                app.owned[weapon] = 1
            for ammo in range(1, len(app.ammo)):
                app.ammo[ammo] = app.maxammo[ammo]
            if code == 'idkfa':
                app.owned[1] = 1
                app.chainsaw = True
                app.chainsaw_active = True
                app.keys = 1 | 2 | 4
                app.msgset('ALL WEAPONS, AMMO AND KEYS')
            else:
                app.msgset('ALL WEAPONS AND AMMO')
            app.hud_key = None
        elif code == 'idchoppers':
            app.owned[1] = 1
            app.chainsaw = True
            app.chainsaw_active = True
            app.weapon = 1
            app.msgset('CHAINSAW')
        elif code == 'idbeholdv':
            app.invuln_until = app.now + 60.0
            app.msgset('INVULNERABILITY')
        elif code == 'idbeholds':
            app.berserk = True
            app.health = max(app.health, 100)
            app.msgset('BERSERK')
        elif code == 'idbeholdr':
            app.suit_until = app.now + 60.0
            app.msgset('RADIATION SUIT')
        elif code == 'idbeholdi':
            app.invis_until = app.now + 60.0
            for thing in getattr(app, 'things_live', ()):
                if len(thing) > 10 and thing[10] in (1, 2, 3):
                    thing[10] = 0
            app.msgset('PARTIAL INVISIBILITY')
        elif code in ('idbeholda', 'idbeholdl', 'iddt'):
            app.msgset('CHEAT NOT AVAILABLE IN THIS RENDERER')
        elif code == 'idmypos':
            app.msgset(f'X{int(app.px)} Y{int(app.py)} A{int(math.degrees(app.pa)) % 360}')

    def _handle_cheat_input(self, app, event):
        if not isinstance(event, tuple) or not event:
            return
        uni = event[0]
        if not isinstance(uni, int) or not (48 <= uni <= 122):
            return
        char = chr(uni).lower()
        if not (char.isalnum()):
            return
        self.cheat_buffer = (self.cheat_buffer + char)[-24:]
        match = re.search(r'idclev([0-9]{2})$', self.cheat_buffer)
        if match:
            requested = match.group(1)
            candidates = (f'MAP{requested}', f'E{requested[0]}M{requested[1]}')
            level = next((item for item in candidates if item in getattr(engine, 'EP_ORDER', ())), None)
            if level is None:
                app.msgset(f'LEVEL {requested} NOT FOUND')
            else:
                app.load_level(level)
                app.msgset(f'WARPED TO {level}')
            self.cheat_buffer = ''
            return
        for code in (
            'iddqd', 'idkfa', 'idfa', 'idclip', 'idspispopd', 'idchoppers',
            'idbeholdv', 'idbeholds', 'idbeholdr', 'idbeholdi', 'idbeholda',
            'idbeholdl', 'iddt', 'idmypos',
        ):
            if self.cheat_buffer.endswith(code):
                self._apply_cheat(app, code)
                self.cheat_buffer = ''
                return

    def _adjust_image_brightness(self, event):
        if not isinstance(event, tuple) or len(event) != 3:
            return False
        uni = event[0]
        if uni in (ord('-'), ord('_')):
            self._adjust_gamma(-DOOM_IMAGE_BRIGHTNESS_STEP)
        elif uni in (ord('='), ord('+')):
            self._adjust_gamma(DOOM_IMAGE_BRIGHTNESS_STEP)
        else:
            return False
        return True

    def _flush_frame(self):
        """Finish this framebuffer before allowing another one to be drawn.

        The driver deliberately keeps only the newest byte for each OLED
        position, rather than building a queue.  That is good for recovery,
        but a fast turn can still leave the lower pages of a frame waiting
        while the next frame changes the upper pages.  Completing the pending
        runs here gives the slow display a frame boundary and acts as a
        software-vsync.  If the adapter makes no progress, return immediately
        so a disconnected panel cannot freeze the game loop.
        """
        result = None
        passes = DOOM_VSYNC_MAX_FLUSH_PASSES if DOOM_VSYNC_ENABLED else 1
        for _ in range(max(1, passes)):
            result = self.flush(
                max_bytes=1024,
                max_runs=128,
                time_budget_ms=DOOM_VSYNC_FLUSH_BUDGET_MS,
            )
            if result.get('error'):
                return result
            if result.get('pending_bytes', 0) <= 0:
                return result
            if result.get('sent_bytes', 0) <= 0:
                return result
        return result or {'pending_bytes': 0, 'sent_bytes': 0, 'runs': 0}

    def run(self):
        if DUUM_IMPORT_ERROR is not None:
            print(f'DOOM WAD: motor Duum indisponivel: {DUUM_IMPORT_ERROR}')
            return False

        # Duum's desktop host resolves the requested WAD by its basename.
        # Setting these before constructing the app is important: build() loads
        # the WAD and immediately enters the selected first map.
        desktop.mount(str(self.wad_path), name=self.wad_path.name)
        engine.WADNAME = self.wad_path.name.upper()
        engine.LEVEL = self.level
        levels = wad_level_order(self.wad_path)
        if self.level not in levels:
            levels.insert(0, self.level)
        engine.EP_ORDER = levels
        # The built-in secret-map table belongs to Doom 1's E1 episode. Do not
        # apply it to Doom 2 MAPxx campaigns unless a future WAD adapter adds
        # an explicit table for that IWAD.
        engine.SECRET_MAP = {}
        engine.AFTER_SECRET = {}
        engine.FOV = math.radians(DOOM_FOV_DEGREES)
        engine.TIME_SCALE = DOOM_SIMULATION_SPEED
        engine.INVERT_REVERSE_STEERING = INVERT_REVERSE
        canvas = Canvas(SCREEN_WIDTH, SCREEN_HEIGHT)
        app = engine.Duum()
        app.allow_quit = True
        app.build(canvas)
        if app.err:
            print(f'DOOM WAD: falha carregando {self.wad_path.name}: {app.err}')
            self.input.close()
            return False
        app.opened()
        print(
            f'DOOM WAD | {self.wad_path.name} | {self.level} | '
            f'efeitos={"sim" if app.have_sfx else "nao"} '
            f'musica={"sim" if app.have_mus else "nao"} | '
            'W/S mover | SHIFT correr | R2/ESC menu | Q sai'
        )
        next_render = time.perf_counter()
        render_pending = True
        render_interval = 1.0 / DOOM_RENDER_FPS
        try:
            while self.running and not app.quit and not (
                self.stop_event is not None and self.stop_event.is_set()
            ):
                self._process_commands()
                mask, one_shots, mouse_dx = self.input.poll_state()
                mask |= self.input.next_mouse_turn_mask(mouse_dx)
                if self.wheel is not None:
                    wheel_active, _steering, _throttle, _reverse, wheel_mask, wheel_events = self.wheel.poll()
                    mask |= wheel_mask
                    desktop.set_analog_controls(wheel_active, _steering, _throttle, _reverse)
                    for wheel_event in wheel_events:
                        if wheel_event == 'use':
                            app.key(32, 0, False)
                        elif wheel_event == 'cycle_next':
                            app.cycle_weapon(1)
                        elif wheel_event == 'cycle_previous':
                            app.cycle_weapon(-1)
                        elif wheel_event == 'menu':
                            # Match the keyboard Escape path so R2 opens and
                            # closes the same in-game menu without inventing a
                            # second menu state for the wheel.
                            app.key(27, 0, False)
                        elif app.menu is not None:
                            menu_scans = {
                                'menu_up': 1,
                                'menu_down': 2,
                                'menu_right': 3,
                                'menu_left': 4,
                            }
                            scan = menu_scans.get(wheel_event)
                            if scan is not None:
                                app.key(0, scan, False)
                else:
                    desktop.set_analog_controls(False, 0.0, 0.0, 0.0)
                desktop.set_keys(mask)
                for event in one_shots:
                    if event == ('quit',):
                        self.running = False
                        continue
                    self._adjust_image_brightness(event)
                    self._handle_cheat_input(app, event)
                    # Forward every key event as well as the live bitmap. The
                    # engine now ignores its typematic fallback whenever the
                    # host provides real key-down/key-up state, so WASD stays
                    # precise while ordinary text sequences remain available
                    # to the game/input layer.
                    app.key(*event)
                if app.tick():
                    render_pending = True
                now = time.perf_counter()
                if render_pending and now >= next_render:
                    # A previous transfer that hit the pass limit gets
                    # priority. Never redraw over it: that is precisely what
                    # made the bottom OLED pages lag behind during turns.
                    if self.display.pending_bytes() > 0:
                        result = self._flush_frame()
                        if result.get('error'):
                            print('DOOM WAD I2C:', result['error'])
                            break
                        if result.get('pending_bytes', 0) > 0:
                            next_render = time.perf_counter() + render_interval
                            time.sleep(FRAME_SLEEP)
                            continue
                    app.draw(canvas)
                    if self.frame_callback is not None:
                        try:
                            self.frame_callback(
                                SCREEN_WIDTH,
                                SCREEN_HEIGHT,
                                bytes(canvas.buf),
                            )
                        except Exception:
                            # The display must keep running even if the optional
                            # Windows preview disappears or is being closed.
                            pass
                    pixels = canvas_to_pixels(canvas, self.image_brightness)
                    draw_status(pixels, app)
                    _draw_oled_menu(pixels, app)
                    self.display.draw_bitmap(0, 0, SCREEN_WIDTH, SCREEN_HEIGHT, pixels)
                    result = self._flush_frame()
                    if result.get('error'):
                        print('DOOM WAD I2C:', result['error'])
                        break
                    # If the adapter could not make progress, keep the frame
                    # pending and retry; otherwise pace from the end of the
                    # completed transfer instead of catching up in a burst.
                    render_pending = result.get('pending_bytes', 0) > 0
                    next_render = time.perf_counter() + render_interval
                time.sleep(FRAME_SLEEP)
        finally:
            app.closed()
            desktop.set_keys(0)
            desktop.set_analog_controls(False, 0.0, 0.0, 0.0)
            self.input.close()
            if self.wheel is not None:
                self.wheel.close()
        return True


def run_wad_mode(display, flush, frame_callback=None, stop_event=None, command_queue=None):
    path, level, error = find_wad()
    if path is None:
        print(f'DOOM WAD: {error}')
        return False
    return DoomWadMode(
        display,
        flush,
        path,
        level,
        frame_callback=frame_callback,
        stop_event=stop_event,
        command_queue=command_queue,
    ).run()

