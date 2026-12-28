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
		self._metadata_track_key = None
		self._known_album = ''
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

	def _stabilize_media_metadata(self, media):
		"""Keep late/incomplete API responses from making the OLED flicker."""
		if not media or not media.get('available'):
			return media
		track_key = media.get('video_id') or (
			media.get('title', ''), media.get('artist', '')
		)
		if track_key != self._metadata_track_key:
			self._metadata_track_key = track_key
			self._known_album = ''
		if media.get('album'):
			self._known_album = str(media['album'])
		elif self._known_album:
			media['album'] = self._known_album
		return media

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
		if pear_media is None:
			return await self._read_winrt_media()
		if pear_media.get('album'):
			return self._stabilize_media_metadata(pear_media)

		# YouTube Music Desktop can omit the album while its fullscreen player is
		# active. Ask Windows for the same current track only in that case, then
		# merge the missing fields back into the Pear response.
		winrt_media = await self._read_winrt_media()
		if winrt_media and winrt_media.get('available'):
			pear_video_id = pear_media.get('video_id')
			winrt_video_id = winrt_media.get('video_id')
			same_title_artist = (
				pear_media.get('title', '').strip().casefold() ==
				winrt_media.get('title', '').strip().casefold() and
				pear_media.get('artist', '').strip().casefold() ==
				winrt_media.get('artist', '').strip().casefold()
			)
			if (
				pear_video_id and winrt_video_id and pear_video_id == winrt_video_id
			) or same_title_artist:
				for key in ('album', 'cover', 'duration', 'elapsed'):
					if pear_media.get(key) in (None, '') and winrt_media.get(key) not in (None, ''):
						pear_media[key] = winrt_media[key]
		return self._stabilize_media_metadata(pear_media)

	async def _read_winrt_media(self):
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
		album = next(
			(
				getattr(properties, name, None)
				for name in ('album_title', 'album', 'album_name', 'collection_name')
				if getattr(properties, name, None) not in (None, '')
			),
			'',
		)
		return self._stabilize_media_metadata({
			'available': True,
			'title': str(getattr(properties, 'title', '') or ''),
			'artist': str(getattr(properties, 'artist', '') or ''),
			'album': str(album or ''),
			'app': str(getattr(session, 'source_app_user_model_id', '') or ''),
			'playing': str(status).upper().endswith('PLAYING'),
			'cover': thumbnail,
		})

	def _read_pear_media(self):
		"""Read Pear Desktop's optional localhost API without WinRT permissions."""
		best_media = None
		for url in self.pear_urls:
			try:
				payload = json.loads(self._pear_request(url).decode('utf-8'))
				media = self._normalize_pear_media(payload)
				if media is not None:
					if best_media is None:
						best_media = media
					# The v2 state endpoint can initially omit the album while
					# the legacy track endpoint already has it. Keep trying the
					# remaining configured endpoints in that case.
					if media.get('album'):
						if best_media is not media:
							for key, value in best_media.items():
								if media.get(key) in (None, '') and value not in (None, ''):
									media[key] = value
						return media
			except (urllib.error.URLError, TimeoutError, OSError, ValueError, json.JSONDecodeError):
				continue
		return best_media

	def _normalize_pear_media(self, payload):
		if not isinstance(payload, dict):
			return None
		# The classic YouTube Music Desktop Companion Server returns:
		# {"player": {...}, "track": {...}}. Newer Pear API versions return
		# the track fields at the top level. Normalize both shapes here so the
		# display code stays independent of the media source.
		player = payload.get('player') if isinstance(payload.get('player'), dict) else payload
		track_sources = []
		# Legacy responses use ``track``; v2 responses use ``video``. If both
		# are present, merge them field by field instead of letting an incomplete
		# video object hide the complete legacy track metadata.
		for track_key in ('track', 'video', 'song', 'currentSong', 'current_song', 'media'):
			candidate = payload.get(track_key)
			if isinstance(candidate, dict):
				track_sources.append(candidate)
		if isinstance(player.get('track'), dict) and player['track'] not in track_sources:
			track_sources.append(player['track'])
		if isinstance(player.get('song'), dict) and player['song'] not in track_sources:
			track_sources.append(player['song'])
		if not track_sources:
			track_sources.append(payload)
		track = track_sources[0]
		get_value = lambda source, *keys: next(
			(source.get(key) for key in keys if source.get(key) not in (None, '')),
			None,
		) if isinstance(source, dict) else None

		def text_value(value, *nested_keys):
			"""Extract text from either a scalar or Pear's nested metadata object."""
			if isinstance(value, dict):
				value = get_value(value, *nested_keys, 'title', 'name', 'value')
			return str(value or '')

		def source_value(*keys):
			for source in track_sources:
				value = get_value(source, *keys)
				if value not in (None, ''):
					return value
			return None

		title = text_value(source_value('title', 'songTitle', 'name'))
		artist = text_value(source_value('artist', 'author', 'artistName'))
		album_value = source_value(
			'album', 'albumTitle', 'album_title', 'albumName', 'album_name',
			'collection', 'collectionName', 'collection_name',
		)
		album = text_value(album_value)
		if not title and not artist:
			return None

		paused = get_value(player, 'isPaused', 'paused')
		if paused is None:
			paused = get_value(payload, 'isPaused', 'paused')
		playing = get_value(player, 'isPlaying', 'playing')
		if playing is None:
			playing = get_value(payload, 'isPlaying', 'playing')
		if paused is None and playing is None:
			# Companion Server v2 uses numeric player.trackState:
			# 0=paused, 1=playing, 2=buffering, -1=unknown.
			track_state = get_value(player, 'trackState', 'track_state')
			if track_state is None:
				track_state = get_value(payload, 'trackState', 'track_state')
			if track_state is not None:
				playing = str(track_state).strip().lower() in ('1', '2', 'playing', 'buffering')
		# Pear's paused flag is the most direct state. Handle string values too;
		# bool('false') would incorrectly report the player as active forever.
		if paused is not None:
			playing = not self._as_bool(paused)
		elif playing is not None:
			playing = self._as_bool(playing)

		cover_url = source_value('cover', 'imageSrc', 'imageUrl', 'thumbnail', 'thumbnailUrl', 'artworkUrl')
		if not cover_url:
			for source in track_sources:
				thumbnails = get_value(source, 'thumbnails', 'artwork', 'artworks')
				if isinstance(thumbnails, list):
					for thumbnail in thumbnails:
						if isinstance(thumbnail, dict):
							cover_url = get_value(thumbnail, 'url', 'src', 'imageUrl')
							if cover_url:
								break
				elif isinstance(thumbnails, dict):
					cover_url = get_value(thumbnails, 'url', 'src', 'imageUrl')
				if cover_url:
					break
		cover = self._get_pear_cover(str(cover_url or ''))
		return {
			'available': True,
			'title': title,
			'artist': artist,
			'album': album,
			'app': 'Pear Desktop',
			# None means that this endpoint supplied metadata but no playback
			# state. Do not turn that into False: a missing state must not make
			# the main loop alternate between media and idle mode.
			'playing': None if playing is None else bool(playing),
			'video_id': str(source_value('videoId', 'id') or ''),
			'elapsed': player.get('seekbarCurrentPosition', track.get('elapsedSeconds')),
			'duration': source_value('duration', 'songDuration', 'durationSeconds'),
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
