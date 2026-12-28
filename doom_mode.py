"""Small playable Doom-style raycaster for the 128x64 OLED.

This is intentionally a self-contained first mode: it does not need a WAD or
an external game window.  It provides the same kind of low-resolution 3D
movement needed to validate the OLED/CH341 path.  A later adapter can replace
the renderer with doomgeneric while keeping the display and keyboard loop.
"""

import ctypes
import math
import time
from ctypes import wintypes


try:
	import msvcrt
except ImportError:
	msvcrt = None


class _ConsoleCoord(ctypes.Structure):
	_fields_ = [('X', ctypes.c_short), ('Y', ctypes.c_short)]


class _ConsoleKeyEvent(ctypes.Structure):
	_fields_ = [
		('bKeyDown', wintypes.BOOL),
		('wRepeatCount', wintypes.WORD),
		('wVirtualKeyCode', wintypes.WORD),
		('wVirtualScanCode', wintypes.WORD),
		('UnicodeChar', wintypes.WCHAR),
		('dwControlKeyState', wintypes.DWORD),
	]


class _ConsoleMouseEvent(ctypes.Structure):
	_fields_ = [
		('dwMousePosition', _ConsoleCoord),
		('dwButtonState', wintypes.DWORD),
		('dwControlKeyState', wintypes.DWORD),
		('dwEventFlags', wintypes.DWORD),
	]


class _ConsoleEventUnion(ctypes.Union):
	_fields_ = [('KeyEvent', _ConsoleKeyEvent), ('MouseEvent', _ConsoleMouseEvent)]


class _ConsoleInputRecord(ctypes.Structure):
	_fields_ = [('EventType', wintypes.WORD), ('Event', _ConsoleEventUnion)]


