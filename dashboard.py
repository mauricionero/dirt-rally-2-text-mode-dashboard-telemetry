"""Initial Windows dashboard shell.

The UI observes the existing telemetry_read pipeline. That module remains the
single source of truth for both the physical panel and the values shown here.
"""

import os
import queue
import runpy
import sys
import threading
import webbrowser
from datetime import datetime
from pathlib import Path
import tkinter as tk
from tkinter import ttk

try:
	from PIL import Image, ImageTk
except ImportError:
	Image = None
	ImageTk = None

try:
	import pystray
except ImportError:
	pystray = None


RESOURCE_ROOT = Path(getattr(sys, '_MEIPASS', Path(__file__).resolve().parent))
APP_ROOT = Path(sys.executable).resolve().parent if getattr(sys, 'frozen', False) else RESOURCE_ROOT
ROOT = RESOURCE_ROOT
ICON_PATH = RESOURCE_ROOT / 'assets' / 'logo.ico'
DOOM_DOOR_PATH = RESOURCE_ROOT / 'assets' / 'doom-door.jpg'
WAD_DIR = APP_ROOT / 'wad'
PHOTO_ALBUM_DIR = APP_ROOT / 'photo-album'
PHOTO_EXTENSIONS = {'.jpg', '.jpeg', '.png', '.bmp', '.webp', '.gif'}
SCREEN_SAVER_DEFINITIONS = (
	('saver:starfield', 'Campo de estrelas', 'Protetor procedural'),
	('saver:demo', 'Modo demonstracao', 'Painel animado com dados simulados'),
	('saver:albums', 'Albuns em movimento', 'Capas dos albuns passando pela tela'),
)
DOOM_WAD_URL = 'https://github.com/Akbar30Bill/DOOM_wads/blob/master/doom2.wad'
BG = '#101419'
PANEL = '#171d24'
PANEL_2 = '#202832'
BORDER = '#303b47'
TEXT = '#e7edf3'
MUTED = '#91a0ae'
ACCENT = '#37b8ff'
GREEN = '#38d27a'
ORANGE = '#ffb84d'
UI_REFRESH_MS = 250
CARD_MIN_WIDTH = 180
CARD_GAP = 8
DOOM_GAMMA_DEFAULT = 100
DOOM_GAMMA_STEP = 5
DOOM_GAMMA_MIN = 50
DOOM_GAMMA_MAX = 200
DOOM_DISPLAY_BRIGHTNESS_DEFAULT = 0x60
DOOM_DISPLAY_BRIGHTNESS_STEP = 0x08
DOOM_DISPLAY_BRIGHTNESS_MIN = 0x00
DOOM_DISPLAY_BRIGHTNESS_MAX = 0x7F

SETTING_DEFINITIONS = (
	{
		'name': 'I2C_SPEED',
		'label': 'Velocidade I2C',
		'kind': 'choice',
		'default': 0x62,
		'options': (('20 kHz', 0x60), ('100 kHz', 0x61), ('400 kHz', 0x62), ('750 kHz', 0x63)),
		'note': 'Aplica imediatamente no CH341.',
	},
	{
		'name': 'HIGH_RPM_PERCENTAGE',
		'label': 'Troca de marcha em',
		'kind': 'choice',
		'default': 7,
		'options': tuple((f'{value}%', value) for value in (5, 7, 10, 15, 20)),
		'note': 'Percentual abaixo do RPM máximo.',
	},
	{
		'name': 'HIGH_RPM_PERCENTAGE_STEPS',
		'label': 'Intervalo entre LEDs do shift light',
		'kind': 'choice',
		'default': 3,
		'options': tuple((f'{value}%', value) for value in (1, 2, 3, 4, 5)),
		'note': 'Percentual de RPM entre o acendimento de cada LED.',
	},
	{
		'name': 'MEDIA_AUDIO_EQ_ENABLED',
		'label': 'Equalizador da música',
		'kind': 'bool',
		'default': True,
		'note': 'Ativa as barras de áudio na tela de mídia.',
	},
	{
		'name': 'MEDIA_BEAT_LEDS_ENABLED',
		'label': 'LEDs por batida da música',
		'kind': 'bool',
		'default': True,
		'note': 'Usa os cinco LEDs como indicador de batida.',
	},
	{
		'name': 'MEDIA_SCREEN_SAVER_INTERVAL_SECONDS',
		'label': 'Tempo de cada item do descanso de tela',
		'kind': 'choice',
		'default': 30.0,
		'options': tuple((f'{value:g} s', float(value)) for value in (10, 30, 60, 120)),
		'note': 'Depois de 5 s sem jogo e sem mÃºsica, troca a foto nesse intervalo.',
	},
	{
		'name': 'FAKE_DATA_INTERVAL',
		'label': 'Intervalo do modo demonstração',
		'kind': 'choice',
		'default': 0.05,
		'options': tuple((f'{value:.2f} s', value) for value in (0.02, 0.05, 0.10, 0.20)),
		'note': 'Menor intervalo deixa a simulação mais rápida.',
	},
)


class TelemetryWorker:
	"""Runs telemetry_read and exposes its final panel snapshot to the UI."""

	def __init__(self, output_queue, demo_mode=False):
		self.output_queue = output_queue
		self.demo_mode = demo_mode
		self.stop_event = threading.Event()
		self.run_event = threading.Event()
		self.thread = None
		self.doom_thread = None
		self.doom_active = False
		self.doom_command_queue = queue.Queue(maxsize=16)
		self.latest = None
		self.module = None
		self.runtime_globals = None
		self.pending_settings = {}
		self.status = {
			'telemetry_connected': False,
			'game_open': False,
			'panel_online': False,
		}

	def start(self):
		if self.thread and self.thread.is_alive():
			self.run_event.set()
			return
		self.stop_event.clear()
		self.run_event.set()
		self.thread = threading.Thread(target=self._run, name='telemetry-demo', daemon=True)
		self.thread.start()

	def pause(self):
		if not self.demo_mode:
			return
		self.run_event.clear()

	def resume(self):
		if self.demo_mode and not self.stop_event.is_set():
			self.run_event.set()

	def stop(self, timeout=3.0):
		self.stop_event.set()
		self.run_event.set()
		threads = (self.thread, self.doom_thread)
		for thread in threads:
			if thread and thread.is_alive() and threading.current_thread() is not thread:
				thread.join(timeout=timeout)
		return not any(thread and thread.is_alive() for thread in threads)

	def start_doom(self, frame_callback):
		"""Stop telemetry and run Doom while the UI consumes RGB frames."""
		self.stop()
		self.stop_event.clear()
		self.run_event.set()
		self.doom_active = True
		self.doom_thread = threading.Thread(
			target=self._run_doom,
			args=(frame_callback,),
			name='doom-engine',
			daemon=True,
		)
		self.doom_thread.start()

	def _run(self):
		try:
			self.module = runpy.run_path(str(ROOT / 'telemetry_read'), run_name='telemetry_engine')
			# runpy returns a namespace snapshot, while functions keep the actual
			# globals dictionary they were created with. Change that real dictionary
			# or TelemetryData.read_data() will continue seeing False forever.
			self.runtime_globals = self.module['main'].__globals__
			self.runtime_globals['SIMULATED_DATA'] = self.demo_mode
			for name, value in self.pending_settings.items():
				apply_setting = self.runtime_globals.get('apply_runtime_setting')
				if callable(apply_setting):
					apply_setting(name, value)
				else:
					self.runtime_globals[name] = value
			self.pending_settings.clear()
			self.module['main'](
				use_curses=False,
				on_update=self._receive_infos,
				on_status=self._receive_status,
				stop_event=self.stop_event,
				run_event=self.run_event,
			)
		except Exception as exc:
			self.status = {
				'telemetry_connected': False,
				'game_open': False,
				'panel_online': False,
				'error': str(exc),
			}
			self.output_queue.put(f'[telemetria] erro: {exc}')

	def _run_doom(self, frame_callback):
		try:
			if self.module is None:
				self.module = runpy.run_path(str(ROOT / 'telemetry_read'), run_name='telemetry_engine')
			self.module['doom_main'](
				frame_callback=frame_callback,
				stop_event=self.stop_event,
				command_queue=self.doom_command_queue,
			)
		except Exception as exc:
			self.output_queue.put(f'[doom] erro: {exc}')
		finally:
			self.doom_active = False

	def send_doom_command(self, command, value):
		try:
			self.doom_command_queue.put_nowait((command, value))
		except queue.Full:
			try:
				self.doom_command_queue.get_nowait()
			except queue.Empty:
				pass
			try:
				self.doom_command_queue.put_nowait((command, value))
			except queue.Full:
				pass

	def set_demo_mode(self, enabled):
		"""Switch the running loop without rebinding UDP."""
		self.demo_mode = bool(enabled)
		if self.runtime_globals is not None:
			self.runtime_globals['SIMULATED_DATA'] = self.demo_mode

	def get_setting(self, name, default=None):
		if self.runtime_globals is None:
			return default
		return self.runtime_globals.get(name, default)

	def set_setting(self, name, value):
		if self.runtime_globals is None:
			self.pending_settings[name] = value
			return True
		apply_setting = self.runtime_globals.get('apply_runtime_setting')
		if callable(apply_setting):
			apply_setting(name, value)
		else:
			self.runtime_globals[name] = value
		return True

	def _receive_infos(self, infos):
		# This is the exact snapshot passed to MiniDisplay.update() by telemetry_read.
		self.latest = infos

	def _receive_status(self, status):
		# The UI observes telemetry_read instead of opening a second UDP socket.
		self.status = dict(status)


