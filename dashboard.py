"""Initial Windows dashboard shell.

The UI observes the existing telemetry_read pipeline. That module remains the
single source of truth for both the physical panel and the values shown here.
"""

import queue
import runpy
import sys
import threading
from datetime import datetime
from pathlib import Path
import tkinter as tk
from tkinter import ttk


ROOT = Path(__file__).resolve().parent
ICON_PATH = ROOT / 'assets' / 'logo.ico'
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


class TelemetryWorker:
	"""Runs telemetry_read and exposes its final panel snapshot to the UI."""

	def __init__(self, output_queue, demo_mode=False):
		self.output_queue = output_queue
		self.demo_mode = demo_mode
		self.stop_event = threading.Event()
		self.run_event = threading.Event()
		self.thread = None
		self.latest = None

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

	def stop(self):
		self.stop_event.set()
		self.run_event.set()

	def _run(self):
		try:
			module = runpy.run_path(str(ROOT / 'telemetry_read'), run_name='telemetry_engine')
			module['SIMULATED_DATA'] = self.demo_mode
			module['main'](
				use_curses=False,
				on_update=self._receive_infos,
				stop_event=self.stop_event,
				run_event=self.run_event,
			)
		except Exception as exc:
			self.output_queue.put(f'[telemetria] erro: {exc}')

	def _receive_infos(self, infos):
		# This is the exact snapshot passed to MiniDisplay.update() by telemetry_read.
		self.latest = infos


class DashboardApp:
	def __init__(self, root, demo_mode=False):
		self.root = root
		self.demo_mode = demo_mode
		self.root.title('Dirt Rally Dashboard')
		self.root.geometry('460x720')
		self.root.minsize(390, 500)
		self.root.configure(bg=BG)
		if ICON_PATH.exists():
			try:
				self.root.iconbitmap(str(ICON_PATH))
			except tk.TclError:
				pass
		self.root.protocol('WM_DELETE_WINDOW', self.close)

		self.output_queue = queue.Queue(maxsize=120)
		self.worker = TelemetryWorker(self.output_queue, demo_mode=demo_mode)
		self.demo_paused = False
		self.last_live_text = {}
		self.menu_open = False
		self.menu_width = 270
		self._build_style()
		self._build_layout()
		self.worker.start()
		self._poll_worker()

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
		ttk.Label(self.menu, text='NAVEGAÇÃO', style='CardTitle.TLabel').pack(fill='x', padx=18, pady=(24, 10))
		for label, command in (
			('⌂   Início', self.show_home),
			('⚙   Configurações', self.show_settings),
			('▣   Diagnóstico', self.show_diagnostics),
		):
			ttk.Button(self.menu, text=label, style='Menu.TButton', command=command).pack(fill='x')
		ttk.Frame(self.menu, style='Panel.TFrame').pack(fill='both', expand=True)
		ttk.Label(self.menu, text='v0.1 • interface Windows', style='Muted.Panel.TLabel').pack(anchor='w', padx=18, pady=18)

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

	def show_home(self):
		if self.menu_open:
			self.toggle_menu()

	def toggle_demo(self):
		if not self.demo_mode:
			self.worker.stop()
			if self.worker.thread and self.worker.thread.is_alive():
				self.worker.thread.join(timeout=1.5)
			self.demo_mode = True
			self.demo_paused = False
			self.worker = TelemetryWorker(self.output_queue, demo_mode=True)
			self.worker.start()
			self.demo_button.configure(text='⏸')
			self._record_activity('[telemetria] demonstração iniciada')
			return
		self.demo_paused = not self.demo_paused
		if self.demo_paused:
			self.worker.pause()
			self.demo_button.configure(text='▶')
			self._record_activity('[telemetria] demonstração pausada')
		else:
			self.worker.resume()
			self.demo_button.configure(text='⏸')
			self._record_activity('[telemetria] demonstração retomada')

	def show_settings(self):
		self._record_activity('[ui] configurações serão conectadas na próxima etapa')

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
		if self.worker.latest:
			infos = self.worker.latest
			updates = {
				'speed': f"{infos['speed']:.0f} km/h",
				'rpm': f"{infos['rpm']} / {infos['max_rpm']}",
				'gear': str(infos['gear']),
				'lap': f"{infos['completed_laps']} / {infos['total_laps']}",
			}
			for key, text in updates.items():
				if self.last_live_text.get(key) != text:
					self.live_values[key].configure(text=text)
					self.last_live_text[key] = text
		self.root.after(UI_REFRESH_MS, self._poll_worker)

	def close(self):
		self.worker.stop()
		self.root.destroy()


def main():
	root = tk.Tk()
	demo_mode = '--demo' in sys.argv or '-d' in sys.argv
	DashboardApp(root, demo_mode=demo_mode)
	root.mainloop()


if __name__ == '__main__':
	main()
