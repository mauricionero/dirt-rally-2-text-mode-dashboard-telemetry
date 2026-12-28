"""Lightweight Windows output-audio meter for the media OLED layout.

The meter uses WASAPI loopback through SoundCard.  It continuously replaces a
single three-value snapshot; it never queues audio blocks and never touches the
I2C thread.  If the optional dependency or the current output device is not
available, callers can keep their visual fallback animation.
"""

import threading
import time


try:
	import numpy as np
	import soundcard as sc
	AUDIO_METER_AVAILABLE = True
except ImportError:
	np = None
	sc = None
	AUDIO_METER_AVAILABLE = False


class WindowsAudioMeter:
	"""Capture the default Windows output through WASAPI loopback."""

	SAMPLE_RATE = 44100
	BLOCK_SIZE = 1024
	# The tuple order is also the OLED order: bass, mid, treble. Keep the
	# windows focused so each bar represents a more meaningful part of music.
	BANDS = ((40.0, 60.0), (250.0, 1200.0), (3000.0, 9000.0))
	BEAT_BAND = (40.0, 50.0)
	# Only the final 30% of the normalized band drives the LEDs.
	BEAT_GATE = 0.80

	def __init__(self, sample_rate=SAMPLE_RATE, block_size=BLOCK_SIZE):
		self.sample_rate = int(sample_rate)
		self.block_size = int(block_size)
		self.latest = None
		self.last_error = None
		self.stop_event = threading.Event()
		self.active_event = threading.Event()
		self.thread = None
		self.lock = threading.Lock()
		self._beat_serial = 0
		self._last_beat_at = 0.0
		self._peak_levels = [0.08, 0.08, 0.08]
		self._previous_bass_spectrum = None
		self._flux_baseline = 0.0
		self._flux_peak = 0.0
		self._beat_peak_level = 0.08
		self._beat_level = 0.0
		self._last_sample_at = 0.0
		self._fft_size = None
		self._fft_window = None
		self._frequencies = None
		self._band_masks = None
		self._beat_mask = None
		if AUDIO_METER_AVAILABLE:
			self._prepare_fft(self.block_size)

	@property
	def available(self):
		return AUDIO_METER_AVAILABLE

	@property
	def levels(self):
		"""Return the newest (low, mid, high) levels without waiting."""
		with self.lock:
			return self.latest

	@property
	def beat_serial(self):
		"""Monotonic beat counter; reading it never waits for audio capture."""
		with self.lock:
			return self._beat_serial

	@property
	def beat_level(self):
		"""Full normalized 0..1 intensity of the 40..80 Hz band."""
		with self.lock:
			return self._beat_level

	@property
	def beat_led_level(self):
		"""Remap only the 70..100% input range to the LED's 0..100% range."""
		with self.lock:
			level = self._beat_level
		return max(0.0, min(1.0, (level - self.BEAT_GATE) / (1.0 - self.BEAT_GATE)))

	@property
	def output_active(self):
		"""Whether the newest loopback block contains meaningful output audio."""
		with self.lock:
			levels = self.latest
			last_sample_at = self._last_sample_at
		if levels is None or time.monotonic() - last_sample_at > 0.75:
			return False
		# The normalized levels are intentionally conservative: quiet music still
		# counts as activity, while the normal sound-card noise floor does not.
		return max(levels, default=0.0) >= 0.08

	def reset_dynamics(self):
		"""Start level/beat normalization again for a newly detected song."""
		self._peak_levels = [0.08, 0.08, 0.08]
		self._last_beat_at = 0.0
		self._previous_bass_spectrum = None
		self._flux_baseline = 0.0
		self._flux_peak = 0.0
		self._beat_peak_level = 0.08
		with self.lock:
			self._beat_level = 0.0

	def _prepare_fft(self, size):
		self._fft_size = int(size)
		self._fft_window = np.hanning(self._fft_size)
		self._frequencies = np.fft.rfftfreq(self._fft_size, 1.0 / self.sample_rate)
		self._band_masks = tuple(
			(self._frequencies >= low) & (self._frequencies < high)
			for low, high in self.BANDS
		)
		self._beat_mask = (
			(self._frequencies >= self.BEAT_BAND[0]) &
			(self._frequencies <= self.BEAT_BAND[1])
		)

	def start(self):
		if not AUDIO_METER_AVAILABLE:
			self.last_error = RuntimeError('soundcard/numpy ausente')
			return
		if self.thread and self.thread.is_alive():
			return
		self.stop_event.clear()
		self.active_event.set()
		self.thread = threading.Thread(target=self._run, name='windows-audio-meter', daemon=True)
		self.thread.start()

	def set_active(self, active):
		"""Capture only while the OLED is in media mode."""
		if active:
			self.active_event.set()
		else:
			self.active_event.clear()
			with self.lock:
				self.latest = None
				self._last_sample_at = 0.0

	def stop(self):
		self.stop_event.set()
		if self.thread and self.thread.is_alive():
			self.thread.join(timeout=1.0)

	def _find_default_loopback(self):
		speaker = sc.default_speaker()
		if speaker is None:
			raise RuntimeError('nenhum dispositivo de audio padrao')

		loopbacks = [
			microphone for microphone in sc.all_microphones(include_loopback=True)
			if getattr(microphone, 'isloopback', False)
		]
		for microphone in loopbacks:
			if microphone.name == speaker.name:
				return microphone
		for microphone in loopbacks:
			if speaker.name in microphone.name or microphone.name in speaker.name:
				return microphone
		raise RuntimeError(f'loopback nao encontrado para {speaker.name}')

	def _run(self):
		while not self.stop_event.is_set():
			if not self.active_event.wait(0.25):
				continue
			try:
				loopback = self._find_default_loopback()
				channels = int(loopback.channels)
				if channels < 2:
					raise RuntimeError('loopback tem menos de dois canais')

				# WASAPI can report garbage for a single-channel capture. Read the
				# first two channels and reduce them to mono in Python.
				with loopback.recorder(
					samplerate=self.sample_rate,
					channels=[0, 1],
					blocksize=self.block_size,
				) as recorder:
					while not self.stop_event.is_set():
						# Release WASAPI as soon as a supported game is detected.
						# The previous loop kept recording and then discarded every
						# block, competing with the telemetry/curses thread for CPU.
						if not self.active_event.wait(0.25):
							break
						data = recorder.record(numframes=self.block_size)
						levels = self._measure(data)
						if levels is not None:
							# Replace the snapshot.  Deliberately do not queue it.
							with self.lock:
								self.latest = levels
								self._last_sample_at = time.monotonic()
				self.last_error = None
			except Exception as exc:
				self.last_error = exc
				# A device can disappear when headphones/Bluetooth are changed.
				# Retry slowly without disturbing the telemetry loop.
				self.stop_event.wait(2.0)

	def _measure(self, data):
		try:
			data = np.asarray(data, dtype=np.float32)
			if data.ndim == 1:
				mono = data
			else:
				mono = data[:, :2].mean(axis=1)
			if mono.size < 256:
				return None

			if mono.size != self._fft_size:
				self._prepare_fft(mono.size)
			spectrum = np.abs(np.fft.rfft(mono * self._fft_window))
			beat_spectrum = spectrum[self._beat_mask] * 2.0 / mono.size
			if self._previous_bass_spectrum is None:
				flux = 0.0
			else:
				flux = float(np.mean(np.maximum(beat_spectrum - self._previous_bass_spectrum, 0.0)))
			self._previous_bass_spectrum = beat_spectrum
			raw_levels = []
			for band_mask in self._band_masks:
				band = spectrum[band_mask]
				if band.size == 0:
					raw_levels.append(0.0)
					continue
				amplitude = float(np.sqrt(np.mean(band * band)) * 2.0 / mono.size)
				decibels = 20.0 * np.log10(max(amplitude, 1e-6))
				# -62 dB is treated as silence and -20 dB as full scale.
				raw_levels.append(float(np.clip((decibels + 62.0) / 42.0, 0.0, 1.0)))

			# Normalize against the highest peak seen in this song. Do not decay
			# this reference: otherwise a quiet passage amplifies the sound-card
			# noise and makes the LEDs float. reset_dynamics() clears it when the
			# track changes. The 25% headroom prevents constant clipping.
			levels = []
			for index, raw_level in enumerate(raw_levels):
				peak = self._peak_levels[index]
				peak = max(raw_level, peak)
				self._peak_levels[index] = peak
				reference = max(peak * 1.25, 0.10)
				levels.append(float(np.clip(raw_level / reference, 0.0, 1.0)))

			# The physical LEDs use only deep bass. This level is continuous, so
			# they follow the intensity of a kick instead of always climbing to 5.
			beat_amplitude = float(np.sqrt(np.mean(beat_spectrum * beat_spectrum))) if beat_spectrum.size else 0.0
			beat_decibels = 20.0 * np.log10(max(beat_amplitude, 1e-6))
			raw_beat_level = float(np.clip((beat_decibels + 62.0) / 42.0, 0.0, 1.0))
			# Keep the bass reference for the entire track. A decaying reference
			# would turn quiet-section noise into apparent beats.
			self._beat_peak_level = max(raw_beat_level, self._beat_peak_level)
			# The current song peak is the 100% reference. The LED gate is
			# applied separately by beat_led_level.
			beat_reference = max(self._beat_peak_level, 0.10)
			beat_level = float(np.clip(raw_beat_level / beat_reference, 0.0, 1.0))
			with self.lock:
				self._beat_level = beat_level

			# Spectral flux detects new energy entering the bass band. It is more
			# reliable for kick drums than comparing an absolute volume threshold.
			now = time.monotonic()
			self._flux_baseline = self._flux_baseline * 0.94 + flux * 0.06
			# Match the same per-track behavior for spectral-flux beat detection.
			self._flux_peak = max(flux, self._flux_peak)
			flux_threshold = max(self._flux_baseline * 2.2, self._flux_peak * 0.45, 1e-7)
			bass_present = raw_levels[0] >= max(self._peak_levels[0] * 0.25, 0.06)
			if beat_level >= self.BEAT_GATE and flux > flux_threshold and now - self._last_beat_at >= 0.18:
				with self.lock:
					self._beat_serial += 1
				self._last_beat_at = now
			return tuple(levels)
		except Exception:
			return None