class DashboardApp:
	def __init__(self, root, demo_mode=False):
		self.root = root
		self.demo_mode = demo_mode
		self.root.title('Dirt Rally Dashboard')
		self.root.geometry('460x620')
		self.root.minsize(360, 420)
		self.launch_doom = False
		self.tray_icon = None
		self.tray_thread = None
		self.tray_stopping = False
		self.doom_gamma = DOOM_GAMMA_DEFAULT
		self.doom_display_brightness = DOOM_DISPLAY_BRIGHTNESS_DEFAULT
		self.root.configure(bg=BG)
		if ICON_PATH.exists():
			try:
				self.root.iconbitmap(str(ICON_PATH))
			except tk.TclError:
				pass
		self.root.protocol('WM_DELETE_WINDOW', self.close)
		for key_event in ('<KeyPress-minus>', '<KeyPress-underscore>', '<KeyPress-equal>', '<KeyPress-plus>', '<KeyPress-KP_Subtract>', '<KeyPress-KP_Add>'):
			self.root.bind_all(key_event, self._on_doom_gamma_key, add='+')

		self.output_queue = queue.Queue(maxsize=120)
		self.doom_frame_queue = queue.Queue(maxsize=1)
		self.doom_latest_frame = None
		self.doom_game_photo = None
		self.worker = TelemetryWorker(self.output_queue, demo_mode=demo_mode)
		self.demo_paused = False
		self.last_live_text = {}
		self.menu_open = False
		self.menu_width = 270
		self._build_style()
		self._build_layout()
		self._start_tray()
		self.worker.start()
		self._poll_worker()
		self._poll_doom_frame()

	def _build_style(self):
		style = ttk.Style(self.root)
		try:
			style.theme_use('clam')
		except tk.TclError:
			pass
		style.configure('TFrame', background=BG)
		style.configure('Panel.TFrame', background=PANEL)
		style.configure('TLabel', background=BG, foreground=TEXT)
		style.configure('Panel.TLabel', background=PANEL, foreground=TEXT)
		style.configure('Muted.Panel.TLabel', background=PANEL, foreground=MUTED)
		style.configure('Title.TLabel', background=BG, foreground=TEXT, font=('Segoe UI', 16, 'bold'))
		style.configure('CardTitle.TLabel', background=PANEL, foreground=MUTED, font=('Segoe UI', 9))
		style.configure('CardValue.TLabel', background=PANEL, foreground=TEXT, font=('Segoe UI', 15, 'bold'))
		style.configure('Menu.TButton', background=PANEL, foreground=TEXT, borderwidth=0, anchor='w', padding=(18, 10))
		style.configure('Demo.TButton', background=PANEL_2, foreground=TEXT, borderwidth=0, padding=(4, 2), font=('Segoe UI Symbol', 11))
		style.map('Menu.TButton', background=[('active', PANEL_2)])
		style.map('Demo.TButton', background=[('active', ACCENT)])

	def _build_layout(self):
		self.root.grid_rowconfigure(1, weight=1)
		self.root.grid_columnconfigure(0, weight=1)

		top = ttk.Frame(self.root, style='Panel.TFrame', height=52)
		top.grid(row=0, column=0, sticky='ew')
		top.grid_propagate(False)
		top.grid_columnconfigure(2, weight=1)
		self.menu_button = tk.Button(
			top, text='☰', command=self.toggle_menu, bg=PANEL, fg=TEXT,
			activebackground=PANEL_2, activeforeground=TEXT, relief='flat',
			font=('Segoe UI Symbol', 18), width=3, cursor='hand2'
		)
		self.menu_button.grid(row=0, column=0, padx=(12, 6), pady=10)
		demo_controls = ttk.Frame(top, style='Panel.TFrame')
		demo_controls.grid(row=0, column=2, padx=6, sticky='e')
		ttk.Label(demo_controls, text='DEMO', style='Muted.Panel.TLabel', font=('Segoe UI', 8, 'bold')).pack(side='left')
		self.demo_button = ttk.Button(
			demo_controls,
			text='⏸' if self.demo_mode else '▶',
			width=3,
			style='Demo.TButton',
			command=self.toggle_demo,
		)
		self.demo_button.pack(side='left', padx=(5, 0))
		# The demo control is rendered in the compact home card below. Keep the
		# legacy header widget constructed for compatibility, but do not display it.
		demo_controls.grid_remove()
		ttk.Label(top, text='Dirt Rally Dashboard', style='Title.TLabel').grid(row=0, column=1, sticky='w')

		self.body = ttk.Frame(self.root, style='TFrame')
		self.body.grid(row=1, column=0, sticky='nsew')
		self.body.grid_rowconfigure(0, weight=1)
		self.body.grid_columnconfigure(0, weight=1)
		self._build_menu()
		self._build_scroll_container()
		self._build_home(self.scroll_frame)

	def _build_menu(self):
		self.menu = ttk.Frame(self.body, style='Panel.TFrame', width=self.menu_width)
		self.menu.grid_propagate(False)
		ttk.Button(self.menu, text='Descanso de tela', style='Menu.TButton', command=self.show_screen_saver).pack(fill='x')
		ttk.Label(self.menu, text='NAVEGAÇÃO', style='CardTitle.TLabel').pack(fill='x', padx=18, pady=(24, 10))
		for label, command in (
			('⌂   Início', self.show_home),
			('⚙   Configurações', self.show_settings),
			('▣   Diagnóstico', self.show_diagnostics),
		):
			ttk.Button(self.menu, text=label, style='Menu.TButton', command=command).pack(fill='x')
		ttk.Button(self.menu, text='☠️   Roda Doom?', style='Menu.TButton', command=self.show_doom).pack(fill='x')
		ttk.Frame(self.menu, style='Panel.TFrame').pack(fill='both', expand=True)
		ttk.Label(self.menu, text='v0.1 • interface Windows', style='Muted.Panel.TLabel').pack(anchor='w', padx=18, pady=18)

	# Final menu definition. Keep all destinations in the same navigation list
	# so the screen-saver entry cannot be hidden by pack order or menu sizing.
	def _build_menu(self):
		self.menu = ttk.Frame(self.body, style='Panel.TFrame', width=self.menu_width)
		self.menu.grid_propagate(False)
		ttk.Label(self.menu, text='NAVEGACAO', style='CardTitle.TLabel').pack(fill='x', padx=18, pady=(24, 10))
		for label, command in (
			('\u2302   Inicio', self.show_home),
			('\u2699   Configuracoes', self.show_settings),
			('\u25a3   Descanso de tela', self.show_screen_saver),
			('\u25a3   Diagnostico', self.show_diagnostics),
		):
			ttk.Button(self.menu, text=label, style='Menu.TButton', command=command).pack(fill='x')
		ttk.Button(self.menu, text='\u2620\ufe0f   Roda Doom?', style='Menu.TButton', command=self.show_doom).pack(fill='x')
		ttk.Frame(self.menu, style='Panel.TFrame').pack(fill='both', expand=True)
		ttk.Label(self.menu, text='v0.1 - interface Windows', style='Muted.Panel.TLabel').pack(anchor='w', padx=18, pady=18)

	def _build_scroll_container(self):
		self.scroll_host = ttk.Frame(self.body, style='TFrame')
		self.scroll_host.grid(row=0, column=0, sticky='nsew')
		self.scroll_host.grid_rowconfigure(0, weight=1)
		self.scroll_host.grid_columnconfigure(0, weight=1)

		self.canvas = tk.Canvas(self.scroll_host, background=BG, highlightthickness=0, borderwidth=0)
		self.canvas.grid(row=0, column=0, sticky='nsew')
		self.scrollbar = ttk.Scrollbar(self.scroll_host, orient='vertical', command=self.canvas.yview)
		self.scrollbar.grid(row=0, column=1, sticky='ns')
		self.canvas.configure(yscrollcommand=self.scrollbar.set)
		self.scroll_frame = ttk.Frame(self.canvas, style='TFrame', padding=(14, 14))
		self.scroll_frame.grid_columnconfigure(0, weight=1)
		self.canvas_window = self.canvas.create_window((0, 0), window=self.scroll_frame, anchor='nw')
		self.scroll_frame.bind('<Configure>', self._update_scroll_region)
		self.canvas.bind('<Configure>', self._resize_scroll_frame)
		self.canvas.bind_all('<MouseWheel>', self._scroll_with_mouse)

	def _update_scroll_region(self, _event=None):
		self.canvas.configure(scrollregion=self.canvas.bbox('all'))

	def _resize_scroll_frame(self, event):
		self.canvas.itemconfigure(self.canvas_window, width=event.width)

	def _scroll_with_mouse(self, event):
		if self.canvas.winfo_exists():
			self.canvas.yview_scroll(int(-event.delta / 120), 'units')

	def _build_home(self, parent):
		self.home = ttk.Frame(parent, style='TFrame')
		self.home.grid(row=0, column=0, sticky='nsew')
		self.home.grid_columnconfigure(0, weight=1)

		header = ttk.Frame(self.home, style='TFrame')
		header.grid(row=0, column=0, sticky='ew', pady=(0, 12))
		ttk.Label(header, text='Visão geral', style='Title.TLabel', font=('Segoe UI', 14, 'bold')).pack(anchor='w')
		ttk.Label(header, text='Telemetria existente • modo demonstração', foreground=MUTED, background=BG, font=('Segoe UI', 8)).pack(anchor='w', pady=(2, 0))

		cards = ttk.Frame(self.home, style='TFrame')
		cards.grid(row=1, column=0, sticky='ew', pady=(0, 12))
		self.cards = cards
		telemetry_subtitle = 'modo demonstração' if self.demo_mode else 'jogo conectado'
		self.card_widgets = [
			self._card(cards, 'JOGO EM EXECUÇÃO', 'DiRT Rally 2.0', telemetry_subtitle, GREEN),
			self._card(cards, 'SERVIÇO DE TELEMETRIA', 'Telemetria ativa', 'Pronto para receber dados', ACCENT),
			self._card(cards, 'PAINEL FÍSICO', 'Aguardando conexão', 'Conecte o painel para iniciar', ORANGE),
		]
		self.card_columns = 0
		self.cards.bind('<Configure>', self._relayout_cards)
		self.root.after_idle(self._relayout_cards)

		self.live_panel = ttk.Frame(self.home, style='Panel.TFrame', padding=14)
		self.live_panel.grid(row=2, column=0, sticky='ew', pady=(0, 12))
		self.live_panel.grid_columnconfigure(0, weight=1)
		self.live_panel.grid_columnconfigure(1, weight=1)
		ttk.Label(self.live_panel, text='TELEMETRIA AO VIVO', style='CardTitle.TLabel').grid(row=0, column=0, columnspan=4, sticky='w', pady=(0, 12))
		self.live_values = {}
		for column, (key, label) in enumerate((('speed', 'Velocidade'), ('rpm', 'RPM'), ('gear', 'Marcha'), ('lap', 'Volta'))):
			cell = ttk.Frame(self.live_panel, style='Panel.TFrame')
			cell.grid(row=1 + column // 2, column=column % 2, sticky='w', padx=(0, 18), pady=(0, 10))
			ttk.Label(cell, text=label.upper(), style='CardTitle.TLabel').pack(anchor='w')
			value = ttk.Label(cell, text='--', style='CardValue.TLabel')
			value.pack(anchor='w', pady=(5, 0))
			self.live_values[key] = value


	# Compact vertical first screen. The earlier card layout remains below as
	# reusable UI code for the next iteration, but the source-of-truth status is
	# deliberately the only primary value shown for now.
	def _build_home(self, parent):
		self.home = ttk.Frame(parent, style='TFrame')
		self.home.grid(row=0, column=0, sticky='nsew')
		self.home.grid_columnconfigure(0, weight=1)

		header = ttk.Frame(self.home, style='TFrame')
		header.grid(row=0, column=0, sticky='ew', pady=(0, 12))
		ttk.Label(header, text='Visão geral', style='Title.TLabel', font=('Segoe UI', 14, 'bold')).pack(anchor='w')
		tk.Label(header, text='Estado fornecido pela telemetria', foreground=MUTED, background=BG, font=('Segoe UI', 8)).pack(anchor='w', pady=(2, 0))

		status_card = ttk.Frame(self.home, style='Panel.TFrame', padding=16)
		status_card.grid(row=1, column=0, sticky='ew', pady=(0, 10))
		ttk.Label(status_card, text='CONEXÃO', style='CardTitle.TLabel').pack(anchor='w')
		self.status_value = ttk.Label(status_card, text='Desconectado', style='CardValue.TLabel')
		self.status_value.pack(anchor='w', pady=(8, 2))
		self.status_detail = ttk.Label(status_card, text='Aguardando dados do jogo', style='Muted.Panel.TLabel', wraplength=230)
		self.status_detail.pack(anchor='w')

		panel_card = ttk.Frame(self.home, style='Panel.TFrame', padding=16)
		panel_card.grid(row=2, column=0, sticky='ew', pady=(0, 10))
		ttk.Label(panel_card, text='PAINEL FÍSICO', style='CardTitle.TLabel').pack(anchor='w')
		self.panel_value = ttk.Label(panel_card, text='Não verificado', style='CardValue.TLabel')
		self.panel_value.pack(anchor='w', pady=(8, 2))

		demo_card = ttk.Frame(self.home, style='Panel.TFrame', padding=(16, 10))
		demo_card.grid(row=3, column=0, sticky='ew', pady=(0, 10))
		demo_card.grid_columnconfigure(0, weight=1)
		ttk.Label(demo_card, text='DEMONSTRAÇÃO', style='CardTitle.TLabel').grid(row=0, column=0, sticky='w')
		ttk.Label(demo_card, text='Executa a mesma fonte de dados em modo simulado.', style='Muted.Panel.TLabel', wraplength=215).grid(row=1, column=0, sticky='w', pady=(4, 0))
		buttons = ttk.Frame(demo_card, style='Panel.TFrame')
		buttons.grid(row=0, column=1, rowspan=2, padx=(10, 0), sticky='e')
		self.demo_start_button = ttk.Button(
			buttons, text='Iniciar', style='Demo.TButton', command=self.start_demo,
			state='disabled' if self.demo_mode else 'normal',
		)
		self.demo_start_button.pack(side='left')
		self.demo_end_button = ttk.Button(
			buttons, text='Encerrar', style='Demo.TButton', command=self.end_demo,
			state='normal' if self.demo_mode else 'disabled',
		)
		self.demo_end_button.pack(side='left', padx=(6, 0))
		ttk.Label(panel_card, text='A UI acompanha o mesmo processo que atualiza o OLED.', style='Muted.Panel.TLabel', wraplength=230).pack(anchor='w')

	def _build_home(self, parent):
		"""Compact home screen with independent hardware and telemetry states."""
		self.home = ttk.Frame(parent, style='TFrame')
		self.home.grid(row=0, column=0, sticky='nsew')
		self.home.grid_columnconfigure(0, weight=1)

		header = ttk.Frame(self.home, style='TFrame')
		header.grid(row=0, column=0, sticky='ew', pady=(0, 12))
		ttk.Label(header, text='Visão geral', style='Title.TLabel', font=('Segoe UI', 14, 'bold')).pack(anchor='w')
		tk.Label(header, text='Estado do hardware, do jogo e da telemetria', foreground=MUTED, background=BG, font=('Segoe UI', 8)).pack(anchor='w', pady=(2, 0))

		status_card = ttk.Frame(self.home, style='Panel.TFrame', padding=14)
		status_card.grid(row=1, column=0, sticky='ew', pady=(0, 10))
		status_card.grid_columnconfigure(0, weight=1)
		ttk.Label(status_card, text='STATUS', style='CardTitle.TLabel').grid(row=0, column=0, sticky='w', pady=(0, 7))

		def status_row(row, label, value):
			line = tk.Frame(status_card, bg=PANEL)
			line.grid(row=row, column=0, sticky='ew', pady=(0, 6))
			dot = tk.Label(line, text='●', bg=PANEL, fg=ORANGE, font=('Segoe UI', 11))
			dot.grid(row=0, column=0, padx=(0, 6))
			name = ttk.Label(line, text=label, style='CardTitle.TLabel')
			name.grid(row=0, column=1, sticky='w', padx=(0, 10))
			value_label = ttk.Label(line, text=value, style='CardValue.TLabel')
			value_label.grid(row=0, column=2, sticky='w')
			return dot, value_label

		self.hardware_dot, self.hardware_value = status_row(1, 'Hardware', 'Desconectado')
		self.game_dot, self.game_value = status_row(2, 'Jogo', 'Nenhum')
		self.telemetry_dot, self.telemetry_value = status_row(3, 'Telemetria', 'Aguardando')

		demo_card = ttk.Frame(self.home, style='Panel.TFrame', padding=(16, 10))
		demo_card.grid(row=2, column=0, sticky='ew', pady=(0, 10))
		demo_card.grid_columnconfigure(0, weight=1)
		ttk.Label(demo_card, text='DEMONSTRAÇÃO', style='CardTitle.TLabel').grid(row=0, column=0, sticky='w')
		ttk.Label(demo_card, text='Executa a mesma fonte de dados em modo simulado.', style='Muted.Panel.TLabel', wraplength=215).grid(row=1, column=0, sticky='w', pady=(4, 0))
		self.demo_toggle_button = ttk.Button(
			demo_card,
			text='Encerrar' if self.demo_mode else 'Iniciar',
			style='Demo.TButton',
			command=self.toggle_demo,
		)
		self.demo_toggle_button.grid(row=0, column=1, rowspan=2, padx=(10, 0), sticky='e')

	def _card(self, parent, title, value, subtitle, color):
		card = ttk.Frame(parent, style='Panel.TFrame', padding=(14, 10))
		ttk.Label(card, text=title, style='CardTitle.TLabel').pack(anchor='w')
		ttk.Label(card, text=value, style='CardValue.TLabel').pack(anchor='w', pady=(5, 0))
		tk.Label(card, text='●  ' + subtitle, foreground=color, background=PANEL, font=('Segoe UI', 9)).pack(anchor='w', pady=(4, 0))
		return card

	def _relayout_cards(self, _event=None):
		available = self.cards.winfo_width()
		if available <= 1:
			return

		columns = 2 if available >= (CARD_MIN_WIDTH * 2 + CARD_GAP) else 1
		if columns == self.card_columns:
			return

		self.card_columns = columns
		for column in range(len(self.card_widgets)):
			self.cards.grid_columnconfigure(column, weight=0, minsize=0, uniform='')
		for column in range(columns):
			self.cards.grid_columnconfigure(column, weight=1, uniform='dashboard-cards')

		for index, card in enumerate(self.card_widgets):
			card.grid(row=index // columns, column=index % columns, padx=CARD_GAP // 2, pady=(0, CARD_GAP), sticky='ew')

	def toggle_menu(self):
		self.menu_open = not self.menu_open
		if self.menu_open:
			self.menu.place(x=0, y=0, relheight=1, width=self.menu_width)
			self.menu.lift()
		else:
			self.menu.place_forget()

	def _hide_optional_pages(self):
		for page in (
			getattr(self, 'settings_frame', None),
			getattr(self, 'screen_saver_frame', None),
			getattr(self, 'doom_frame', None),
		):
			if page is not None:
				page.grid_remove()

	def _build_settings_page(self):
		self.settings_frame = ttk.Frame(self.scroll_frame, style='TFrame', padding=(4, 0))
		self.settings_frame.grid(row=0, column=0, sticky='nsew')
		self.settings_frame.grid_columnconfigure(0, weight=1)
		ttk.Label(self.settings_frame, text='Configurações', style='Title.TLabel', font=('Segoe UI', 14, 'bold')).grid(row=0, column=0, sticky='w')
		ttk.Label(self.settings_frame, text='Ajustes principais do painel e da telemetria.', style='Muted.Panel.TLabel', wraplength=300).grid(row=1, column=0, sticky='w', pady=(2, 12))
		self.setting_controls = {}
		for row, definition in enumerate(SETTING_DEFINITIONS, start=2):
			card = ttk.Frame(self.settings_frame, style='Panel.TFrame', padding=(12, 9))
			card.grid(row=row, column=0, sticky='ew', pady=(0, 7))
			card.grid_columnconfigure(0, weight=1)
			ttk.Label(card, text=definition['label'], style='CardTitle.TLabel').grid(row=0, column=0, sticky='w')
			name = definition['name']
			current = self.worker.get_setting(name, definition.get('default'))
			if definition['kind'] == 'bool':
				variable = tk.BooleanVar(value=bool(current))
				control = ttk.Checkbutton(card, text='Ativo', variable=variable, command=lambda n=name, v=variable: self._change_setting(n, v.get()))
				control.grid(row=0, column=1, rowspan=2, sticky='e')
				self.setting_controls[name] = (variable, definition)
			else:
				options = definition['options']
				labels = [label for label, _value in options]
				selected = labels[0]
				for label, value in options:
					if value == current:
						selected = label
				variable = tk.StringVar(value=selected)
				control = ttk.Combobox(card, textvariable=variable, values=labels, state='readonly', width=12)
				control.grid(row=0, column=1, rowspan=2, sticky='e')
				control.bind('<<ComboboxSelected>>', lambda _event, n=name, v=variable, d=definition: self._change_choice(n, v.get(), d))
				self.setting_controls[name] = (variable, definition)
			ttk.Label(card, text=definition['note'], style='Muted.Panel.TLabel', wraplength=210).grid(row=1, column=0, sticky='w', pady=(3, 0))

	def _change_setting(self, name, value):
		if self.worker.set_setting(name, bool(value)):
			self._record_activity(f'[configuração] {name} = {bool(value)}')

	def _change_choice(self, name, label, definition):
		value = next((value for option, value in definition['options'] if option == label), None)
		if value is not None and self.worker.set_setting(name, value):
			self._record_activity(f'[configuração] {name} = {value}')

	def _screen_saver_photo_paths(self):
		if not PHOTO_ALBUM_DIR.is_dir():
			return []
		try:
			return sorted(
				(
					path for path in PHOTO_ALBUM_DIR.iterdir()
					if path.is_file() and path.suffix.lower() in PHOTO_EXTENSIONS
				),
				key=lambda path: path.name.casefold(),
			)
		except OSError:
			return []

	def _screen_saver_selection_changed(self):
		selection = {
			item_id: bool(variable.get())
			for item_id, variable in self.screen_saver_variables.items()
		}
		self.worker.set_setting('MEDIA_SCREEN_SAVER_ITEMS', selection)

	def _screen_saver_option(self, parent, item_id, title, subtitle, photo_path=None, row=0):
		card = tk.Frame(parent, bg=PANEL, highlightthickness=1, highlightbackground=BORDER)
		card.grid(row=row, column=0, sticky='ew', pady=(0, 7))
		card.grid_columnconfigure(1, weight=1)
		variable = tk.BooleanVar(value=True)
		self.screen_saver_variables[item_id] = variable

		# Do not set width/height here: Tk interprets them as text units and
		# would turn the no-image protector placeholder into a giant card.
		thumbnail = tk.Label(card, bg=PANEL)
		thumbnail.grid(row=0, column=0, rowspan=2, padx=(8, 6), pady=7)
		if photo_path is not None and Image is not None and ImageTk is not None:
			try:
				with Image.open(photo_path) as source:
					image = source.convert('RGB')
					image.thumbnail((48, 34), Image.Resampling.LANCZOS)
					photo = ImageTk.PhotoImage(image)
				thumbnail.configure(image=photo)
				thumbnail.image = photo
				self.screen_saver_thumbnail_refs.append(photo)
			except Exception:
				pass
		else:
			thumbnail.configure(
				text='*',
				fg=ACCENT,
				font=('Segoe UI', 16, 'bold'),
				width=5,
				height=2,
			)

		text_frame = tk.Frame(card, bg=PANEL)
		text_frame.grid(row=0, column=1, sticky='ew', pady=(7, 0))
		ttk.Label(text_frame, text=title, style='Panel.TLabel', font=('Segoe UI', 10, 'bold')).pack(anchor='w')
		ttk.Label(text_frame, text=subtitle, style='Muted.Panel.TLabel').pack(anchor='w', pady=(2, 0))
		check = ttk.Checkbutton(card, text='Usar', variable=variable, command=self._screen_saver_selection_changed)
		check.grid(row=0, column=2, rowspan=2, padx=(6, 10), sticky='e')

	def _reload_screen_saver_images(self):
		"""Re-read photo-album and rebuild only the image list in the UI."""
		if getattr(self, 'photo_section', None) is None:
			return
		previous_selection = {
			item_id: bool(variable.get())
			for item_id, variable in self.screen_saver_variables.items()
			if item_id.startswith('photo:')
		}
		self._populate_screen_saver_images(previous_selection)
		self._record_activity('[descanso] imagens recarregadas')

	def _populate_screen_saver_images(self, previous_selection=None):
		"""Build the image rows from the current contents of photo-album."""
		section = self.photo_section
		for child in section.winfo_children():
			child.destroy()
		self.screen_saver_thumbnail_refs = []
		self.screen_saver_variables = {
			item_id: variable
			for item_id, variable in self.screen_saver_variables.items()
			if not item_id.startswith('photo:')
		}
		section.grid_columnconfigure(0, weight=1)
		ttk.Label(section, text='Imagens', style='CardTitle.TLabel').grid(
			row=0, column=0, sticky='w', pady=(0, 7)
		)
		ttk.Button(
			section,
			text='Recarregar imagens',
			style='Demo.TButton',
			command=self._reload_screen_saver_images,
		).grid(row=0, column=0, sticky='e', pady=(0, 7))
		photos = self._screen_saver_photo_paths()
		if photos:
			for row, path in enumerate(photos, start=1):
				item_id = f'photo:{path.name}'
				self._screen_saver_option(
					section,
					item_id,
					path.stem,
					'Imagem do álbum de descanso',
					photo_path=path,
					row=row,
				)
				if previous_selection is not None and item_id in previous_selection:
					self.screen_saver_variables[item_id].set(previous_selection[item_id])
		else:
			ttk.Label(
				section,
				text='Nenhuma imagem encontrada em photo-album.',
				style='Muted.Panel.TLabel',
			).grid(row=1, column=0, sticky='w')
		self._screen_saver_selection_changed()
		self.canvas.update_idletasks()
		self.canvas.configure(scrollregion=self.canvas.bbox('all'))

	def _build_screen_saver_page(self):
		self.screen_saver_frame = ttk.Frame(self.scroll_frame, style='TFrame', padding=(4, 0))
		self.screen_saver_frame.grid(row=0, column=0, sticky='nsew')
		self.screen_saver_frame.grid_columnconfigure(0, weight=1)
		self.screen_saver_thumbnail_refs = []
		self.screen_saver_variables = {}

		ttk.Label(self.screen_saver_frame, text='Descanso de tela', style='Title.TLabel').grid(row=0, column=0, sticky='w')
		ttk.Label(
			self.screen_saver_frame,
			text='Escolha o que pode aparecer quando não houver jogo nem música.',
			style='Muted.Panel.TLabel',
			wraplength=320,
		).grid(row=1, column=0, sticky='w', pady=(2, 12))

		interval_card = ttk.Frame(self.screen_saver_frame, style='Panel.TFrame', padding=(12, 9))
		interval_card.grid(row=2, column=0, sticky='ew', pady=(0, 12))
		interval_card.grid_columnconfigure(0, weight=1)
		ttk.Label(interval_card, text='Intervalo de troca', style='CardTitle.TLabel').grid(row=0, column=0, sticky='w')
		ttk.Label(
			interval_card,
			text='Tempo de exibição de cada foto ou protetor.',
			style='Muted.Panel.TLabel',
		).grid(row=1, column=0, sticky='w', pady=(3, 0))
		interval_definition = {
			'name': 'MEDIA_SCREEN_SAVER_INTERVAL_SECONDS',
			'options': tuple((f'{value:g} s', float(value)) for value in (10, 30, 60, 120)),
		}
		current = self.worker.get_setting(interval_definition['name'], 30.0)
		labels = [label for label, _value in interval_definition['options']]
		selected = next((label for label, value in interval_definition['options'] if value == current), labels[1])
		interval_var = tk.StringVar(value=selected)
		interval_control = ttk.Combobox(
			interval_card,
			textvariable=interval_var,
			values=labels,
			state='readonly',
			width=9,
		)
		interval_control.grid(row=0, column=1, rowspan=2, padx=(10, 0), sticky='e')
		interval_control.bind(
			'<<ComboboxSelected>>',
			lambda _event, v=interval_var, d=interval_definition: self._change_choice(
				'MEDIA_SCREEN_SAVER_INTERVAL_SECONDS', v.get(), d
			),
		)

		section = ttk.Frame(self.screen_saver_frame, style='Panel.TFrame', padding=(12, 9))
		section.grid(row=3, column=0, sticky='ew', pady=(0, 8))
		section.grid_columnconfigure(0, weight=1)
		ttk.Label(section, text='Protetores', style='CardTitle.TLabel').grid(row=0, column=0, sticky='w', pady=(0, 7))
		self._screen_saver_option(
			section,
			'saver:starfield',
			'Campo de estrelas',
			'Animação procedural em movimento.',
			row=1,
		)

		self._screen_saver_option(
			section,
			'saver:demo',
			'Modo demonstracao',
			'Painel animado com dados simulados.',
			row=2,
		)
		self._screen_saver_option(
			section,
			'saver:albums',
			'Albuns em movimento',
			'Capas dos albuns passando pela tela.',
			row=3,
		)

		photo_section = ttk.Frame(self.screen_saver_frame, style='TFrame')
		self.photo_section = photo_section
		photo_section.grid(row=4, column=0, sticky='ew', pady=(8, 0))
		photo_section.grid_columnconfigure(0, weight=1)
		ttk.Label(photo_section, text='Imagens', style='CardTitle.TLabel').grid(row=0, column=0, sticky='w', pady=(0, 7))
		photos = self._screen_saver_photo_paths()
		if photos:
			for row, path in enumerate(photos, start=1):
				self._screen_saver_option(
					photo_section,
					f'photo:{path.name}',
					path.stem,
					'Imagem do álbum de descanso',
					photo_path=path,
					row=row,
				)
		else:
			ttk.Label(
				photo_section,
				text='Nenhuma imagem encontrada em photo-album.',
				style='Muted.Panel.TLabel',
			).grid(row=1, column=0, sticky='w')
		self._screen_saver_selection_changed()
		# Rebuild through the same path used by the refresh button so the
		# directory scan and selection handling stay centralized.
		self._populate_screen_saver_images()

	def _build_doom_page(self):
		self.doom_frame = ttk.Frame(self.scroll_frame, style='TFrame', padding=(4, 0))
		self.doom_frame.grid(row=0, column=0, sticky='nsew')
		self.doom_frame.grid_columnconfigure(0, weight=1)
		ttk.Label(self.doom_frame, text='Roda Doom?', style='Title.TLabel', font=('Segoe UI', 14, 'bold')).grid(row=0, column=0, sticky='w')
		card = ttk.Frame(self.doom_frame, style='Panel.TFrame', padding=16)
		card.grid(row=1, column=0, sticky='ew', pady=(12, 0))
		ttk.Label(card, text='Preparado para a próxima etapa', style='CardValue.TLabel').pack(anchor='w')
		ttk.Label(card, text='Aqui ficará o controle para iniciar o modo Doom diretamente pela interface.', style='Muted.Panel.TLabel', wraplength=260).pack(anchor='w', pady=(7, 0))

	def _build_doom_page(self):
		self.doom_frame = ttk.Frame(self.scroll_frame, style='TFrame', padding=(4, 0))
		self.doom_frame.grid(row=0, column=0, sticky='nsew')
		self.doom_frame.grid_columnconfigure(0, weight=1)
		ttk.Label(self.doom_frame, text='Roda Doom?', style='Title.TLabel').grid(row=0, column=0, sticky='w')
		tk.Label(self.doom_frame, text='Abra a porta para entrar no modo Doom.', foreground=MUTED, background=BG, font=('Segoe UI', 8)).grid(row=1, column=0, sticky='w', pady=(2, 12))

		card = ttk.Frame(self.doom_frame, style='Panel.TFrame', padding=12)
		card.grid(row=2, column=0, sticky='ew', pady=(0, 10))
		card.grid_columnconfigure(0, weight=1)
		ttk.Label(card, text='PORTA DE ACESSO', style='CardTitle.TLabel').grid(row=0, column=0, sticky='w')
		help = tk.Frame(card, bg=PANEL)
		help.grid(row=1, column=0, sticky='ew', pady=(6, 0))
		ttk.Label(
			help,
			text='Baixe o arquivo doom2.wad e coloque-o na pasta wad deste projeto.',
			style='Muted.Panel.TLabel',
		).pack(anchor='w')
		actions = tk.Frame(help, bg=PANEL)
		actions.pack(anchor='w', pady=(5, 0))
		download = tk.Label(
			actions,
			text='Baixar doom2.wad',
			bg=PANEL,
			fg=ACCENT,
			cursor='hand2',
			font=('Segoe UI', 9, 'underline'),
		)
		download.pack(side='left')
		download.bind('<Button-1>', lambda _event: self._open_doom_download())
		ttk.Button(
			actions,
			text='Abrir localização do WAD',
			style='Demo.TButton',
			command=self._open_wad_folder,
		).pack(side='left', padx=(12, 0))
		self.doom_game_canvas = tk.Canvas(
			card,
			width=400,
			height=240,
			background='#000000',
			highlightthickness=1,
			highlightbackground=BORDER,
		)
		self.doom_game_canvas.grid(row=2, column=0, sticky='ew', pady=(8, 8))
		self.doom_door_canvas = tk.Canvas(card, width=400, height=240, background='#080b0f', highlightthickness=1, highlightbackground=BORDER)
		self.doom_door_canvas.grid(row=2, column=0, sticky='ew', pady=(8, 8))
		self.doom_door_canvas.bind('<Configure>', self._redraw_doom_door)
		self.doom_door_canvas.bind('<Button-1>', lambda _event: self._open_doom_gate())
		self.doom_door_canvas.configure(cursor='hand2')
		self.doom_door_button = ttk.Button(card, text='\u2620\ufe0f  ABRIR PORTA', style='Demo.TButton', command=self._open_doom_gate)
		self.doom_door_button.grid(row=3, column=0, sticky='e')

		controls = tk.Frame(card, bg=PANEL)
		controls.grid(row=4, column=0, sticky='ew', pady=(10, 0))
		controls.grid_columnconfigure(1, weight=1)
		ttk.Label(controls, text='Gamma', style='CardTitle.TLabel').grid(row=0, column=0, sticky='w')
		self.doom_gamma_value = ttk.Label(controls, text=f'{self.doom_gamma}%', style='Panel.TLabel')
		self.doom_gamma_value.grid(row=0, column=1, sticky='e', padx=(10, 8))
		tk.Button(controls, text='−', width=3, command=lambda: self._adjust_doom_setting('gamma', -DOOM_GAMMA_STEP)).grid(row=0, column=2, padx=2)
		tk.Button(controls, text='+', width=3, command=lambda: self._adjust_doom_setting('gamma', DOOM_GAMMA_STEP)).grid(row=0, column=3, padx=2)
		ttk.Label(controls, text='Brilho', style='CardTitle.TLabel').grid(row=1, column=0, sticky='w', pady=(7, 0))
		self.doom_display_brightness_value = ttk.Label(controls, text=f'{self.doom_display_brightness}/127', style='Panel.TLabel')
		self.doom_display_brightness_value.grid(row=1, column=1, sticky='e', padx=(10, 8), pady=(7, 0))
		tk.Button(controls, text='−', width=3, command=lambda: self._adjust_doom_setting('display_brightness', -DOOM_DISPLAY_BRIGHTNESS_STEP)).grid(row=1, column=2, padx=2, pady=(7, 0))
		tk.Button(controls, text='+', width=3, command=lambda: self._adjust_doom_setting('display_brightness', DOOM_DISPLAY_BRIGHTNESS_STEP)).grid(row=1, column=3, padx=2, pady=(7, 0))

		self.doom_gate_open = False
		self.doom_door_source = None
		self.doom_door_photo = None
		if Image is not None and ImageTk is not None and DOOM_DOOR_PATH.exists():
			try:
				self.doom_door_source = Image.open(DOOM_DOOR_PATH).convert('RGB')
			except Exception:
				self.doom_door_source = None
		self._redraw_doom_door()

	def _open_doom_download(self):
		webbrowser.open(DOOM_WAD_URL)

	def _open_wad_folder(self):
		WAD_DIR.mkdir(parents=True, exist_ok=True)
		try:
			if hasattr(os, 'startfile'):
				os.startfile(str(WAD_DIR))
		except OSError:
				webbrowser.open(WAD_DIR.as_uri())

	def _adjust_doom_setting(self, name, delta):
		if name == 'gamma':
			self.doom_gamma = max(DOOM_GAMMA_MIN, min(DOOM_GAMMA_MAX, self.doom_gamma + int(delta)))
			self.doom_gamma_value.configure(text=f'{self.doom_gamma}%')
		else:
			self.doom_display_brightness = max(
				DOOM_DISPLAY_BRIGHTNESS_MIN,
				min(DOOM_DISPLAY_BRIGHTNESS_MAX, self.doom_display_brightness + int(delta)),
			)
			self.doom_display_brightness_value.configure(text=f'{self.doom_display_brightness}/127')
		if self.worker.doom_active:
			self.worker.send_doom_command(name if name == 'gamma' else 'display_brightness', delta)

	def _on_doom_gamma_key(self, event):
		if not self.worker.doom_active:
			return None
		if event.keysym in ('minus', 'underscore', 'KP_Subtract'):
			self._adjust_doom_setting('gamma', -DOOM_GAMMA_STEP)
		else:
			self._adjust_doom_setting('gamma', DOOM_GAMMA_STEP)
		return 'break'

	def _receive_doom_frame(self, width, height, pixels):
		frame = (width, height, pixels)
		try:
			self.doom_frame_queue.put_nowait(frame)
		except queue.Full:
			try:
				self.doom_frame_queue.get_nowait()
			except queue.Empty:
				pass
			try:
				self.doom_frame_queue.put_nowait(frame)
			except queue.Full:
				pass

	def _poll_doom_frame(self):
		latest = None
		while True:
			try:
				latest = self.doom_frame_queue.get_nowait()
			except queue.Empty:
				break
		if latest is not None:
			self.doom_latest_frame = latest

		canvas = getattr(self, 'doom_game_canvas', None)
		frame = self.doom_latest_frame
		if canvas is not None and frame is not None and Image is not None and ImageTk is not None:
			try:
				width, height, pixels = frame
				image = Image.frombytes('RGB', (width, height), pixels)
				canvas_width = max(1, canvas.winfo_width())
				canvas_height = max(1, canvas.winfo_height())
				scale = min(canvas_width / width, canvas_height / height)
				draw_width = max(1, int(width * scale))
				draw_height = max(1, int(height * scale))
				resampling = getattr(Image, 'Resampling', Image).NEAREST
				image = image.resize((draw_width, draw_height), resampling)
				self.doom_game_photo = ImageTk.PhotoImage(image)
				canvas.delete('all')
				canvas.create_image(
					canvas_width / 2,
					canvas_height / 2,
					image=self.doom_game_photo,
				)
			except Exception:
				pass
		self.root.after(33, self._poll_doom_frame)

	def _redraw_doom_door(self, _event=None):
		canvas = self.doom_door_canvas
		canvas.delete('all')
		width = max(260, canvas.winfo_width())
		height = max(180, canvas.winfo_height())
		if self.doom_door_source is not None:
			try:
				image = self.doom_door_source.copy()
				image.thumbnail((width - 16, height - 16), Image.Resampling.LANCZOS)
				self.doom_door_photo = ImageTk.PhotoImage(image)
				canvas.create_image(width / 2, height / 2, image=self.doom_door_photo, tags='door')
				canvas.create_rectangle(8, 8, width - 8, height - 8, outline='#9da8b2', width=2, tags='door')
				return
			except Exception:
				self.doom_door_photo = None
		canvas.create_rectangle(8, 8, width - 8, height - 8, outline='#56616d', width=3, fill='#151a20', tags='door')
		canvas.create_rectangle(22, 20, width - 22, height - 20, outline='#9da8b2', width=2, fill='#343b42', tags='door')
		for x in range(34, width - 34, 34):
			canvas.create_line(x, 24, x + 18, height - 24, fill='#4d565e', width=2, tags='door')
		for y in (height * 0.28, height * 0.54, height * 0.80):
			canvas.create_line(25, y, width - 25, y, fill='#69737c', width=2, tags='door')
		for x in (width * 0.20, width * 0.50, width * 0.80):
			canvas.create_oval(x - 5, 32, x + 5, 42, fill='#c6202f', outline='#ff5964', tags='door')
		canvas.create_rectangle(width * 0.28, height * 0.43, width * 0.72, height * 0.60, outline='#e0b24b', width=2, tags='door')
		canvas.create_text(width / 2, height * 0.51, text='DOOM ACCESS', fill='#f2c85c', font=('Segoe UI', 13, 'bold'), tags='door')

	def _open_doom_gate(self):
		if getattr(self, 'doom_gate_open', False):
			return
		self.doom_gate_open = True
		self.doom_door_button.configure(state='disabled', text='\u2620\ufe0f  ENTRANDO...')
		self.worker.start_doom(self._receive_doom_frame)
		self.worker.send_doom_command('gamma', self.doom_gamma - DOOM_GAMMA_DEFAULT)
		self.worker.send_doom_command(
			'display_brightness',
			self.doom_display_brightness - DOOM_DISPLAY_BRIGHTNESS_DEFAULT,
		)
		self._animate_doom_door(0)

	def _animate_doom_door(self, step):
		if step >= 24:
			self.doom_door_canvas.grid_remove()
			self.doom_door_button.configure(state='normal', text='Doom em execução')
			return
		self.doom_door_canvas.move('door', 0, -8)
		self.root.after(20, lambda: self._animate_doom_door(step + 1))

	def show_home(self):
		self._hide_optional_pages()
		self.home.grid()
		if self.menu_open:
			self.toggle_menu()

	def show_settings(self):
		if getattr(self, 'settings_frame', None) is None:
			self._build_settings_page()
		self._hide_optional_pages()
		self.home.grid_remove()
		self.settings_frame.grid()
		self.canvas.yview_moveto(0)
		if self.menu_open:
			self.toggle_menu()

	def show_doom(self):
		if getattr(self, 'doom_frame', None) is None:
			self._build_doom_page()
		self._hide_optional_pages()
		self.home.grid_remove()
		self.doom_frame.grid()
		self.canvas.yview_moveto(0)
		if self.menu_open:
			self.toggle_menu()

	def show_screen_saver(self):
		if getattr(self, 'screen_saver_frame', None) is None:
			self._build_screen_saver_page()
		self._hide_optional_pages()
		self.home.grid_remove()
		self.screen_saver_frame.grid()
		self.canvas.yview_moveto(0)
		if self.menu_open:
			self.toggle_menu()

	def start_demo(self):
		if self.demo_mode:
			return
		self.demo_mode = True
		self.demo_paused = False
		self.worker.set_demo_mode(True)
		self.worker.resume()
		self.demo_toggle_button.configure(text='Encerrar')
		self._record_activity('[telemetria] demonstração iniciada')

	def end_demo(self):
		if not self.demo_mode:
			return
		self.demo_mode = False
		self.demo_paused = False
		self.worker.set_demo_mode(False)
		self.worker.resume()
		self.demo_toggle_button.configure(text='Iniciar')
		self._record_activity('[telemetria] demonstração encerrada')

	def toggle_demo(self):
		# Compatibility for the hidden legacy header control.
		self.start_demo() if not self.demo_mode else self.end_demo()

	def show_diagnostics(self):
		self._record_activity('[ui] diagnóstico visual ativo; hardware será conectado depois')

	def _record_activity(self, line):
		stamp = datetime.now().strftime('%H:%M:%S')
		if not hasattr(self, 'activity_log'):
			self.activity_log = []
		self.activity_log.append(f'[{stamp}] {line}')
		# Keep a small internal history for future diagnostics without exposing
		# developer logs in the user-facing dashboard.
		if len(self.activity_log) > 180:
			del self.activity_log[:30]

	def _poll_worker(self):
		while True:
			try:
				line = self.output_queue.get_nowait()
			except queue.Empty:
				break
			self._record_activity(line)
		status = self.worker.status
		connected = bool(status.get('telemetry_connected'))
		game_open = bool(status.get('game_open'))
		error = status.get('error')
		if error:
			self.status_value.configure(text='Erro na telemetria', foreground=ORANGE)
			self.status_detail.configure(text=str(error)[:140])
		elif self.demo_mode:
			self.status_value.configure(text='Conectado', foreground=GREEN)
			self.status_detail.configure(text='Modo demonstração ativo')
		else:
			self.status_value.configure(
				text='Conectado' if connected else 'Desconectado',
				foreground=GREEN if connected else ORANGE,
			)
			if connected:
				self.status_detail.configure(text='DiRT Rally 2.0 enviando telemetria')
			elif game_open:
				self.status_detail.configure(text='Jogo detectado; aguardando dados')
			else:
				self.status_detail.configure(text='Nenhum jogo compatível detectado')
		self.panel_value.configure(
			text='Conectado' if status.get('panel_online') else 'Indisponível',
			foreground=GREEN if status.get('panel_online') else MUTED,
		)
		self.root.after(UI_REFRESH_MS, self._poll_worker)

	def _poll_worker(self):
		while True:
			try:
				line = self.output_queue.get_nowait()
			except queue.Empty:
				break
			self._record_activity(line)

		status = self.worker.status
		connected = bool(status.get('telemetry_connected'))
		game_open = bool(status.get('game_open'))
		error = status.get('error')
		panel_online = bool(status.get('panel_online'))

		if error:
			self.hardware_dot.configure(fg=ORANGE)
			self.hardware_value.configure(text='Erro', foreground=ORANGE)
			self.game_dot.configure(fg=ORANGE)
			self.game_value.configure(text='Indisponível', foreground=ORANGE)
			self.telemetry_dot.configure(fg=ORANGE)
			self.telemetry_value.configure(text='Erro', foreground=ORANGE)
		elif self.demo_mode:
			self.hardware_dot.configure(fg=GREEN if panel_online else ORANGE)
			self.hardware_value.configure(
				text='Conectado' if panel_online else 'Desconectado',
				foreground=GREEN if panel_online else ORANGE,
			)
			self.game_dot.configure(fg=ACCENT)
			self.game_value.configure(text='DEMO', foreground=ACCENT)
			self.telemetry_dot.configure(fg=GREEN)
			self.telemetry_value.configure(text='Recebendo', foreground=GREEN)
		else:
			self.hardware_dot.configure(fg=GREEN if panel_online else ORANGE)
			self.hardware_value.configure(
				text='Conectado' if panel_online else 'Desconectado',
				foreground=GREEN if panel_online else ORANGE,
			)
			if game_open:
				self.game_dot.configure(fg=GREEN)
				self.game_value.configure(text='DiRT Rally 2.0', foreground=GREEN)
			else:
				self.game_dot.configure(fg=MUTED)
				self.game_value.configure(text='Nenhum', foreground=MUTED)
			self.telemetry_dot.configure(fg=GREEN if connected else ORANGE)
			self.telemetry_value.configure(
				text='Recebendo' if connected else 'Aguardando',
				foreground=GREEN if connected else ORANGE,
			)
		self.root.after(UI_REFRESH_MS, self._poll_worker)

	def close(self):
		if self.tray_icon is None or self.tray_stopping:
			self.exit_application()
			return
		self.root.withdraw()
		self._record_activity('[ui] painel oculto na bandeja do sistema')

	def _start_tray(self):
		if pystray is None or Image is None or not ICON_PATH.exists():
			return
		try:
			image = Image.open(ICON_PATH).convert('RGBA')
			menu = pystray.Menu(
				pystray.MenuItem('Abrir painel', self._tray_open, default=True),
				pystray.Menu.SEPARATOR,
				pystray.MenuItem('Fechar', self._tray_exit),
			)
			self.tray_icon = pystray.Icon(
				'NRS-Rally-dashboard',
				image,
				'NRS Rally Dashboard',
				menu,
			)
			self.tray_thread = threading.Thread(
				target=self.tray_icon.run,
				name='system-tray',
				daemon=True,
			)
			self.tray_thread.start()
		except Exception:
			self.tray_icon = None
			self.tray_thread = None

	def _tray_open(self, _icon=None, _item=None):
		self.root.after(0, self._show_window)

	def _tray_exit(self, _icon=None, _item=None):
		self.root.after(0, self.exit_application)

	def _show_window(self):
		self.root.deiconify()
		self.root.lift()
		self.root.focus_force()

	def exit_application(self):
		if self.tray_stopping:
			return
		self.tray_stopping = True
		self.worker.stop()
		if self.tray_icon is not None:
			try:
				self.tray_icon.stop()
			except Exception:
				pass
		self.root.destroy()


def main():
	root = tk.Tk()
	demo_mode = '--demo' in sys.argv or '-d' in sys.argv
	app = DashboardApp(root, demo_mode=demo_mode)
	root.mainloop()
	return bool(getattr(app, 'launch_doom', False))


if __name__ == '__main__':
	main()