class WindowsConsoleInput:
	"""Read keyboard and mouse events directly from the Windows console."""

	ENABLE_PROCESSED_INPUT = 0x0001
	ENABLE_LINE_INPUT = 0x0002
	ENABLE_ECHO_INPUT = 0x0004
	ENABLE_EXTENDED_FLAGS = 0x0080
	ENABLE_QUICK_EDIT_MODE = 0x0040
	ENABLE_MOUSE_INPUT = 0x0010
	MOUSE_MOVED = 0x0001
	LEFT_ALT_PRESSED = 0x0002
	RIGHT_ALT_PRESSED = 0x0001
	VK_UP = 0x26
	VK_DOWN = 0x28
	VK_LEFT = 0x25
	VK_RIGHT = 0x27

	def __init__(self):
		self.handle = None
		self.user32 = None
		self.old_mode = None
		self.last_mouse_x = None
		self._held_counts = {}
		self._physical_actions = {}
		self._last_keydown_new = False
		self._one_shots = []
		self._mouse_dx = 0
		self._mouse_turn_budget = 0.0
		try:
			self.user32 = ctypes.windll.user32
			kernel32 = ctypes.windll.kernel32
			self.kernel32 = kernel32
			self.handle = kernel32.GetStdHandle(-10)  # STD_INPUT_HANDLE
			mode = wintypes.DWORD()
			if not kernel32.GetConsoleMode(self.handle, ctypes.byref(mode)):
				self.handle = None
			else:
				self.old_mode = mode.value
				# Doom uses keyboard and the wheel only. Do not enable console mouse
				# capture: the terminal remains a normal mouse surface while playing.
				new_mode = (
					mode.value |
					self.ENABLE_EXTENDED_FLAGS
				) & ~(
					self.ENABLE_QUICK_EDIT_MODE |
					self.ENABLE_LINE_INPUT |
					self.ENABLE_ECHO_INPUT |
					self.ENABLE_MOUSE_INPUT
				)
				kernel32.SetConsoleMode(self.handle, new_mode)
		except Exception:
			self.handle = None
			self.user32 = None

	@property
	def available(self):
		return self.handle is not None

	def close(self):
		if self.handle is not None and self.old_mode is not None:
			try:
				self.kernel32.SetConsoleMode(self.handle, self.old_mode)
			except Exception:
				pass
		self.handle = None

	@staticmethod
	def _action_for_key(key):
		"""Return the logical action for a KEY_EVENT record.

		The console gives us both a virtual-key code and a Unicode character.
		Using the virtual-key code for arrows and the character for the printable
		keys makes this work with an ordinary Portuguese/US Windows keyboard
		without depending on a terminal library.
		"""
		vk = int(key.wVirtualKeyCode)
		char = key.UnicodeChar.lower() if key.UnicodeChar else ''
		if vk == WindowsConsoleInput.VK_UP:
			return 'forward'
		if vk == WindowsConsoleInput.VK_DOWN:
			return 'back'
		if vk == WindowsConsoleInput.VK_LEFT:
			alt = bool(key.dwControlKeyState & (WindowsConsoleInput.LEFT_ALT_PRESSED | WindowsConsoleInput.RIGHT_ALT_PRESSED))
			return 'strafe_left' if alt else 'turn_left'
		if vk == WindowsConsoleInput.VK_RIGHT:
			alt = bool(key.dwControlKeyState & (WindowsConsoleInput.LEFT_ALT_PRESSED | WindowsConsoleInput.RIGHT_ALT_PRESSED))
			return 'strafe_right' if alt else 'turn_right'
		if vk in (0x57,):
			return 'forward'
		if char == 'w':
			return 'forward'
		if vk in (0x53,):
			return 'back'
		if char == 's':
			return 'back'
		if vk in (0x41,):
			return 'strafe_left'
		if char == 'a':
			return 'strafe_left'
		if vk in (0x44,):
			return 'strafe_right'
		if char == 'd':
			return 'strafe_right'
		if vk in (0xBC,) or char == ',':
			return 'strafe_left'
		if vk in (0xBE,) or char == '.':
			return 'strafe_right'
		if vk in (0x20,) or char == ' ':
			return 'use'
		if vk in (0x11, 0xA2, 0xA3):
			return 'fire'
		if vk in (0x10, 0xA0, 0xA1):
			return 'sprint'
		if char == 'e':
			return 'use'
		if vk in (0x46,) or char == 'f':
			return 'fire'
		if vk == 0x1B:
			return 'escape'
		if vk in (0x51,) or char == 'q':
			return 'quit'
		return None

	@staticmethod
	def _duum_key(key):
		"""Translate a console key event to Duum's portable key callback."""
		vk = int(key.wVirtualKeyCode)
		scan = {
			WindowsConsoleInput.VK_UP: 1,
			WindowsConsoleInput.VK_DOWN: 2,
			WindowsConsoleInput.VK_RIGHT: 3,
			WindowsConsoleInput.VK_LEFT: 4,
		}.get(vk, 0)
		if scan:
			return 0, scan, False
		char = key.UnicodeChar
		uni = ord(char.lower()) if char else (27 if vk == 0x1B else 0)
		ctrl = bool(key.dwControlKeyState & 0x000C)  # left/right CTRL
		# Printable keys must not carry their hardware scan code here: Duum
		# reserves scans 1..4 for the four arrow directions. For example, the
		# physical scan code of the key '1' is 2 and would otherwise look like
		# the Down arrow instead of weapon 1.
		return uni, 0, ctrl

	def _set_held(self, action, pressed):
		if not action or action == 'quit':
			return
		if pressed:
			self._held_counts[action] = self._held_counts.get(action, 0) + 1
		else:
			count = self._held_counts.get(action, 0) - 1
			if count > 0:
				self._held_counts[action] = count
			else:
				self._held_counts.pop(action, None)

	def _update_key_state(self, key):
		"""Update held state once per physical key, ignoring typematic repeats."""
		# Some terminal hosts leave VK at zero for printable input; in that
		# case the Unicode character distinguishes W, A, S and D.
		physical = int(key.wVirtualKeyCode)
		if physical == 0:
			physical = ('scan', int(key.wVirtualScanCode) or key.UnicodeChar.lower())
		action = self._action_for_key(key)
		if key.bKeyDown:
			self._last_keydown_new = physical not in self._physical_actions
			if physical not in self._physical_actions:
				self._physical_actions[physical] = action
				self._set_held(action, True)
		else:
			self._last_keydown_new = False
			previous = self._physical_actions.pop(physical, action)
			self._set_held(previous, False)
		return action

	def _consume_windows_records(self):
		"""Drain all currently queued records without ever blocking."""
		if not self.available:
			return
		available = wintypes.DWORD()
		while self.kernel32.GetNumberOfConsoleInputEvents(self.handle, ctypes.byref(available)) and available.value:
			record = _ConsoleInputRecord()
			read = wintypes.DWORD()
			if not self.kernel32.ReadConsoleInputW(self.handle, ctypes.byref(record), 1, ctypes.byref(read)):
				break
			if record.EventType == 1:  # KEY_EVENT
				key = record.Event.KeyEvent
				action = self._update_key_state(key)
				if key.bKeyDown and self._last_keydown_new:
					self._one_shots.append(self._duum_key(key))
					if action == 'quit':
						self._one_shots.append(('quit',))
				else:
					# _update_key_state already removed this physical key.
					pass
			elif record.EventType == 2:  # MOUSE_EVENT
				mouse = record.Event.MouseEvent
				if mouse.dwEventFlags & self.MOUSE_MOVED:
					if self.last_mouse_x is not None:
						self._mouse_dx += int(mouse.dwMousePosition.X - self.last_mouse_x)
					self.last_mouse_x = int(mouse.dwMousePosition.X)
				# The button state is a held state, not just a click event.
				if mouse.dwButtonState & 0x0001:
					self._held_counts['fire_mouse'] = 1
				else:
					self._held_counts.pop('fire_mouse', None)

	def _mask_from_held(self):
		mask = 0
		for action, bit in {
			'forward': 1,
			'back': 2,
			'turn_right': 4,
			'turn_left': 8,
			'fire': 16,
			'use': 32,
			'strafe_left': 64,
			'strafe_right': 128,
			'fire_mouse': 16,
			'sprint': 256,
		}.items():
			if self._held_counts.get(action, 0):
				mask |= bit
		return mask

	def _async_key_down(self, virtual_key):
		if self.user32 is None:
			return False
		try:
			return bool(int(self.user32.GetAsyncKeyState(virtual_key)) & 0x8000)
		except Exception:
			return False

	def _async_mask(self):
		"""Read gameplay keys directly from Windows, independent of the console.

		The console event queue remains responsible for text-like one-shot keys
		(menu, weapons and future cheat-code input). Movement is a held state, so
		GetAsyncKeyState is a better source and also works when the script was
		launched from an IDE or a terminal host that does not expose key-up events.
		"""
		if self.user32 is None:
			return None
		mask = 0
		if self._async_key_down(0x57) or self._async_key_down(self.VK_UP):
			mask |= 1
		if self._async_key_down(0x53) or self._async_key_down(self.VK_DOWN):
			mask |= 2
		alt = self._async_key_down(0x12)
		if self._async_key_down(self.VK_RIGHT):
			mask |= 128 if alt else 4
		if self._async_key_down(self.VK_LEFT):
			mask |= 64 if alt else 8
		if self._async_key_down(0x41) or self._async_key_down(0xBC):
			mask |= 64
		if self._async_key_down(0x44) or self._async_key_down(0xBE):
			mask |= 128
		if (self._async_key_down(0x46) or
				self._async_key_down(0x11) or
				self._async_key_down(0xA2) or
				self._async_key_down(0xA3) or
				self._async_key_down(0x01)):
			mask |= 16
		if (self._async_key_down(0x10) or
				self._async_key_down(0xA0) or
				self._async_key_down(0xA1)):
			mask |= 256
		if self._async_key_down(0x20):
			mask |= 32
		return mask

	def poll_state(self):
		"""Return ``(held_mask, one_shots, mouse_dx)`` for a game frame.

		The input queue is drained once per frame.  No key repeats are needed:
		key-down and key-up records keep movement held exactly while the key is
		held, which is the behavior expected by a real game loop.
		"""
		self._consume_windows_records()
		one_shots = tuple(self._one_shots)
		self._one_shots.clear()
		mouse_dx = self._mouse_dx
		self._mouse_dx = 0
		async_mask = self._async_mask()
		mask = self._mask_from_held() if async_mask is None else async_mask
		return mask, one_shots, mouse_dx

	def next_mouse_turn_mask(self, mouse_dx):
		"""Convert console-cell mouse movement to a few smooth turn frames."""
		self._mouse_turn_budget += max(-12.0, min(12.0, mouse_dx * 0.75))
		if self._mouse_turn_budget >= 1.0:
			self._mouse_turn_budget -= 1.0
			return 4  # turn right
		if self._mouse_turn_budget <= -1.0:
			self._mouse_turn_budget += 1.0
			return 8  # turn left
		return 0

	def read_events(self):
		if not self.available:
			return ()
		events = []
		available = wintypes.DWORD()
		while self.kernel32.GetNumberOfConsoleInputEvents(self.handle, ctypes.byref(available)) and available.value:
			record = _ConsoleInputRecord()
			read = wintypes.DWORD()
			if not self.kernel32.ReadConsoleInputW(self.handle, ctypes.byref(record), 1, ctypes.byref(read)):
				break
			if record.EventType == 1:  # KEY_EVENT
				key = record.Event.KeyEvent
				self._update_key_state(key)
				if not key.bKeyDown:
					continue
				alt_pressed = bool(key.dwControlKeyState & (self.LEFT_ALT_PRESSED | self.RIGHT_ALT_PRESSED))
				if key.wVirtualKeyCode == self.VK_UP:
					events.append('forward')
				elif key.wVirtualKeyCode == self.VK_DOWN:
					events.append('back')
				elif key.wVirtualKeyCode == self.VK_LEFT:
					events.append('strafe_left' if alt_pressed else 'turn_left')
				elif key.wVirtualKeyCode == self.VK_RIGHT:
					events.append('strafe_right' if alt_pressed else 'turn_right')
				else:
					char = key.UnicodeChar.lower()
					events.append({
						'w': 'forward',
						's': 'back',
						'a': 'strafe_left',
						'd': 'strafe_right',
						',': 'strafe_left',
						'.': 'strafe_right',
						' ': 'fire',
						'q': 'quit',
						'\x1b': 'quit',
					}.get(char))
			elif record.EventType == 2:  # MOUSE_EVENT
				mouse = record.Event.MouseEvent
				if mouse.dwEventFlags & self.MOUSE_MOVED:
					if self.last_mouse_x is not None:
						delta_x = mouse.dwMousePosition.X - self.last_mouse_x
						if delta_x:
							events.append(('mouse_turn', delta_x))
					self.last_mouse_x = mouse.dwMousePosition.X
				elif mouse.dwButtonState & 0x0001:  # left button
					events.append('fire')
			return tuple(event for event in events if event is not None)

		return tuple(event for event in events if event is not None)


