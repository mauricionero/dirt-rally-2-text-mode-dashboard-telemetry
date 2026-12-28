"""High-level layout for the small 128x64 SSD1306 dashboard."""

import hashlib
import io
import math
import random
import re
import sys
import textwrap
import time
import unicodedata
from pathlib import Path

from PIL import Image, ImageEnhance, ImageFilter, ImageOps

from screen_savers import StarfieldSaver
from ssd1306 import Ssd1306Driver


RESOURCE_ROOT = Path(getattr(sys, '_MEIPASS', Path(__file__).resolve().parent))
APP_ROOT = Path(sys.executable).resolve().parent if getattr(sys, 'frozen', False) else RESOURCE_ROOT


class MiniDisplay:
	CACHE_DIR = APP_ROOT / 'cache'
	ALBUM_CACHE_DIR = CACHE_DIR / 'albums'
	PHOTO_CACHE_DIR = CACHE_DIR / 'photos'
	PHOTO_ALBUM_DIR = APP_ROOT / 'photo-album'
	ADDRESS = 0x3C
	FRAMES_DELAY = 6
	RPM_PAGE = 0
	SPEED_PAGE = 1
	TIRE_PAGE = 4
	TRACK_PAGE = 7
	TIME_PAGE = 4
	TIME_COLUMN = 1
	TIME_DECIMAL_PAGE = TIME_PAGE + 1
	TIME_DECIMAL_COLUMN = 53

	ssd = None
	rpm_shift_light = 0
	rpm_shift_light_step = 0
	last_shiftlight_state = None
	last_speed = None
	last_max_speed = -1
	max_speed_pending = None
	max_speed_last_draw = 0.0
	MAX_SPEED_REFRESH_SECONDS = 0.25
	MEDIA_COVER_WIDTH = 48
	MEDIA_COVER_HEIGHT = 48
	# The 4x6 font occupies five columns per character. Start one pixel after
	# the 48px cover so a 13-character album (for example "Greatest Hits")
	# ends at x=113, immediately before the EQ frame at x=114.
	MEDIA_INFO_COLUMN = 49
	MEDIA_INFO_WIDTH = 79
	MEDIA_TITLE_WIDTH = 25
	MEDIA_ALBUM_WIDTH = 13
	# Keep page 0 free for the first album line. The bars use five pages below it.
	MEDIA_EQ_COLUMN = 114
	MEDIA_EQ_TOP = 8
	MEDIA_EQ_WIDTH = 14
	MEDIA_EQ_HEIGHT = 40
	# Keep both reference lines inside the blue area: y=8 through y=47.
	MEDIA_EQ_FRAME_TOP = MEDIA_EQ_TOP
	MEDIA_EQ_FRAME_HEIGHT = MEDIA_EQ_HEIGHT
	MEDIA_EQ_BAR_OFFSETS = (0, 5, 10)
	MEDIA_EQ_BAR_WIDTH = 4
	# Zero means: update on every available media-loop iteration. The loop
	# itself is bounded by MEDIA_REFRESH_INTERVAL in telemetry_read.
	MEDIA_EQ_UPDATE_SECONDS = 0.08
	MEDIA_EQ_RISE_SPEED = 2.4
	MEDIA_EQ_GRAVITY = 4.2
	# Album art is sent to a 1-bit OLED.  A mild, ordered Bayer dither keeps
	# gradients recognizable without producing the noisy-looking isolated
	# pixels of error-diffusion dithering.
	MEDIA_COVER_CONTRAST = 1.30
	MEDIA_COVER_DITHER_STRENGTH = 14.0
	MEDIA_COVER_BAYER = (
		(0, 8, 2, 10),
		(12, 4, 14, 6),
		(3, 11, 1, 9),
		(15, 7, 13, 5),
	)
	PHOTO_WIDTH = 128
	PHOTO_HEIGHT = 64
	# The OLED glass has a roughly 2-pixel separator between its 6 blue and
	# 2 yellow text rows. Screen savers render through this virtual 66px canvas
	# and remove the separator rows before the 64px I2C transfer.
	SCREEN_SAVER_VIRTUAL_HEIGHT = 66
	SCREEN_SAVER_SEPARATOR_START = 48
	SCREEN_SAVER_SEPARATOR_HEIGHT = 2
	PHOTO_CONTRAST = 1.15
	PHOTO_DITHER_STRENGTH = 18.0
	PHOTO_CACHE_VERSION = 'v2'
	mode = 'dashboard'
	last_media_key = None
	screen_saver_item_key = None
	screen_saver = None
	screen_saver_album_state = None
	screen_saver_last_frame_at = 0.0
	SCREEN_SAVER_FRAME_INTERVAL = 0.06
	ALBUM_CAROUSEL_WIDTH = 40
	ALBUM_CAROUSEL_GAP = 4
	ALBUM_CAROUSEL_ART_HEIGHT = 40
	ALBUM_CAROUSEL_SPEED = 7.0
	ALBUM_CAROUSEL_TITLE_CHARS = 7
	media_eq_levels = [0.0, 0.0, 0.0]
	media_eq_last_update = 0.0
	media_eq_visible = False
	last_driven_distance = None
	last_driven_percent = None
	last_track_length = None
	last_rpm = None
	last_race_time = None
	last_lap_count = None
	last_tire_temp = [None, None, None, None]
	flickr_delay = 0
	speed_frames_delay = 0
	max_speed_frames_delay = 0
	tire_skip_process_count = 0
	tire_display_position = [
		# Three digits leave room for the small final-time decimal suffix.
		# Move each tire block one small-font character to the right.
		[TIRE_PAGE, 71, 87], [TIRE_PAGE, 109, 98],
		[TIRE_PAGE + 1, 71, 87], [TIRE_PAGE + 1, 109, 98]
	]
	# 120 C is the top of the tire-temperature gauge. Higher values stay at
	# full scale rather than changing the meaning of the bar.
	max_break_temp = 120

	@classmethod
	def setup(cls, bus, address=ADDRESS):
		cls.ssd = Ssd1306Driver(bus, address=address)
		# Start from a known blank framebuffer.  The first real frame chooses
		# dashboard or media mode, avoiding a complete dashboard render when no
		# game is open.
		cls.mode = 'blank'
		cls.last_media_key = None
		# SSD1306 initialization.  This is intentionally the only full setup
		# sequence; normal frames never resend it.
		cls.ssd.set_multiplex_ratio()
		cls.ssd.set_display_offset()
		cls.ssd.set_start_line()
		cls.ssd.set_left_right(False)
		cls.ssd.set_top_bottom(False)
		cls.ssd.set_com_pin_conf()
		cls.ssd.set_contrast()
		cls.ssd.set_display_ram_content()
		cls.ssd.set_display_mode()
		cls.ssd.set_clock()
		cls.ssd.set_charge_pump()
		cls.ssd.set_page_addr_mode()
		cls.ssd.display_on()
		cls.ssd.clear_screen()
		# Clear the controller once after startup.  The driver uses larger I2C
		# chunks for this one full refresh; normal updates remain differential.
		while cls.ssd.pending_bytes():
			# The background is a one-time operation. Finish it completely before
			# telemetry updates are allowed to compete for the I2C bus.
			result = cls.ssd.flush(max_bytes=1024, max_runs=128, time_budget_ms=1000)
			if result.get('error'):
				raise result['error']

	@classmethod
	def draw_background(cls):
		cls.ssd.write_screen(cls.RPM_PAGE, 'RPM', 0, 19)
		cls.ssd.horizontal_bar(cls.RPM_PAGE, 18, 109, 0.02)
		cls.ssd.icon_screen(cls.SPEED_PAGE, 'speed', 34)
		cls.ssd.write_screen(cls.SPEED_PAGE + 1, 'Km/h', 34, 20)
		cls.ssd.icon_screen(cls.SPEED_PAGE, 'maxspeed', 97)
		cls.ssd.write_screen(cls.SPEED_PAGE + 1, 'Km/h', 97, 20)
		cls.ssd.write_screen(cls.TIME_PAGE, '00:00', cls.TIME_COLUMN, 55, 13, 'b')
		cls.ssd.clear_region(cls.TIME_DECIMAL_PAGE, cls.TIME_DECIMAL_COLUMN, 10)
		cls.ssd.clear_region(cls.TIME_PAGE - 1, cls.TIME_COLUMN, 55)

		# Four tires: front row on page 4 and rear row on page 5.
		for page, text_column, bar_column in cls.tire_display_position:
			cls.ssd.write_screen(page, '---', text_column, 16)
			cls.ssd.horizontal_bar(page, bar_column, 8, 0)

		cls.ssd.write_screen(cls.TRACK_PAGE, 'Km', 22, 10)
		cls.ssd.write_screen(cls.TRACK_PAGE, 'Km', 117, 10)
		cls.ssd.write_screen(cls.TRACK_PAGE, '0.0', 1, 22)
		cls.ssd.write_screen(cls.TRACK_PAGE, '0.0', 96, 20)
		cls.ssd.horizontal_bar(cls.TRACK_PAGE, 35, 60, 0.0)

	@classmethod
	def enter_dashboard(cls):
		"""Restore the telemetry layout after leaving media mode."""
		if cls.mode == 'dashboard':
			return
		cls.ssd.clear_screen()
		cls.mode = 'dashboard'
		cls.last_media_key = None
		cls.screen_saver_item_key = None
		cls.screen_saver = None
		cls.screen_saver_album_state = None
		cls.last_speed = None
		cls.last_max_speed = -1
		cls.max_speed_pending = None
		cls.last_driven_distance = None
		cls.last_driven_percent = None
		cls.last_track_length = None
		cls.last_rpm = None
		cls.last_race_time = None
		cls.last_lap_count = None
		cls.last_tire_temp = [None, None, None, None]
		cls.draw_background()

	@classmethod
	def enter_media(cls):
		"""Switch to the media layout and invalidate its small cache."""
		if cls.mode != 'media':
			cls.ssd.clear_screen()
			cls.mode = 'media'
			cls.last_media_key = None
			cls.screen_saver_item_key = None
			cls.screen_saver = None
			cls.screen_saver_album_state = None
			cls.media_eq_levels = [0.0, 0.0, 0.0]
			cls.media_eq_last_update = 0.0
			cls.media_eq_visible = False

	@classmethod
	def enter_screen_saver(cls):
		"""Switch to the full-screen screen-saver layout."""
		if cls.mode != 'screen_saver':
			cls.ssd.clear_screen()
			cls.mode = 'screen_saver'
			cls.last_media_key = None
			cls.screen_saver_item_key = None
			cls.screen_saver = None
			cls.screen_saver_album_state = None
			cls.screen_saver_last_frame_at = 0.0

	@classmethod
	def idle_photo_paths(cls):
		"""Return supported user photos without reading their pixel data."""
		if not cls.PHOTO_ALBUM_DIR.is_dir():
			return []
		extensions = {'.jpg', '.jpeg', '.png', '.bmp', '.webp', '.gif'}
		try:
			return sorted(
				(path for path in cls.PHOTO_ALBUM_DIR.iterdir()
				 if path.is_file() and path.suffix.lower() in extensions),
				key=lambda path: path.name.casefold(),
			)
		except OSError:
			return []

	@classmethod
	def random_idle_photo(cls, candidates, previous=None):
		candidates = list(candidates or ())
		if not candidates:
			return None
		if previous is not None and len(candidates) > 1:
			without_previous = [path for path in candidates if path != previous]
			if without_previous:
				candidates = without_previous
		return random.choice(candidates)

	@classmethod
	def screen_saver_item_id(cls, item):
		"""Return a stable, human-readable id shared with the Windows UI."""
		if not item:
			return None
		kind, value = item
		if kind == 'photo':
			return f'photo:{Path(value).name}'
		return f'{kind}:{value}'

	@classmethod
	def screen_saver_items(cls, enabled=None):
		"""Return enabled photos and procedural savers with equal probability."""
		items = [('photo', path) for path in cls.idle_photo_paths()]
		# Each saver is one independent item, just like each photo.
		items.append(('saver', 'starfield'))
		items.append(('saver', 'demo'))
		if cls.album_cache_paths():
			items.append(('saver', 'albums'))
		if enabled is not None:
			items = [item for item in items if enabled.get(cls.screen_saver_item_id(item), False)]
		return items

	@classmethod
	def random_screen_saver_item(cls, candidates, previous=None):
		candidates = list(candidates or ())
		if not candidates:
			return None
		if previous is not None and len(candidates) > 1:
			without_previous = [item for item in candidates if item != previous]
			if without_previous:
				candidates = without_previous
		return random.choice(candidates)

	@classmethod
	def album_cache_paths(cls):
		"""Return cached album covers without loading their pixel data."""
		if not cls.ALBUM_CACHE_DIR.is_dir():
			return []
		try:
			return sorted(
				cls.ALBUM_CACHE_DIR.glob('*.png'),
				key=lambda path: path.name.casefold(),
			)
		except OSError:
			return []

	@staticmethod
	def _album_cache_title(album_path):
		"""Extract the album part from ``artist - album.png``."""
		stem = Path(album_path).stem
		return stem.split(' - ', 1)[1] if ' - ' in stem else stem

	@classmethod
	def _album_art_pixels(cls, album_path):
		cached = cls._read_cached_cover(album_path)
		if cached is None:
			return [
				[False] * cls.ALBUM_CAROUSEL_WIDTH
				for _ in range(cls.ALBUM_CAROUSEL_ART_HEIGHT)
			]
		# Cached covers are 48x48. Downsample once to the carousel's 40px cards.
		return [
			[
				cached[min(47, int(y * 48 / cls.ALBUM_CAROUSEL_ART_HEIGHT))][
					min(47, int(x * 48 / cls.ALBUM_CAROUSEL_WIDTH))
				]
				for x in range(cls.ALBUM_CAROUSEL_WIDTH)
			]
			for y in range(cls.ALBUM_CAROUSEL_ART_HEIGHT)
		]

	@classmethod
	def _album_carousel_next(cls, state):
		previous = state['visible'][-1] if state['visible'] else None
		candidates = [path for path in state['paths'] if path != previous]
		return random.choice(candidates or state['paths'])

	@classmethod
	def _new_album_carousel(cls):
		paths = cls.album_cache_paths()
		if not paths:
			return None
		shuffled = paths[:]
		random.shuffle(shuffled)
		# Keep one extra card just beyond the right edge. It starts becoming
		# visible as soon as the carousel moves, instead of popping in whole.
		visible = [shuffled[index % len(shuffled)] for index in range(4)]
		return {
			'paths': paths,
			'visible': visible,
			'offset': 0.0,
			'art': {},
		}

	@classmethod
	def _draw_carousel_text(cls, pixels, text, x, y):
		font_map = cls.ssd.char_byte_map['6']
		for char in text:
			values = font_map.get(char, font_map.get(' ', []))
			if x >= cls.PHOTO_WIDTH:
				break
			for column, value in enumerate(values):
				pixel_x = x + column
				if not 0 <= pixel_x < cls.PHOTO_WIDTH:
					continue
				for bit in range(8):
					pixel_y = y + bit
					if 0 <= pixel_y < cls.SCREEN_SAVER_VIRTUAL_HEIGHT and value & (1 << bit):
						pixels[pixel_y][pixel_x] = True
			x += len(values) + 1

	@classmethod
	def _album_carousel_frame(cls, state):
		pixels = [[False] * cls.PHOTO_WIDTH for _ in range(cls.SCREEN_SAVER_VIRTUAL_HEIGHT)]
		step = cls.ALBUM_CAROUSEL_WIDTH + cls.ALBUM_CAROUSEL_GAP
		for index, album_path in enumerate(state['visible']):
			x = int(round(index * step - state['offset']))
			if album_path not in state['art']:
				state['art'][album_path] = cls._album_art_pixels(album_path)
			art = state['art'][album_path]
			for y, row in enumerate(art):
				for local_x, pixel in enumerate(row):
					pixel_x = x + local_x
					if 0 <= pixel_x < cls.PHOTO_WIDTH and pixel:
						pixels[y][pixel_x] = True
			title = cls._media_text(
				cls._album_cache_title(album_path),
				cls.ALBUM_CAROUSEL_TITLE_CHARS * 2,
			)
			lines = textwrap.wrap(
				title,
				width=cls.ALBUM_CAROUSEL_TITLE_CHARS,
				break_long_words=True,
			)[:2]
			for line_index, line in enumerate(lines):
				# Virtual y=50 is the first yellow line after the 2px separator.
				cls._draw_carousel_text(pixels, line, x, 50 + line_index * 8)
		return pixels

	@staticmethod
	def _media_text(value, limit):
		# The custom 4x6 font is deliberately ASCII-only. Transliterate Latin
		# accents instead of displaying '?' for Portuguese metadata.
		value = ' '.join(str(value or '').replace('\r', ' ').replace('\n', ' ').split())
		value = unicodedata.normalize('NFKD', value)
		value = ''.join(char for char in value if not unicodedata.combining(char))
		allowed = set('abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789.:,;(*!?\')/- ')
		return ''.join(char if char in allowed else '?' for char in value)[:limit]

	@staticmethod
	def _cache_name_part(value, fallback):
		value = ' '.join(str(value or '').replace('\r', ' ').replace('\n', ' ').split())
		value = unicodedata.normalize('NFKC', value)
		value = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', value)
		value = re.sub(r'\s+', ' ', value).strip().rstrip('.')
		return (value or fallback)[:80]

	@classmethod
	def _photo_cache_path(cls, photo_path):
		if photo_path is None:
			return None
		photo_name = cls._cache_name_part(Path(photo_path).stem, 'Foto desconhecida')
		return cls.PHOTO_CACHE_DIR / f'{photo_name} - {cls.PHOTO_CACHE_VERSION}.png'

	@staticmethod
	def _has_transparency(image):
		"""Return true only when the source has at least one transparent pixel."""
		if 'A' in image.getbands():
			try:
				return image.getchannel('A').getextrema()[0] < 255
			except Exception:
				return True
		return image.info.get('transparency') is not None

	@classmethod
	def _read_cached_photo(cls, cache_path):
		if cache_path is None or not cache_path.is_file():
			return None
		try:
			with Image.open(cache_path) as cached:
				if cached.size != (cls.PHOTO_WIDTH, cls.SCREEN_SAVER_VIRTUAL_HEIGHT):
					# Invalidate cache files generated before the virtual separator
					# existed instead of stretching their old 64px layout.
					return None
				image = ImageOps.fit(
					ImageOps.exif_transpose(cached).convert('1'),
					(cls.PHOTO_WIDTH, cls.SCREEN_SAVER_VIRTUAL_HEIGHT),
					method=Image.Resampling.NEAREST,
					centering=(0.5, 0.5),
				)
				return [
					[bool(image.getpixel((x, y))) for x in range(cls.PHOTO_WIDTH)]
					for y in range(cls.SCREEN_SAVER_VIRTUAL_HEIGHT)
				]
		except Exception:
			return None

	@classmethod
	def _write_cached_photo(cls, cache_path, pixels):
		if cache_path is None:
			return
		try:
			cache_path.parent.mkdir(parents=True, exist_ok=True)
			image = Image.new('1', (cls.PHOTO_WIDTH, cls.SCREEN_SAVER_VIRTUAL_HEIGHT))
			image.putdata([255 if pixel else 0 for row in pixels for pixel in row])
			temporary_path = cache_path.with_name(cache_path.name + '.tmp')
			image.save(temporary_path, format='PNG', optimize=True)
			temporary_path.replace(cache_path)
		except Exception:
			return

	@classmethod
	def _photo_pixels(cls, photo_path):
		cache_path = cls._photo_cache_path(photo_path)
		cached_pixels = cls._read_cached_photo(cache_path)
		if cached_pixels is not None:
			return cached_pixels

		pixels = [[False] * cls.PHOTO_WIDTH for _ in range(cls.SCREEN_SAVER_VIRTUAL_HEIGHT)]
		try:
			with Image.open(photo_path) as source:
				source = ImageOps.exif_transpose(source)
				if cls._has_transparency(source):
					# Transparent artwork is usually a logo/character with important
					# content near the edges. Composite it over black and contain it
					# instead of using ImageOps.fit, which would crop those edges.
					rgba = source.convert('RGBA')
					background = Image.new('RGBA', rgba.size, (0, 0, 0, 255))
					background.alpha_composite(rgba)
					contained = ImageOps.contain(
						background.convert('L'),
						(cls.PHOTO_WIDTH, cls.SCREEN_SAVER_VIRTUAL_HEIGHT),
						method=Image.Resampling.LANCZOS,
					)
					image = Image.new(
						'L',
						(cls.PHOTO_WIDTH, cls.SCREEN_SAVER_VIRTUAL_HEIGHT),
						0,
					)
					image.paste(
						contained,
						((cls.PHOTO_WIDTH - contained.width) // 2, 0),
					)
				else:
					image = ImageOps.fit(
						source.convert('L'),
						(cls.PHOTO_WIDTH, cls.SCREEN_SAVER_VIRTUAL_HEIGHT),
						method=Image.Resampling.LANCZOS,
						centering=(0.5, 0.5),
					)
				image = ImageOps.autocontrast(image, cutoff=1)
				image = ImageEnhance.Contrast(image).enhance(cls.PHOTO_CONTRAST)
				image = image.filter(ImageFilter.GaussianBlur(radius=0.25))
				for y in range(cls.SCREEN_SAVER_VIRTUAL_HEIGHT):
					for x in range(cls.PHOTO_WIDTH):
						level = cls.MEDIA_COVER_BAYER[y % 4][x % 4]
						threshold = 128 + ((level - 7.5) / 15.0) * cls.PHOTO_DITHER_STRENGTH
						pixels[y][x] = image.getpixel((x, y)) >= threshold
			cls._write_cached_photo(cache_path, pixels)
		except Exception:
			# A bad image must not stop telemetry. Leave a blank frame instead.
			return pixels
		return pixels

	@classmethod
	def _screen_saver_output_pixels(cls, virtual_pixels):
		"""Remove the virtual 2px glass separator before the I2C transfer."""
		separator_end = cls.SCREEN_SAVER_SEPARATOR_START + cls.SCREEN_SAVER_SEPARATOR_HEIGHT
		return (
			virtual_pixels[:cls.SCREEN_SAVER_SEPARATOR_START] +
			virtual_pixels[separator_end:]
		)

	@classmethod
	def update_screen_saver(cls, item):
		"""Draw or animate one screen-saver item using the differential buffer."""
		if item is None:
			return False
		kind, value = item
		cls.enter_screen_saver()
		item_key = (kind, str(Path(value).resolve()) if kind == 'photo' else str(value))
		now = time.monotonic()
		item_changed = item_key != cls.screen_saver_item_key
		if item_changed:
			cls.screen_saver_item_key = item_key
			cls.screen_saver_last_frame_at = now
			if kind == 'photo':
				cls.screen_saver = None
				cls.screen_saver_album_state = None
				pixels = cls._screen_saver_output_pixels(cls._photo_pixels(value))
				cls.ssd.draw_bitmap(
					0, 0, cls.PHOTO_WIDTH, cls.PHOTO_HEIGHT,
					pixels,
				)
				return True
			if kind == 'saver' and value == 'starfield':
				cls.screen_saver_album_state = None
				cls.screen_saver = StarfieldSaver(
					width=cls.PHOTO_WIDTH,
					height=cls.SCREEN_SAVER_VIRTUAL_HEIGHT,
				)
				pixels = cls._screen_saver_output_pixels(cls.screen_saver.frame(0.0))
				cls.ssd.draw_bitmap(
					0, 0, cls.PHOTO_WIDTH, cls.PHOTO_HEIGHT,
					pixels,
				)
				return True
			if kind == 'saver' and value == 'albums':
				cls.screen_saver = None
				cls.screen_saver_album_state = cls._new_album_carousel()
				if cls.screen_saver_album_state is None:
					return False
				pixels = cls._screen_saver_output_pixels(
					cls._album_carousel_frame(cls.screen_saver_album_state)
				)
				cls.ssd.draw_bitmap(
					0, 0, cls.PHOTO_WIDTH, cls.PHOTO_HEIGHT,
					pixels,
				)
				return True
			return False

		if kind != 'saver':
			return False
		if now - cls.screen_saver_last_frame_at < cls.SCREEN_SAVER_FRAME_INTERVAL:
			return False
		delta = now - cls.screen_saver_last_frame_at
		cls.screen_saver_last_frame_at = now
		if value == 'albums':
			state = cls.screen_saver_album_state
			if state is None:
				return False
			state['offset'] += cls.ALBUM_CAROUSEL_SPEED * delta
			step = cls.ALBUM_CAROUSEL_WIDTH + cls.ALBUM_CAROUSEL_GAP
			while state['offset'] >= step:
				state['offset'] -= step
				state['visible'].pop(0)
				state['visible'].append(cls._album_carousel_next(state))
			pixels = cls._screen_saver_output_pixels(cls._album_carousel_frame(state))
		else:
			if cls.screen_saver is None:
				return False
			pixels = cls._screen_saver_output_pixels(cls.screen_saver.frame(delta))
		cls.ssd.draw_bitmap(
			0, 0, cls.PHOTO_WIDTH, cls.PHOTO_HEIGHT,
			pixels,
		)
		return True

	@classmethod
	def update_demo(cls, infos):
		"""Render one fake telemetry frame as a screen-saver item."""
		cls.enter_dashboard()
		cls.update(infos)

	@classmethod
	def update_idle_photo(cls, photo_path):
		"""Backward-compatible wrapper for callers using the old name."""
		return cls.update_screen_saver(('photo', photo_path))

	@classmethod
	def _cover_cache_path(cls, artist, album, fallback_album=''):
		# Covers without an album title are intentionally not cached.  Fullscreen
		# players can temporarily omit this metadata, and using the song title as
		# a substitute would create misleading cache entries.
		if not album:
			return None
		artist_part = cls._cache_name_part(artist, 'Artista desconhecido')
		album_part = cls._cache_name_part(album, 'Álbum desconhecido')
		return cls.ALBUM_CACHE_DIR / f'{artist_part} - {album_part}.png'

	@classmethod
	def _cover_cache_stamp(cls, artist, album, fallback_album=''):
		cache_path = cls._cover_cache_path(artist, album, fallback_album)
		if cache_path is None:
			return 0
		try:
			return cache_path.stat().st_mtime_ns
		except OSError:
			return 0

	@classmethod
	def _read_cached_cover(cls, cache_path):
		if cache_path is None or not cache_path.is_file():
			return None
		try:
			with Image.open(cache_path) as cached:
				image = ImageOps.fit(
					ImageOps.exif_transpose(cached).convert('1'),
					(cls.MEDIA_COVER_WIDTH, cls.MEDIA_COVER_HEIGHT),
					method=Image.Resampling.NEAREST,
					centering=(0.5, 0.5),
				)
				return [
					[bool(image.getpixel((x, y))) for x in range(cls.MEDIA_COVER_WIDTH)]
					for y in range(cls.MEDIA_COVER_HEIGHT)
				]
		except Exception:
			return None

	@classmethod
	def _write_cached_cover(cls, cache_path, pixels):
		if cache_path is None:
			return
		try:
			cache_path.parent.mkdir(parents=True, exist_ok=True)
			image = Image.new('1', (cls.MEDIA_COVER_WIDTH, cls.MEDIA_COVER_HEIGHT))
			image.putdata([
				255 if pixel else 0
				for row in pixels
				for pixel in row
			])
			temporary_path = cache_path.with_name(cache_path.name + '.tmp')
			image.save(temporary_path, format='PNG', optimize=True)
			temporary_path.replace(cache_path)
		except Exception:
			# Cache failures must never interrupt telemetry or panel updates.
			return

	@classmethod
	def _cover_pixels(cls, cover, artist='', album='', fallback_album=''):
		cache_path = cls._cover_cache_path(artist, album, fallback_album)
		cached_pixels = cls._read_cached_cover(cache_path)
		if cached_pixels is not None:
			return cached_pixels

		pixels = [[False] * cls.MEDIA_COVER_WIDTH for _ in range(cls.MEDIA_COVER_HEIGHT)]
		if cover:
			try:
				with Image.open(io.BytesIO(cover)) as source:
					# Album covers are normally square, but fitting instead of stretching
					# also handles banners and thumbnails without distorting them.
					image = ImageOps.fit(
						ImageOps.exif_transpose(source).convert('L'),
						(cls.MEDIA_COVER_WIDTH, cls.MEDIA_COVER_HEIGHT),
						method=Image.Resampling.LANCZOS,
						centering=(0.5, 0.5),
					)
					# Normalize covers from different services before reducing them to
					# one bit.  The tiny blur removes single-pixel compression noise.
					image = ImageOps.autocontrast(image, cutoff=1)
					image = ImageEnhance.Contrast(image).enhance(cls.MEDIA_COVER_CONTRAST)
					image = image.filter(ImageFilter.GaussianBlur(radius=0.35))
					bayer = cls.MEDIA_COVER_BAYER
					for y in range(cls.MEDIA_COVER_HEIGHT):
						for x in range(cls.MEDIA_COVER_WIDTH):
							# Ordered dithering is regular and repeatable: darker areas stay
							# clean while mid-tones gain detail without random speckles.
							level = bayer[y % 4][x % 4]
							threshold = 128 + ((level - 7.5) / 15.0) * cls.MEDIA_COVER_DITHER_STRENGTH
							pixels[y][x] = image.getpixel((x, y)) >= threshold
				cls._write_cached_cover(cache_path, pixels)
				return pixels
			except Exception:
				pass

		# A small outlined placeholder is preferable to stale art when a player
		# exposes metadata without a thumbnail.
		for y in range(cls.MEDIA_COVER_HEIGHT):
			for x in range(cls.MEDIA_COVER_WIDTH):
				pixels[y][x] = x in (0, cls.MEDIA_COVER_WIDTH - 1) or y in (0, cls.MEDIA_COVER_HEIGHT - 1)
		return pixels

	@classmethod
	def _update_media_equalizer(cls, active, audio_levels=None):
		"""Animate three small bars without creating an audio/I2C backlog.

		Pear exposes the current song metadata, but not a spectrum.  The bars are
		therefore a lightweight visual activity indicator.  Their targets move
		smoothly, while the falling edge uses a stronger gravity value so the bars
		fall naturally instead of jumping between random heights.
		"""
		now = time.monotonic()
		if not active:
			if not cls.media_eq_visible and not any(cls.media_eq_levels):
				return
			cls.media_eq_levels = [0.0, 0.0, 0.0]
			cls.media_eq_visible = False
			cls.ssd.draw_bitmap(
				cls.MEDIA_EQ_COLUMN, cls.MEDIA_EQ_FRAME_TOP,
				cls.MEDIA_EQ_WIDTH, cls.MEDIA_EQ_FRAME_HEIGHT,
				cls._equalizer_pixels(),
			)
			return

		if now - cls.media_eq_last_update < cls.MEDIA_EQ_UPDATE_SECONDS:
			return
		delta = now - cls.media_eq_last_update if cls.media_eq_last_update else 0.02
		cls.media_eq_last_update = now
		delta = min(0.25, max(0.01, delta))

		for index, level in enumerate(cls.media_eq_levels):
			if audio_levels is not None and index < len(audio_levels):
				target = max(0.0, min(1.0, float(audio_levels[index])))
			else:
				# Keep a visual fallback if the optional WASAPI meter is not
				# installed or the output device is temporarily unavailable.
				target = 0.18 + 0.72 * (0.5 + 0.5 * math.sin(now * (4.2 + index * 0.7) + index * 1.9))
			if target > level:
				level = min(target, level + cls.MEDIA_EQ_RISE_SPEED * delta)
			else:
				level = max(target, level - cls.MEDIA_EQ_GRAVITY * delta)
			cls.media_eq_levels[index] = level

		pixels = cls._equalizer_pixels()
		for level, offset in zip(cls.media_eq_levels, cls.MEDIA_EQ_BAR_OFFSETS):
			bar_height = cls.MEDIA_EQ_FRAME_HEIGHT - 2
			height = min(bar_height, int(round(level * bar_height)))
			if height <= 0:
				continue
			start_y = cls.MEDIA_EQ_FRAME_HEIGHT - 1 - height
			for y in range(start_y, cls.MEDIA_EQ_FRAME_HEIGHT - 1):
				for x in range(offset, offset + cls.MEDIA_EQ_BAR_WIDTH):
					pixels[y][x] = True
		cls.ssd.draw_bitmap(
			cls.MEDIA_EQ_COLUMN, cls.MEDIA_EQ_FRAME_TOP,
			cls.MEDIA_EQ_WIDTH, cls.MEDIA_EQ_FRAME_HEIGHT, pixels
		)
		cls.media_eq_visible = True

	@classmethod
	def _equalizer_pixels(cls):
		"""Create the stable top/bottom amplitude reference lines."""
		pixels = [[False] * cls.MEDIA_EQ_WIDTH for _ in range(cls.MEDIA_EQ_FRAME_HEIGHT)]
		pixels[0] = [True] * cls.MEDIA_EQ_WIDTH
		pixels[-1] = [True] * cls.MEDIA_EQ_WIDTH
		return pixels

	@classmethod
	def update_media(cls, media, audio_levels=None):
		"""Render cover art plus metadata only when the current track changes."""
		cls.enter_media()
		media = media or {'available': False}
		cover = media.get('cover')
		# Keep the complete metadata for cache keys. Display strings are
		# intentionally truncated later to fit the OLED and must never be reused
		# to look up the cache, otherwise the frame key changes on every loop.
		artist_value = media.get('artist', '')
		album_value = media.get('album', '')
		title_value = media.get('title', '')
		# Only a real album title is eligible for the cover cache.  The song
		# title is deliberately not used as a substitute here.
		cache_album_value = album_value
		cover_hash = hashlib.sha1(cover).hexdigest() if cover else ''
		key = (
			bool(media.get('available')), title_value, artist_value, album_value,
			cover_hash,
			cls._cover_cache_stamp(artist_value, album_value, cache_album_value),
		)
		eq_active = bool(media.get('available')) and (
			bool(media.get('playing')) or audio_levels is not None
		)
		if key == cls.last_media_key:
			cls._update_media_equalizer(
				eq_active,
				audio_levels=audio_levels,
			)
			return

		cls.ssd.clear_screen()
		cls.ssd.draw_bitmap(
			0, 0, cls.MEDIA_COVER_WIDTH, cls.MEDIA_COVER_HEIGHT,
			cls._cover_pixels(cover, artist_value, album_value, cache_album_value),
		)
		if media.get('available'):
			# The artist and title occupy the two bottom rows.  Use the left part
			# of the right column for the album and reserve its far-right edge for
			# the three playback activity bars.
			# Limit by the available six lines, not by one line.  Truncating to
			# MEDIA_ALBUM_WIDTH before wrapping was silently cutting album names.
			display_album = cls._media_text(album_value, cls.MEDIA_ALBUM_WIDTH * 6)
			album_lines = textwrap.wrap(display_album, width=cls.MEDIA_ALBUM_WIDTH, break_long_words=True)[:6]
			for page, line in enumerate(album_lines):
				cls.ssd.write_screen(page, line, cls.MEDIA_INFO_COLUMN, cls.MEDIA_INFO_WIDTH)
			display_artist = cls._media_text(artist_value, cls.MEDIA_TITLE_WIDTH)
			music = cls._media_text(media.get('title'), cls.MEDIA_TITLE_WIDTH)
		else:
			cls.ssd.write_screen(1, 'NO MEDIA', cls.MEDIA_INFO_COLUMN, cls.MEDIA_INFO_WIDTH)
			display_artist = ''
			music = 'NO MEDIA'

		# Keep the two bottom rows independent: artist above, song below.
		cls.ssd.write_screen(6, display_artist, 0, 128)
		cls.ssd.write_screen(7, music, 0, 128)
		# _cover_pixels may have just created the cache file. Store its new mtime
		# so the next media poll does not redraw the same cover unnecessarily.
		cls.last_media_key = key[:-1] + (
			cls._cover_cache_stamp(artist_value, album_value, cache_album_value),
		)
		cls._update_media_equalizer(
			eq_active,
			audio_levels=audio_levels,
		)

	@classmethod
	def recalculate_values(cls, max_rpm, high_rpm_percentage=7, high_rpm_percentage_steps=3):
		max_rpm = max(1, int(max_rpm))
		high_rpm_percentage = max(0, min(100, float(high_rpm_percentage)))
		high_rpm_percentage_steps = max(0, float(high_rpm_percentage_steps))
		cls.rpm_shift_light = int(max_rpm * (1 - high_rpm_percentage / 100))
		cls.rpm_shift_light_step = max(1, int(max_rpm * (high_rpm_percentage_steps / 100)))

	@classmethod
	def set_rpm(cls, rpm, max_rpm):
		max_rpm = max(1, int(max_rpm))
		rpm = max(0, int(rpm))
		if cls.last_rpm != (rpm, max_rpm):
			cls.ssd.horizontal_bar(cls.RPM_PAGE, 18, 109, rpm / max_rpm)
			cls.last_rpm = (rpm, max_rpm)

	@classmethod
	def set_speed(cls, speed, force=False):
		speed = int(speed)
		if force or speed != cls.last_speed:
			cls.ssd.write_screen(cls.SPEED_PAGE, '{:3d}'.format(speed), 1, 33, 13, 'b')
			cls.last_speed = speed

	@classmethod
	def set_max_speed(cls, speed, reset=False):
		if reset:
			cls.last_max_speed = -1
			cls.max_speed_pending = None
			cls.max_speed_last_draw = 0.0
		speed = int(speed)
		if speed > cls.last_max_speed:
			cls.last_max_speed = speed
			# Keep only the newest observed peak.  This is a state slot, not an
			# I2C write queue, so acceleration cannot create backlog.
			cls.max_speed_pending = speed

		now = time.monotonic()
		if cls.max_speed_pending is not None and (
			cls.max_speed_last_draw == 0.0 or
			now - cls.max_speed_last_draw >= cls.MAX_SPEED_REFRESH_SECONDS
		):
			cls.ssd.write_screen(cls.SPEED_PAGE, '{:3d}'.format(cls.max_speed_pending), 64, 33, 13, 'b')
			cls.max_speed_pending = None
			cls.max_speed_last_draw = now

	@classmethod
	def set_tires(cls, front_left, front_right, rear_left, rear_right, blink_percent=0):
		values = [int(front_left), int(front_right), int(rear_left), int(rear_right)]
		for index, temperature in enumerate(values):
			value_changed = temperature != cls.last_tire_temp[index]
			if not value_changed and not blink_percent:
				continue
			page, text_column, bar_column = cls.tire_display_position[index]
			if value_changed:
				# Clear the complete old text footprint first. This also removes a
				# possible fourth digit left by an earlier value such as 1390.
				cls.ssd.clear_region(page, text_column, 20)
				text = '{:3d}'.format(temperature)
				cls.ssd.write_screen(page, text, text_column, 16)
			cls.ssd.horizontal_bar(page, bar_column, 8, temperature / cls.max_break_temp, blink_percent)
			cls.last_tire_temp[index] = temperature

	@classmethod
	def set_distance(cls, distance, percent):
		distance = float(distance)
		percent = max(0, min(100, int(percent)))
		if distance != cls.last_driven_distance:
			cls.ssd.write_screen(cls.TRACK_PAGE, '{:3.1f}'.format(distance), 1, 22)
			cls.last_driven_distance = distance
		if percent != cls.last_driven_percent:
			cls.ssd.horizontal_bar(cls.TRACK_PAGE, 35, 60, percent / 100)
			cls.last_driven_percent = percent

	@classmethod
	def set_track_length(cls, track_length):
		track_length = float(track_length)
		if track_length != cls.last_track_length:
			cls.ssd.write_screen(cls.TRACK_PAGE, '{:3.1f}'.format(track_length), 96, 20)
			cls.last_track_length = track_length

	@classmethod
	def set_race_time(cls, current_time, best_time=0, finished=False):
		"""Render one large live/final time in the free middle-left area."""
		seconds = max(0.0, float(best_time if finished and best_time else current_time))
		total_tenths = int(round(seconds * 10))
		minutes, remainder = divmod(total_tenths, 600)
		whole_seconds, tenth = divmod(remainder, 10)
		main_text = f'{minutes:02d}:{whole_seconds:02d}'
		decimal_text = f'.{tenth}' if finished else ''
		state = (main_text, decimal_text)
		if state == cls.last_race_time:
			return

		cls.ssd.write_screen(cls.TIME_PAGE, main_text, cls.TIME_COLUMN, 55, 13, 'b')
		cls.ssd.clear_region(cls.TIME_DECIMAL_PAGE, cls.TIME_DECIMAL_COLUMN, 10)
		if decimal_text:
			# Put the compact suffix one page lower and close to the last digit.
			cls.ssd.write_screen(
				cls.TIME_DECIMAL_PAGE, decimal_text,
				cls.TIME_DECIMAL_COLUMN, 10
			)
		cls.last_race_time = state

	@classmethod
	def set_lap_count(cls, completed_laps, total_laps):
		"""Show X / Y above the time only for races with multiple laps."""
		total_laps = int(total_laps)
		if total_laps > 1:
			text = f'{max(0, int(completed_laps))} / {total_laps}'
		else:
			text = ''
		if text == cls.last_lap_count:
			return
		cls.ssd.clear_region(cls.TIME_PAGE - 1, cls.TIME_COLUMN, 55)
		if text:
			cls.ssd.write_screen(cls.TIME_PAGE - 1, text, cls.TIME_COLUMN, 55)
		cls.last_lap_count = text

	@classmethod
	def set_shiftlight(cls, rpm):
		state = False
		if rpm >= cls.rpm_shift_light + 2 * cls.rpm_shift_light_step:
			if cls.flickr_delay < cls.FRAMES_DELAY:
				state = bool(cls.last_shiftlight_state)
				cls.flickr_delay += 1
			else:
				state = not bool(cls.last_shiftlight_state)
				cls.flickr_delay = 0
		elif rpm >= cls.rpm_shift_light + cls.rpm_shift_light_step:
			state = True
			cls.flickr_delay = 0
		if state != cls.last_shiftlight_state:
			cls.ssd.set_display_mode(state)
			cls.last_shiftlight_state = state

	@classmethod
	def update(cls, infos, tire_blink_percent=0, high_rpm_percentage=7, high_rpm_percentage_steps=3):
		cls.recalculate_values(
			infos.get('max_rpm', 0), high_rpm_percentage, high_rpm_percentage_steps
		)
		cls.set_rpm(infos.get('rpm', 0), infos.get('max_rpm', 1))
		cls.set_speed(infos.get('speed', 0))
		cls.set_max_speed(infos.get('max_speed', 0))
		cls.set_tires(
			infos.get('break_temp_fl', 0), infos.get('break_temp_fr', 0),
			infos.get('break_temp_rl', 0), infos.get('break_temp_rr', 0),
			blink_percent=tire_blink_percent
		)
		cls.set_distance(infos.get('distance_driven', 0), infos.get('percent_distance', 0))
		cls.set_track_length(infos.get('track_length', 0))
		cls.set_lap_count(
			infos.get('completed_laps', 0),
			infos.get('total_laps', 0)
		)
		cls.set_race_time(
			infos.get('lap_time', 0),
			infos.get('best_lap_time', 0),
			infos.get('race_finished', False)
		)
		cls.set_shiftlight(infos.get('rpm', 0))

	@classmethod
	def flush(cls, max_bytes=192, max_runs=16, time_budget_ms=4.0):
		return cls.ssd.flush(max_bytes=max_bytes, max_runs=max_runs, time_budget_ms=time_budget_ms)

	@classmethod
	def flush_screen_saver_frame(cls):
		"""Finish the current saver frame before another one is generated."""
		if cls.ssd is None:
			return {'sent_bytes': 0, 'pending_bytes': 0, 'error': None}
		result = {'sent_bytes': 0, 'pending_bytes': cls.ssd.pending_bytes(), 'error': None}
		while cls.ssd.pending_bytes():
			result = cls.ssd.flush(
				max_bytes=1024,
				max_runs=128,
				time_budget_ms=1000,
			)
			if result.get('error') or result.get('sent_bytes', 0) <= 0:
				break
		return result

	@classmethod
	def pending_bytes(cls):
		return 0 if cls.ssd is None else cls.ssd.pending_bytes()
