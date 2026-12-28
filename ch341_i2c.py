"""Small Windows I2C adapter for WCH CH341A USB-I2C devices.

The public surface intentionally matches the one operation used by the
project's MCP23017 driver: ``write_byte_data(address, register, value)``.
"""

import ctypes
import os
from pathlib import Path


class CH341Bus:
	"""SMBus-like wrapper around the WCH CH341A Windows DLL."""

	_DEFAULT_DLLS = (
		Path(r"C:\Windows\System32\CH341DLLA64.dll"),
		Path(r"C:\Windows\System32\CH341DLL.dll"),
		Path(r"C:\Windows\SysWOW64\CH341DLL.dll"),
	)

	def __init__(self, _bus=0, device_index=0, speed=0x61):
		# _bus is accepted for compatibility with SMBus(bus). A CH341 adapter
		# is selected by its USB device index, not by a Linux /dev/i2c bus.
		self.device_index = device_index
		self.dll = self._load_dll()
		self._configure_api()

		handle = self.dll.CH341OpenDevice(self.device_index)
		if handle in (None, 0, ctypes.c_void_p(-1).value, 0xFFFFFFFFFFFFFFFF):
			raise OSError(
				"Não foi possível abrir o CH341A. "
				"Verifique se o adaptador está conectado e não está sendo usado por outro programa."
			)

		self.dll.CH341SetStream(self.device_index, speed)

	@classmethod
	def _load_dll(cls):
		candidates = []
		env_path = os.environ.get("CH341_DLL")
		if env_path:
			candidates.append(Path(env_path))
		candidates.extend(cls._DEFAULT_DLLS)

		for path in candidates:
			if path.is_file():
				return ctypes.WinDLL(str(path))

		raise FileNotFoundError(
			"CH341DLLA64.dll não foi encontrada. "
			"Defina CH341_DLL ou instale o driver/API do CH341A."
		)

	def _configure_api(self):
		ulong = ctypes.c_ulong
		byte = ctypes.c_ubyte
		pointer = ctypes.c_void_p

		self.dll.CH341OpenDevice.argtypes = [ulong]
		self.dll.CH341OpenDevice.restype = pointer
		self.dll.CH341SetStream.argtypes = [ulong, ulong]
		self.dll.CH341SetStream.restype = ctypes.c_bool
		self.dll.CH341StreamI2C.argtypes = [ulong, ulong, pointer, ulong, pointer]
		self.dll.CH341StreamI2C.restype = ctypes.c_bool
		self.dll.CH341CloseDevice.argtypes = [ulong]
		self.dll.CH341CloseDevice.restype = None

	def write_byte_data(self, address, register, value):
		"""Write one register byte using a 7-bit I2C address."""
		address = int(address)
		register = int(register)
		value = int(value)
		if not 0 <= address <= 0x7F:
			raise ValueError(f"I2C address inválido: 0x{address:02X}")
		if not 0 <= register <= 0xFF or not 0 <= value <= 0xFF:
			raise ValueError("register/value devem estar entre 0 e 255")

		payload = (ctypes.c_ubyte * 3)(address << 1, register, value)
		ok = self.dll.CH341StreamI2C(
			self.device_index,
			3,
			ctypes.cast(payload, ctypes.c_void_p),
			0,
			None,
		)
		if not ok:
			raise OSError(
				f"Falha na escrita I2C para 0x{address:02X}, "
				f"registro 0x{register:02X}"
			)

	def write(self, address, data):
		"""Write a raw byte sequence to a 7-bit I2C address."""
		data = bytes(data)
		if not 0 <= int(address) <= 0x7F:
			raise ValueError(f"I2C address inválido: 0x{int(address):02X}")
		payload = (ctypes.c_ubyte * (len(data) + 1))(int(address) << 1, *data)
		ok = self.dll.CH341StreamI2C(
			self.device_index,
			len(payload),
			ctypes.cast(payload, ctypes.c_void_p),
			0,
			None,
		)
		if not ok:
			raise OSError(f"Falha na escrita I2C para 0x{int(address):02X}")

	def close(self):
		if self.dll is not None:
			self.dll.CH341CloseDevice(self.device_index)
			self.dll = None

	def __enter__(self):
		return self

	def __exit__(self, _exc_type, _exc_value, _traceback):
		self.close()

	def __del__(self):
		try:
			self.close()
		except Exception:
			pass
