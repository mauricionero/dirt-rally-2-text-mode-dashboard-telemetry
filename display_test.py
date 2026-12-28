"""Standalone OLED test; does not start Dirt Rally or curses."""

from ch341_i2c import CH341Bus
from mini_display import MiniDisplay


bus = CH341Bus(0)
try:
	MiniDisplay.setup(bus)
	MiniDisplay.update({
		'rpm': 4200,
		'max_rpm': 7000,
		'speed': 43,
		'max_speed': 73,
		'break_temp_fl': 53,
		'break_temp_fr': 49,
		'break_temp_rl': 43,
		'break_temp_rr': 39,
		'distance_driven': 8.0,
		'track_length': 27.1,
		'percent_distance': 29,
	})
	while MiniDisplay.pending_bytes():
		result = MiniDisplay.flush(max_bytes=256, max_runs=20, time_budget_ms=10)
		if result.get('error'):
			raise result['error']
	print('OLED test written: RPM 4200 | 43/73 km/h | pneus | 8.0/27.1 km')
finally:
	bus.close()
