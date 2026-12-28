"""Optional Logitech G923 input for the WAD Doom mode.

SDL/Pygame is used only as a joystick reader.  The game keeps its normal
keyboard path, so the wheel is an additional input device and not a
requirement for starting Doom.
"""

from __future__ import annotations

import os
import time


try:
	# SDL normally only reports controller changes while its event queue is
	# pumped. This also allows the wheel to be read while the console is focused.
	os.environ.setdefault('SDL_JOYSTICK_ALLOW_BACKGROUND_EVENTS', '1')
	import pygame
except ImportError:
	pygame = None


class G923Input:
	"""Read a G923 as normalized analog controls and edge-triggered buttons."""

	def __init__(
		self,
		name_hint='G923',
		steering_axis=0,
		accelerator_axis=1,
		brake_axis=2,
		accelerator_invert=True,
		brake_invert=True,
		steering_invert=False,
		steering_deadzone=0.04,
		steering_saturation=0.20,
		pedal_deadzone=0.03,
		fire_button=2,
		use_button=1,
		gear_up_button=4,
		gear_down_button=5,
		menu_button=6,
		hat_index=0,
		dpad_up_button=11,
		dpad_down_button=12,
		dpad_left_button=13,
		dpad_right_button=14,
		debug=False,
	):
		self.joystick = None
		self.name = ''
		self.steering_axis = int(steering_axis)
		self.accelerator_axis = int(accelerator_axis)
		self.brake_axis = int(brake_axis)
		self.accelerator_invert = bool(accelerator_invert)
		self.brake_invert = bool(brake_invert)
		self.steering_invert = bool(steering_invert)
		self.steering_deadzone = max(0.0, min(0.5, float(steering_deadzone)))
		self.steering_saturation = max(self.steering_deadzone + 0.01, min(1.0, float(steering_saturation)))
		self.pedal_deadzone = max(0.0, min(0.5, float(pedal_deadzone)))
		self.fire_button = int(fire_button)
		self.use_button = int(use_button)
		self.gear_up_button = int(gear_up_button)
		self.gear_down_button = int(gear_down_button)
		self.menu_button = int(menu_button)
		self.hat_index = int(hat_index)
		self.dpad_up_button = int(dpad_up_button)
		self.dpad_down_button = int(dpad_down_button)
		self.dpad_left_button = int(dpad_left_button)
		self.dpad_right_button = int(dpad_right_button)
		self.debug = bool(debug)
		self.previous_buttons = set()
		self.previous_dpad = (0, 0)
		self.pedal_rest = {}
		self.next_debug = 0.0

		if pygame is None:
			print('DOOM volante: pygame nao instalado; teclado continua disponivel')
			return
		try:
			pygame.init()
			pygame.joystick.init()
			wanted = str(name_hint or '').lower()
			fallback = None
			for index in range(pygame.joystick.get_count()):
				candidate = pygame.joystick.Joystick(index)
				candidate.init()
				candidate_name = candidate.get_name() or ''
				if wanted and wanted not in candidate_name.lower():
					# Some G923/DirectInput combinations are exposed by SDL as a
					# generic "Controller". Its large axis/button count is a useful
					# safe fallback when it is the only wheel-like device present.
					if (
						fallback is None and
						candidate.get_numaxes() >= 10 and
						candidate.get_numbuttons() >= 10
					):
						fallback = candidate
					continue
				self.joystick = candidate
				self.name = candidate_name
				break
			if self.joystick is None and fallback is not None:
				self.joystick = fallback
				self.name = fallback.get_name() or 'Controller'
				print('DOOM volante: usando dispositivo SDL generico como G923')
			if self.joystick is None:
				print('DOOM volante: G923 nao encontrado; teclado continua disponivel')
			else:
				print(
					f'DOOM volante: {self.name} | '
					f'eixos={self.joystick.get_numaxes()} '
					f'botoes={self.joystick.get_numbuttons()} '
					f'hats={self.joystick.get_numhats()}'
				)
		except Exception as exc:
			print(f'DOOM volante: falha ao inicializar: {exc}')
			self.joystick = None

	@property
	def available(self):
		return self.joystick is not None

	@staticmethod
	def _clamp(value, low=0.0, high=1.0):
		return max(low, min(high, float(value)))

	def _axis(self, index, default=0.0):
		if not self.available or index < 0 or index >= self.joystick.get_numaxes():
			return default
		try:
			return self._clamp(self.joystick.get_axis(index), -1.0, 1.0)
		except Exception:
			return default

	def _button(self, index):
		if not self.available or index < 0 or index >= self.joystick.get_numbuttons():
			return False
		try:
			return bool(self.joystick.get_button(index))
		except Exception:
			return False

	def _steering(self):
		value = self._axis(self.steering_axis)
		if self.steering_invert:
			value = -value
		magnitude = abs(value)
		if magnitude <= self.steering_deadzone:
			return 0.0
		# A G923 has roughly 450 degrees from centre to lock. A 0.20 raw
		# fraction therefore represents about 90 degrees and is the maximum
		# steering input; the remaining physical rotation is ignored.
		magnitude = (magnitude - self.steering_deadzone) / (self.steering_saturation - self.steering_deadzone)
		return self._clamp(magnitude, -1.0, 1.0) * (1.0 if value >= 0 else -1.0)

	def _pedal(self, axis, invert):
		raw = self._axis(axis)
		# DirectInput/SDL drivers expose pedals in two common ways: an axis
		# resting at -1/+1, or a centered 0 axis. Capture the initial released
		# position and handle both without making the user hold a pedal at launch.
		rest = self.pedal_rest.setdefault(axis, raw)
		if abs(rest) > 0.6:
			value = ((rest - raw) if rest > 0 else (raw - rest)) / 2.0
		else:
			delta = raw - rest
			value = -delta if invert else delta
		if value <= self.pedal_deadzone:
			return 0.0
		return self._clamp((value - self.pedal_deadzone) / (1.0 - self.pedal_deadzone))

	def _accelerator(self):
		return self._pedal(self.accelerator_axis, self.accelerator_invert)

	def _brake(self):
		return self._pedal(self.brake_axis, self.brake_invert)

	def _dpad(self):
		"""Return the D-pad as (horizontal, vertical), each in -1..1."""
		hat_x = 0
		hat_y = 0
		if self.hat_index >= 0 and self.hat_index < self.joystick.get_numhats():
			hat_x, hat_y = self.joystick.get_hat(self.hat_index)
			return int(hat_x), int(hat_y)
		# Some DirectInput/SDL combinations expose the POV as four buttons.
		# The G923 mapping used by the generic 15-button Controller is:
		# up=11, down=12, left=13, right=14.
		if self._button(self.dpad_left_button):
			hat_x = -1
		elif self._button(self.dpad_right_button):
			hat_x = 1
		if self._button(self.dpad_up_button):
			hat_y = 1
		elif self._button(self.dpad_down_button):
			hat_y = -1
		return hat_x, hat_y

	def poll(self):
		"""Return active, steering, forward/reverse pedals, mask and events."""
		if not self.available:
			return False, 0.0, 0.0, 0.0, 0, ()
		try:
			pygame.event.pump()
			steering = self._steering()
			throttle = self._accelerator()
			reverse = self._brake()
			mask = 16 if self._button(self.fire_button) else 0
			hat_x, hat_y = self._dpad()
			if hat_x < 0:
				mask |= 64  # strafe left
			elif hat_x > 0:
				mask |= 128  # strafe right

			current_dpad = (int(hat_x), int(hat_y))
			previous_dpad = self.previous_dpad
			self.previous_dpad = current_dpad

			current_buttons = {
				button for button in (
					self.use_button, self.gear_up_button, self.gear_down_button,
					self.menu_button,
				) if self._button(button)
			}
			pressed = current_buttons - self.previous_buttons
			self.previous_buttons = current_buttons
			events = []
			if self.use_button in pressed:
				events.append('use')
			if self.gear_up_button in pressed:
				events.append('cycle_next')
			if self.gear_down_button in pressed:
				events.append('cycle_previous')
			if self.menu_button in pressed:
				events.append('menu')
			# D-pad presses are edge-triggered for menu navigation. During normal
			# gameplay only the horizontal component above becomes strafe input.
			if current_dpad != previous_dpad:
				if hat_y > 0:
					events.append('menu_up')
				elif hat_y < 0:
					events.append('menu_down')
				if hat_x < 0:
					events.append('menu_left')
				elif hat_x > 0:
					events.append('menu_right')

			if self.debug:
				now = time.monotonic()
				if now >= self.next_debug:
					axes = [round(self._axis(i), 3) for i in range(self.joystick.get_numaxes())]
					print(f'DOOM volante: axes={axes} steer={steering:.2f} accel={throttle:.2f} hat={hat_x}')
					self.next_debug = now + 0.25
			return True, steering, throttle, reverse, mask, tuple(events)
		except Exception as exc:
			print(f'DOOM volante: leitura interrompida: {exc}')
			self.joystick = None
			return False, 0.0, 0.0, 0.0, 0, ()

	def close(self):
		if self.joystick is not None:
			try:
				self.joystick.quit()
			except Exception:
				pass
		self.joystick = None
		if pygame is not None:
			try:
				pygame.joystick.quit()
			except Exception:
				pass
