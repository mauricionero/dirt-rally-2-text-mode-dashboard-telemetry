"""Build the Windows executable for NRS Rally Dashboard.

Run this file from the project folder with:

    python INSTALL.py

    The generated executable is written to ``NRS-Rally_dashboard.exe`` in the project root.
"""

import importlib.util
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parent
ASSETS = ROOT / 'assets'
SOURCE_LOGO = ASSETS / 'icon.png'
ICON = ASSETS / 'logo.ico'
OUTPUT = ROOT / 'NRS-Rally_dashboard.exe'
PHOTO_ALBUM = ROOT / 'photo-album'


def ensure_build_dependencies():
	packages = {
		'PIL': 'pillow',
		'PyInstaller': 'pyinstaller',
		'winsdk': 'winsdk',
		'winrt': 'winrt-Windows.Media.Control',
		'numpy': 'numpy',
		'soundcard': 'soundcard',
		'pygame': 'pygame',
		'pystray': 'pystray',
	}
	missing = [package for module, package in packages.items() if importlib.util.find_spec(module) is None]
	if not missing:
		return

	print(f'Installing build dependencies: {", ".join(missing)}')
	subprocess.run(
		[sys.executable, '-m', 'pip', 'install', '--user', *missing],
		cwd=ROOT,
		check=True,
	)


def create_icon():
	if not SOURCE_LOGO.exists():
		raise SystemExit(f'Missing {SOURCE_LOGO.name} in the project folder.')
	ASSETS.mkdir(exist_ok=True)

	from PIL import Image

	with Image.open(SOURCE_LOGO) as source:
		image = source.convert('RGBA')
		image.thumbnail((256, 256), Image.Resampling.LANCZOS)
		canvas = Image.new('RGBA', (256, 256), (0, 0, 0, 0))
		left = (256 - image.width) // 2
		top = (256 - image.height) // 2
		canvas.alpha_composite(image, (left, top))
		canvas.save(
			ICON,
			format='ICO',
			sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
		)


def prepare_user_directories():
	"""Create folders that are intentionally kept outside the one-file bundle."""
	PHOTO_ALBUM.mkdir(exist_ok=True)
	(ROOT / 'cache').mkdir(exist_ok=True)


def build_executable():
	create_icon()
	command = [
		sys.executable,
		'-m',
		'PyInstaller',
		'--noconfirm',
		'--clean',
		'--onefile',
		'--windowed',
		'--name',
		'NRS-Rally_dashboard',
		'--icon',
		str(ICON),
		'--distpath',
		str(ROOT),
		'--add-data',
		f'{ASSETS};assets',
		'--add-data',
		f'{ROOT / "telemetry_read"};.',
		'--hidden-import',
		'mini_display',
		'--hidden-import',
		'screen_savers',
		'--hidden-import',
		'ssd1306',
		'--hidden-import',
		'mcp23017',
		'--hidden-import',
		'ch341_i2c',
		'--hidden-import',
		'media_provider',
		'--hidden-import',
		'audio_meter',
		'--hidden-import',
		'doom_mode',
		'--hidden-import',
		'doom_wad_mode',
		'--hidden-import',
		'duum',
		'--hidden-import',
		'duum.engine',
		'--hidden-import',
		'duum.hostapi',
		'--hidden-import',
		'duum.hosts',
		'--hidden-import',
		'duum.hosts.desktop',
		'--hidden-import',
		'duum.raster',
		'--paths',
		str(ROOT / 'vendor' / 'duum'),
		'--hidden-import',
		'numpy',
		'--hidden-import',
		'soundcard',
		'--hidden-import',
		'pygame',
		'--hidden-import',
		'pystray',
		'--hidden-import',
		'pystray._win32',
		'--hidden-import',
		'winsdk.windows.media.control',
		'--hidden-import',
		'winsdk.windows.storage.streams',
		'--hidden-import',
		'winrt.windows.media.control',
		'--hidden-import',
		'winrt.windows.storage.streams',
		str(ROOT / 'dashboard.py'),
	]
	print('Building NRS-Rally_dashboard.exe...')
	subprocess.run(command, cwd=ROOT, check=True)
	print(f'Created {OUTPUT}')


def main():
	ensure_build_dependencies()
	prepare_user_directories()
	build_executable()


if __name__ == '__main__':
	main()