class DoomMode:
	WIDTH = 128
	HEIGHT = 64
	FPS = 24
	FOV = math.radians(68.0)
	MOVE_STEP = 0.22
	TURN_STEP = math.radians(12.0)
	FLASH_FRAMES = 3
	VSYNC_MAX_FLUSH_PASSES = 4
	VSYNC_FLUSH_BUDGET_MS = 30.0

	MAP = (
		'################',
		'#..............#',
		'#..####..###...#',
		'#..#..........##',
		'#..#..##..##...#',
		'#.....#........#',
		'###.#.####..#..#',
		'#...#......##..#',
		'#..###..#......#',
		'#..............#',
		'#...##..####...#',
		'################',
	)

	def __init__(self, display, flush):
		self.display = display
		self.flush = flush
		self.player_x = 2.5
		self.player_y = 1.5
		self.player_angle = 0.0
		self.flash_frames = 0
		self.running = True
		self.console_input = WindowsConsoleInput()

	def _is_wall(self, x, y):
		map_x = int(x)
		map_y = int(y)
		if map_y < 0 or map_y >= len(self.MAP) or map_x < 0 or map_x >= len(self.MAP[0]):
			return True
		return self.MAP[map_y][map_x] == '#'

	def _move(self, distance):
		next_x = self.player_x + math.cos(self.player_angle) * distance
		next_y = self.player_y + math.sin(self.player_angle) * distance
		# Separate collision axes keep the player sliding along walls.
		if not self._is_wall(next_x, self.player_y):
			self.player_x = next_x
		if not self._is_wall(self.player_x, next_y):
			self.player_y = next_y

	def _turn(self, angle):
		self.player_angle = (self.player_angle + angle) % (2.0 * math.pi)

	def _flush_frame(self):
		"""Complete the current OLED diff before sending another frame."""
		result = None
		for _ in range(self.VSYNC_MAX_FLUSH_PASSES):
			result = self.flush(
				max_bytes=1024,
				max_runs=128,
				time_budget_ms=self.VSYNC_FLUSH_BUDGET_MS,
			)
			if result.get('error') or result.get('pending_bytes', 0) <= 0:
				return result
			if result.get('sent_bytes', 0) <= 0:
				return result
		return result or {'pending_bytes': 0, 'sent_bytes': 0, 'runs': 0}

	def _strafe(self, distance):
		next_x = self.player_x + math.cos(self.player_angle + math.pi / 2.0) * distance
		next_y = self.player_y + math.sin(self.player_angle + math.pi / 2.0) * distance
		if not self._is_wall(next_x, self.player_y):
			self.player_x = next_x
		if not self._is_wall(self.player_x, next_y):
			self.player_y = next_y

	def _read_keyboard(self):
		actions = self.console_input.read_events() if self.console_input.available else ()
		if not actions and msvcrt is not None:
			while msvcrt.kbhit():
				key = msvcrt.getwch()
				if key in ('\x00', '\xe0'):
					key = msvcrt.getwch()
				key = {'H': 'forward', 'P': 'back', 'K': 'turn_left', 'M': 'turn_right'}.get(key, key.lower())
				actions += (key,)
		for action in actions:
			if isinstance(action, tuple) and action[0] == 'mouse_turn':
				self._turn(action[1] * math.radians(4.0))
			elif action == 'quit':
				self.running = False
			elif action == 'forward':
				self._move(self.MOVE_STEP)
			elif action == 'back':
				self._move(-self.MOVE_STEP)
			elif action == 'strafe_left':
				self._strafe(-self.MOVE_STEP)
			elif action == 'strafe_right':
				self._strafe(self.MOVE_STEP)
			elif action == 'turn_left':
				self._turn(-self.TURN_STEP)
			elif action == 'turn_right':
				self._turn(self.TURN_STEP)
			elif action == 'fire':
				self.flash_frames = self.FLASH_FRAMES

	def _cast(self, ray_angle):
		direction_x = math.cos(ray_angle)
		direction_y = math.sin(ray_angle)
		map_x = int(self.player_x)
		map_y = int(self.player_y)
		delta_x = abs(1.0 / direction_x) if abs(direction_x) > 1e-8 else 1e30
		delta_y = abs(1.0 / direction_y) if abs(direction_y) > 1e-8 else 1e30

		if direction_x < 0:
			step_x = -1
			side_x = (self.player_x - map_x) * delta_x
		else:
			step_x = 1
			side_x = (map_x + 1.0 - self.player_x) * delta_x
		if direction_y < 0:
			step_y = -1
			side_y = (self.player_y - map_y) * delta_y
		else:
			step_y = 1
			side_y = (map_y + 1.0 - self.player_y) * delta_y

		side = 0
		for _ in range(64):
			if side_x < side_y:
				side_x += delta_x
				map_x += step_x
				side = 0
			else:
				side_y += delta_y
				map_y += step_y
				side = 1
			if map_y < 0 or map_y >= len(self.MAP) or map_x < 0 or map_x >= len(self.MAP[0]):
				return 64.0, side
			if self.MAP[map_y][map_x] == '#':
				if side == 0:
					distance = (map_x - self.player_x + (1 - step_x) / 2.0) / direction_x
				else:
					distance = (map_y - self.player_y + (1 - step_y) / 2.0) / direction_y
				return max(0.05, abs(distance)), side
		return 64.0, side

	def _render(self):
		pixels = [[False] * self.WIDTH for _ in range(self.HEIGHT)]
		center_y = self.HEIGHT // 2

		# Sparse floor/ceiling texture gives depth while keeping the framebuffer
		# mostly black, which is easier to read on a tiny 1-bit display.
		for y in range(self.HEIGHT):
			if y % 4 == 0:
				for x in range((y // 4) % 2, self.WIDTH, 4):
					pixels[y][x] = True

		for column in range(self.WIDTH):
			ray_angle = self.player_angle - self.FOV / 2.0 + self.FOV * column / self.WIDTH
			distance, side = self._cast(ray_angle)
			# Correct fisheye distortion before converting distance to wall height.
			corrected = max(0.05, distance * math.cos(ray_angle - self.player_angle))
			wall_height = min(self.HEIGHT, int(38.0 / corrected))
			top = max(0, center_y - wall_height // 2)
			bottom = min(self.HEIGHT, center_y + (wall_height + 1) // 2)
			for y in range(top, bottom):
				# Side walls use a sparse pattern to create basic lighting/shading.
				pixels[y][column] = side == 0 or (y + column) % 3 != 0

		# Crosshair and a short muzzle flash make keyboard input visible.
		pixels[center_y][self.WIDTH // 2 - 2] = True
		pixels[center_y][self.WIDTH // 2 + 2] = True
		pixels[center_y - 2][self.WIDTH // 2] = True
		pixels[center_y + 2][self.WIDTH // 2] = True
		if self.flash_frames:
			for y in range(center_y + 5, min(self.HEIGHT, center_y + 12)):
				for x in range(self.WIDTH // 2 - 4, self.WIDTH // 2 + 5):
					pixels[y][x] = (x + y) % 2 == 0
			self.flash_frames -= 1
		return pixels

	def run(self):
		print('DOOM OLED | W/S: mover | A/D: strafe | setas: girar | mouse: girar | clique: atirar | ESC/Q: sair')
		frame_time = 1.0 / self.FPS
		next_frame = time.perf_counter()
		try:
			while self.running:
				self._read_keyboard()
				now = time.perf_counter()
				if now >= next_frame:
					# Finish an older transfer before replacing its framebuffer.
					if self.display.pending_bytes() > 0:
						result = self._flush_frame()
						if result.get('error'):
							print('DOOM OLED I2C:', result['error'])
							break
						if result.get('pending_bytes', 0) > 0:
							next_frame = time.perf_counter() + frame_time
							continue
					self.display.draw_bitmap(0, 0, self.WIDTH, self.HEIGHT, self._render())
					result = self._flush_frame()
					if result.get('error'):
						print('DOOM OLED I2C:', result['error'])
						break
					next_frame = time.perf_counter() + frame_time
				else:
					time.sleep(0.001)
		finally:
			self.console_input.close()
