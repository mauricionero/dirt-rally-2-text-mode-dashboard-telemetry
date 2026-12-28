"""Windows current-media reader used when no supported game is running.

The Windows Global System Media Transport Controls API is optional.  When the
binding is not installed, the rest of the dashboard keeps working and simply
reports that no media information is available.
"""

import asyncio
import ctypes
import base64
import json
import sys
import threading
import urllib.error
import urllib.request


try:
	try:
		# Current PyWinRT projection, split by Windows SDK namespace.
		from winrt.windows.media.control import (
			GlobalSystemMediaTransportControlsSessionManager,
		)
		MEDIA_BACKEND = 'winrt'
	except ImportError:
		# Compatibility with the older winsdk package already used by this
		# project. Both projections expose the same WinRT API surface here.
		from winsdk.windows.media.control import (
			GlobalSystemMediaTransportControlsSessionManager,
		)
		MEDIA_BACKEND = 'winsdk'
	MEDIA_API_AVAILABLE = True
except ImportError:
	GlobalSystemMediaTransportControlsSessionManager = None
	MEDIA_BACKEND = None
	MEDIA_API_AVAILABLE = False


class MediaProvider:
	"""Polls Windows' current media session without blocking the telemetry loop."""

	POLL_INTERVAL_SECONDS = 1.0

	def __init__(self, poll_interval=POLL_INTERVAL_SECONDS, pear_urls=(), pear_token=''):
		self.poll_interval = float(poll_interval)
		self.pear_urls = tuple(pear_urls)
		self.pear_token = str(pear_token or '')
		self.pear_cover_url = None
		self.pear_cover = None
		self.latest = None
		self.last_error = None
		self.stop_event = threading.Event()
		self.thread = None

	def start(self):
		# The local YouTube Music/Pear API does not need WinRT. Keep polling it
		# even when the optional Windows media bindings are not installed.
		if not MEDIA_API_AVAILABLE and not self.pear_urls:
			self.latest = {'available': False, 'reason': 'winsdk ausente'}
			return
		if self.thread and self.thread.is_alive():
			return
		self.stop_event.clear()
		self.thread = threading.Thread(target=self._run, name='windows-media', daemon=True)
		self.thread.start()

	def stop(self):
		self.stop_event.set()
		if self.thread and self.thread.is_alive():
			self.thread.join(timeout=1.0)

	@staticmethod
	def _as_bool(value):
		if isinstance(value, str):
			return value.strip().lower() in ('1', 'true', 'yes', 'on', 'playing')
		return bool(value)

	def _pear_url_for(self, source_url, action):
		marker = '/api/v1/'
		if marker in source_url:
			return source_url.split(marker, 1)[0] + marker + action
		return source_url.rstrip('/') + '/' + action

	def _pear_request(self, url, method='GET'):
		headers = {'Accept': 'application/json'}
		if self.pear_token:
			headers['Authorization'] = f'Bearer {self.pear_token}'
		request = urllib.request.Request(
			url,
			data=b'' if method != 'GET' else None,
			headers=headers,
			method=method,
		)
		with urllib.request.urlopen(request, timeout=0.5) as response:
			return response.read()

	def pear_control(self, action):
		"""Send a control command to Pear Desktop's API server.

		The API uses POST commands. In particular, explicit ``play`` and
		``pause`` are more reliable than guessing a toggle from a stale media
		state, while ``toggle-play`` is kept available for callers that want it.
		"""
		action = {
			'play_pause': 'toggle-play',
			'toggle': 'toggle-play',
			'previous': 'previous',
			'next': 'next',
			'play': 'play',
			'pause': 'pause',
		}.get(str(action).lower())
		if action is None:
			return False
		for song_url in self.pear_urls:
			try:
				self._pear_request(self._pear_url_for(song_url, action), method='POST')
				return True
			except (urllib.error.URLError, TimeoutError, OSError):
				continue
		return False

	def play_pause(self):
		"""Resume when paused and pause when playing, using explicit commands."""
		# Refresh once before deciding. A one-second polling interval can
		# otherwise make a quick external button press act on the previous state.
		media = self._read_pear_media() or self.latest or {}
		if media.get('available'):
			self.latest = media
		if media.get('available'):
			return self.pear_control('pause' if media.get('playing') else 'play')
		return self.pear_control('play_pause')

	def _run(self):
			# WinRT objects are accessed from this worker, not Tk's UI thread.
			# Explicitly join the Windows multithreaded apartment before using the
			# legacy winsdk projection.
			com_initialized = False
			if sys.platform == 'win32':
				try:
					ole32 = ctypes.WinDLL('ole32')
					result = ole32.CoInitializeEx(None, 0x0)  # COINIT_MULTITHREADED
					com_initialized = result in (0, 1)  # S_OK or S_FALSE
				except Exception:
					pass
			try:
				while not self.stop_event.is_set():
					try:
						self.latest = asyncio.run(self._read_current_media())
						self.last_error = None
					except Exception as exc:
						self.last_error = exc
						# Do not replace a valid track with a transient API error.
						if self.latest is None:
							self.latest = {'available': False, 'reason': str(exc)}
					self.stop_event.wait(self.poll_interval)
			finally:
				if com_initialized:
					try:
						ole32.CoUninitialize()
					except Exception:
						pass

	async def _read_current_media(self):
		pear_media = self._read_pear_media()
		if pear_media is not None:
			return pear_media
		if not MEDIA_API_AVAILABLE:
			return {'available': False, 'reason': 'winsdk ausente'}

		manager = await GlobalSystemMediaTransportControlsSessionManager.request_async()
		session = manager.get_current_session()
		if session is None:
			# Some players register a session but are not selected as Windows'
			# current session. Prefer a playing/paused session in that case.
			for candidate in manager.get_sessions() or ():
				playback = candidate.get_playback_info()
				status = str(getattr(playback, 'playback_status', '')).upper()
				if status.endswith('PLAYING') or status.endswith('PAUSED'):
					session = candidate
					break
		if session is None:
			return {'available': False}

		properties = await session.try_get_media_properties_async()
		if properties is None:
			return {'available': False}

		playback = session.get_playback_info()
		status = getattr(playback, 'playback_status', None)
		thumbnail = await self._read_thumbnail(properties.thumbnail)
		return {
			'available': True,
			'title': str(getattr(properties, 'title', '') or ''),
			'artist': str(getattr(properties, 'artist', '') or ''),
			'album': str(getattr(properties, 'album_title', '') or ''),
			'app': str(getattr(session, 'source_app_user_model_id', '') or ''),
			'playing': str(status).upper().endswith('PLAYING'),
			'cover': thumbnail,
		}

	def _read_pear_media(self):
		"""Read Pear Desktop's optional localhost API without WinRT permissions."""
		for url in self.pear_urls:
			try:
				payload = json.loads(self._pear_request(url).decode('utf-8'))
				media = self._normalize_pear_media(payload)
				if media is not None:
					return media
			except (urllib.error.URLError, TimeoutError, OSError, ValueError, json.JSONDecodeError):
				continue
		return None

	def _normalize_pear_media(self, payload):
		if not isinstance(payload, dict):
			return None
		# The classic YouTube Music Desktop Companion Server returns:
		# {"player": {...}, "track": {...}}. Newer Pear API versions return
		# the track fields at the top level. Normalize both shapes here so the
		# display code stays independent of the media source.
		track = payload.get('track') if isinstance(payload.get('track'), dict) else payload
		player = payload.get('player') if isinstance(payload.get('player'), dict) else payload
		get_value = lambda source, *keys: next(
			(source.get(key) for key in keys if source.get(key) not in (None, '')),
			None,
		)
		title = str(get_value(track, 'title', 'songTitle', 'name') or '')
		artist = str(get_value(track, 'artist', 'author', 'artistName') or '')
		album = str(get_value(track, 'album', 'albumTitle') or '')
		if not title and not artist:
			return None

		paused = get_value(player, 'isPaused', 'paused')
		if paused is None:
			paused = get_value(payload, 'isPaused', 'paused')
		playing = get_value(player, 'isPlaying', 'playing')
		if playing is None:
			playing = get_value(payload, 'isPlaying', 'playing')
		# Pear's paused flag is the most direct state. Handle string values too;
		# bool('false') would incorrectly report the player as active forever.
		if paused is not None:
			playing = not self._as_bool(paused)
		elif playing is not None:
			playing = self._as_bool(playing)

		cover_url = get_value(track, 'cover', 'imageSrc', 'imageUrl', 'thumbnail', 'thumbnailUrl', 'artworkUrl')
		cover = self._get_pear_cover(str(cover_url or ''))
		return {
			'available': True,
			'title': title,
			'artist': artist,
			'album': album,
			'app': 'Pear Desktop',
			'playing': bool(playing),
			'video_id': str(track.get('videoId') or track.get('id') or ''),
			'elapsed': player.get('seekbarCurrentPosition', track.get('elapsedSeconds')),
			'duration': track.get('duration', track.get('songDuration')),
			'cover': cover,
		}

	def _get_pear_cover(self, cover_url):
		if not cover_url:
			return None
		if cover_url == self.pear_cover_url:
			return self.pear_cover
		try:
			if cover_url.startswith('data:image/'):
				encoded = cover_url.split(',', 1)[1]
				cover = base64.b64decode(encoded)
			else:
				request = urllib.request.Request(cover_url, headers={'User-Agent': 'NRS-Rally-Dashboard'})
				with urllib.request.urlopen(request, timeout=1.0) as response:
					cover = response.read(4 * 1024 * 1024 + 1)
				if len(cover) > 4 * 1024 * 1024:
					cover = None
		except (urllib.error.URLError, TimeoutError, OSError, ValueError):
			cover = None
		self.pear_cover_url = cover_url
		self.pear_cover = cover
		return cover

	async def _read_thumbnail(self, thumbnail_reference):
		if thumbnail_reference is None:
			return None
		try:
			if MEDIA_BACKEND == 'winrt':
				from winrt.windows.storage.streams import DataReader
			else:
				from winsdk.windows.storage.streams import DataReader

			stream = await thumbnail_reference.open_read_async()
			reader = DataReader(stream)
			size = int(stream.size)
			if size <= 0 or size > 4 * 1024 * 1024:
				reader.close()
				return None
			await reader.load_async(size)
			buffer = reader.read_buffer(size)
			data = bytes(buffer)
			reader.close()
			return data
		except Exception:
			# Some players expose metadata but do not provide artwork.  That is a
			# normal case, not a reason to disable the media mode.
			return None
