"""High-level layout for the small 128x64 SSD1306 dashboard."""

import hashlib
import io
import math
import textwrap
import time
import unicodedata

from PIL import Image, ImageEnhance, ImageFilter, ImageOps

from ssd1306 import Ssd1306Driver


class MiniDisplay:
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
	MEDIA_INFO_COLUMN = 53
	MEDIA_INFO_WIDTH = 75
	MEDIA_TITLE_WIDTH = 25
	MEDIA_ALBUM_WIDTH = 13
	# Keep page 0 free for the first album line. The bars use five pages below it.
	MEDIA_EQ_COLUMN = 120
	MEDIA_EQ_TOP = 8
	MEDIA_EQ_WIDTH = 8
	MEDIA_EQ_HEIGHT = 40
	MEDIA_EQ_BAR_OFFSETS = (0, 3, 6)
	MEDIA_EQ_BAR_WIDTH = 2
	# Zero means: update on every available media-loop iteration. The loop
	# itself is bounded by MEDIA_REFRESH_INTERVAL in telemetry_read.
	MEDIA_EQ_UPDATE_SECONDS = 0.0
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
	mode = 'dashboard'
	last_media_key = None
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
			cls.media_eq_levels = [0.0, 0.0, 0.0]
			cls.media_eq_last_update = 0.0
			cls.media_eq_visible = False

	@staticmethod
	def _media_text(value, limit):
		# The custom 4x6 font is deliberately ASCII-only. Transliterate Latin
		# accents instead of displaying '?' for Portuguese metadata.
		value = ' '.join(str(value or '').replace('\r', ' ').replace('\n', ' ').split())
		value = unicodedata.normalize('NFKD', value)
		value = ''.join(char for char in value if not unicodedata.combining(char))
		allowed = set('abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789.:,;(*!?\')/- ')
		return ''.join(char if char in allowed else '?' for char in value)[:limit]

	@classmethod
	def _cover_pixels(cls, cover):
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
				cls.MEDIA_EQ_COLUMN, cls.MEDIA_EQ_TOP, cls.MEDIA_EQ_WIDTH, cls.MEDIA_EQ_HEIGHT,
				[[False] * cls.MEDIA_EQ_WIDTH for _ in range(cls.MEDIA_EQ_HEIGHT)],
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

		pixels = [[False] * cls.MEDIA_EQ_WIDTH for _ in range(cls.MEDIA_EQ_HEIGHT)]
		for level, offset in zip(cls.media_eq_levels, cls.MEDIA_EQ_BAR_OFFSETS):
			height = min(cls.MEDIA_EQ_HEIGHT, int(round(level * (cls.MEDIA_EQ_HEIGHT - 1))))
			if height <= 0:
				continue
			start_y = cls.MEDIA_EQ_HEIGHT - height
			for y in range(start_y, cls.MEDIA_EQ_HEIGHT):
				for x in range(offset, offset + cls.MEDIA_EQ_BAR_WIDTH):
					pixels[y][x] = True
		cls.ssd.draw_bitmap(
			cls.MEDIA_EQ_COLUMN, cls.MEDIA_EQ_TOP, cls.MEDIA_EQ_WIDTH, cls.MEDIA_EQ_HEIGHT, pixels
		)
		cls.media_eq_visible = True

	@classmethod
	def update_media(cls, media, audio_levels=None):
		"""Render cover art plus metadata only when the current track changes."""
		cls.enter_media()
		media = media or {'available': False}
		cover = media.get('cover')
		cover_hash = hashlib.sha1(cover).hexdigest() if cover else ''
		key = (
			bool(media.get('available')),
			media.get('title', ''), media.get('artist', ''), media.get('album', ''),
			cover_hash,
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
		cls.ssd.draw_bitmap(0, 0, cls.MEDIA_COVER_WIDTH, cls.MEDIA_COVER_HEIGHT, cls._cover_pixels(cover))
		if media.get('available'):
			# The artist and title occupy the two bottom rows.  Use the left part
			# of the right column for the album and reserve its far-right edge for
			# the three playback activity bars.
			album = cls._media_text(media.get('album'), cls.MEDIA_ALBUM_WIDTH)
			album_lines = textwrap.wrap(album, width=cls.MEDIA_ALBUM_WIDTH, break_long_words=True)[:6]
			for page, line in enumerate(album_lines):
				cls.ssd.write_screen(page, line, cls.MEDIA_INFO_COLUMN, cls.MEDIA_INFO_WIDTH)
			artist = cls._media_text(media.get('artist'), cls.MEDIA_TITLE_WIDTH)
			music = cls._media_text(media.get('title'), cls.MEDIA_TITLE_WIDTH)
		else:
			cls.ssd.write_screen(1, 'NO MEDIA', cls.MEDIA_INFO_COLUMN, cls.MEDIA_INFO_WIDTH)
			artist = ''
			music = 'NO MEDIA'

		# Keep the two bottom rows independent: artist above, song below.
		cls.ssd.write_screen(6, artist, 0, 128)
		cls.ssd.write_screen(7, music, 0, 128)
		cls.last_media_key = key
		cls._update_media_equalizer(
			eq_active,
			audio_levels=audio_levels,
		)

	@classmethod
	def recalculate_values(cls, max_rpm):
		max_rpm = max(1, int(max_rpm))
		cls.rpm_shift_light = int(max_rpm * (1 - 7 / 100))
		cls.rpm_shift_light_step = max(1, int(max_rpm * (3 / 100)))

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
	def update(cls, infos, tire_blink_percent=0):
		cls.recalculate_values(infos.get('max_rpm', 0))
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
	def pending_bytes(cls):
		return 0 if cls.ssd is None else cls.ssd.pending_bytes()
