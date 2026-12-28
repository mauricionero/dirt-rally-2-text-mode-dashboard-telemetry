"""Minimal MCP23017 driver shared by the Windows CH341A backend."""


class Mcp23017Driver:
	GPA = 0
	GPB = 1

	def __init__(self, bus, address=0x20):
		self.bus = bus
		self.address = address
		# The MCP23017 powers up with all pins configured as inputs.
		self.mem_inout = [0xFF, 0xFF]
		self.mem_values = [0x00, 0x00]
		self.inout_dirty = [True, True]
		self.values_dirty = [False, False]

	def _position(self, position):
		if not 0 <= position <= 15:
			raise ValueError(f"MCP23017 pin inválido: {position}")
		return (self.GPB, position - 8) if position >= 8 else (self.GPA, position)

	def switch_to_output(self, position, set_output=True, dont_sync=False):
		port, pin = self._position(position)
		old_value = self.mem_inout[port]
		if set_output:
			self.mem_inout[port] &= ~(1 << pin)
		else:
			self.mem_inout[port] |= 1 << pin
		self.inout_dirty[port] |= self.mem_inout[port] != old_value
		if not dont_sync:
			self.sync_data()

	def set_pin_value(self, position, value, dont_sync=False):
		port, pin = self._position(position)
		old_value = self.mem_values[port]
		if value:
			self.mem_values[port] |= 1 << pin
		else:
			self.mem_values[port] &= ~(1 << pin)
		self.values_dirty[port] |= self.mem_values[port] != old_value
		if not dont_sync:
			self.sync_data()

	def sync_data(self, force=False):
		for port in (self.GPA, self.GPB):
			if self.inout_dirty[port] or force:
				self.bus.write_byte_data(self.address, port, self.mem_inout[port])
				self.inout_dirty[port] = False
			if self.values_dirty[port] or force:
				self.bus.write_byte_data(self.address, 0x14 + port, self.mem_values[port])
				self.values_dirty[port] = False
