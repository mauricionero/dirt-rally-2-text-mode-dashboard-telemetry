"""Small procedural 1-bit screen savers for the 128x64 OLED."""

import math
import random


class StarfieldSaver:
	"""A lightweight perspective starfield with gradually increasing speed."""

	WIDTH = 128
	HEIGHT = 64
	# Keep the procedural saver light on the small OLED/I2C refresh loop.
	STAR_COUNT = 32

	def __init__(self, seed=None, width=None, height=None):
		# Screen savers can use the two physical separator pixels as virtual
		# space. MiniDisplay removes them immediately before sending the frame.
		if width is not None:
			self.WIDTH = int(width)
		if height is not None:
			self.HEIGHT = int(height)
		self.random = random.Random(seed)
		self.elapsed = 0.0
		self.stars = [self._new_star() for _ in range(self.STAR_COUNT)]

	def _new_star(self):
		# Normalized coordinates point away from the center.  z=1 is far away;
		# decreasing z projects the star toward one of the four corners.
		angle = self.random.uniform(0.0, math.tau)
		radius = self.random.uniform(0.08, 1.0)
		return {
			'x': math.cos(angle) * radius,
			'y': math.sin(angle) * radius * 0.52,
			'z': 1.0,
		}

	def frame(self, delta_seconds):
		self.elapsed += max(0.0, min(0.20, float(delta_seconds)))
		# Acceleration is visible but capped so the OLED never gets flooded by
		# every pixel changing at once.
		speed = min(0.72, 0.08 + self.elapsed * 0.018)
		pixels = [[False] * self.WIDTH for _ in range(self.HEIGHT)]
		center_x = (self.WIDTH - 1) / 2.0
		center_y = (self.HEIGHT - 1) / 2.0
		projection = 34.0

		for star in self.stars:
			star['z'] -= speed * max(0.0, min(0.20, float(delta_seconds)))
			if star['z'] <= 0.035:
				star.update(self._new_star())
				continue

			x = int(round(center_x + star['x'] / star['z'] * projection))
			y = int(round(center_y + star['y'] / star['z'] * projection))
			if not (0 <= x < self.WIDTH and 0 <= y < self.HEIGHT):
				star.update(self._new_star())
				continue

			pixels[y][x] = True
			# Nearby stars become small 2x2 points, strengthening the feeling of
			# approaching the viewer without requiring grayscale support.
			if star['z'] < 0.25:
				if x + 1 < self.WIDTH:
					pixels[y][x + 1] = True
				if y + 1 < self.HEIGHT:
					pixels[y + 1][x] = True
				if x + 1 < self.WIDTH and y + 1 < self.HEIGHT:
					pixels[y + 1][x + 1] = True

		return pixels
