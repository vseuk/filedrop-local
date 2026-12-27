"""Compact FileDrop desktop UI. Tk widgets are touched only on the GUI thread."""
import os
import queue
import secrets
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path
from tkinter import TclError, filedialog, messagebox, ttk

import customtkinter as ctk
import qrcode
from tkinterdnd2 import DND_FILES, TkinterDnD

from .config import DEFAULT_PORT
from .network import human_size, list_local_ips
from .server import start_server
from .state import SessionState, TransferCancelled
from .storage import SessionStore

ctk.set_appearance_mode("light")
ctk.set_default_color_theme("blue")

# Muted palette: surfaces are separated by tone and borders, with one accent.
APP_BG = "#e9edef"
PANEL = "#fafbfa"
PANEL_ALT = "#f1f4f4"
CONTROL = "#e3e8ea"
BORDER = "#cbd3d6"
TEXT = "#22292d"
MUTED = "#667178"
ACCENT = "#526b78"
ACCENT_HOVER = "#425965"
ACCENT_SOFT = "#e2e9ec"
SUCCESS = "#4f705d"
DANGER = "#9b5050"
DANGER_SOFT = "#f5e7e7"

FONT_DISPLAY = ("Segoe UI", 26, "bold")
FONT_TITLE = ("Segoe UI", 20, "bold")
FONT_HEADING = ("Segoe UI", 15, "bold")
FONT_BODY = ("Segoe UI", 12)
FONT_BODY_BOLD = ("Segoe UI", 12, "bold")
FONT_SMALL = ("Segoe UI", 11)
FONT_MONO = ("Consolas", 14, "bold")



class DnDRoot(ctk.CTk, TkinterDnD.DnDWrapper):
    pass


class FileDropAppCTk:
    def __init__(self, auto_start=True):
        self.root = DnDRoot()
        self.root.configure(fg_color=APP_BG)
        self.root.resizable(False, False)
        self.events = queue.SimpleQueue()
        self.store = SessionStore()
        self.state = SessionState(self.store)
        self.state.on_changed = lambda: self.events.put(("files", None))
        self.state.on_notes_changed = lambda: self.events.put(("notes", None))
        self.httpd = None
        self.port = DEFAULT_PORT
        self.ips = list_local_ips()
        self.ip_var = ctk.StringVar(value=self.ips[0])
        self.url_var = ctk.StringVar(value="")
        self.status_var = ctk.StringVar(value="Не запущено")
        self.files_meta_var = ctk.StringVar(value="Файлов пока нет")
        self.count_var = ctk.StringVar(value="0 файлов")
        self.storage_var = ctk.StringVar(value="")
        self.transfer_var = ctk.StringVar(value="Нет активных передач")
        self.pin_var = ctk.StringVar(value="")
        self.settings_win = self.files_win = self.notes_win = None
        self.tree = self.notes_text = None
        self.notes_base = ""
        self.notes_status = None
        self.progress = self.cancel_button = None
        self.storage_hint = None
        self.closing = False
        self.busy = False
        self.dnd_available = False
        try:
            self.root.TkdndVersion = TkinterDnD._require(self.root)
            self.root.drop_target_register(DND_FILES)
            self.root.dnd_bind("<<Drop>>", self.on_drop)
            self.dnd_available = True
        except (TclError, RuntimeError):
            pass
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        self._build_interface_step()
        if auto_start and len(self.ips) == 1 and self.ips[0] != "127.0.0.1":
            self._start_main()
        self.root.after(150, self._poll)

    def _center_root(self, width, height):
        self.root.update_idletasks()
        # CTk scales geometry on high-DPI displays.
        self.root.geometry(f"{width}x{height}")
        self.root.update_idletasks()
        w, h = self.root.winfo_width(), self.root.winfo_height()
        x = max(0, (self.root.winfo_screenwidth()-w)//2)
        y = max(0, (self.root.winfo_screenheight()-h)//2)
        self.root.geometry(f"{width}x{height}+{x}+{y}")

    def _short_screen(self):
        scale = self.root._get_window_scaling()
        return self.root.winfo_screenheight() / scale < 800

    def _clear_root(self):
        for child in self.root.winfo_children():
            child.destroy()
        self.progress = self.cancel_button = self.storage_hint = None

    def _button(self, parent, text, command, primary=False, **kw):
        opts = dict(height=36, corner_radius=8, font=FONT_BODY,
                    fg_color=ACCENT if primary else CONTROL,
                    hover_color=ACCENT_HOVER if primary else BORDER,
                    text_color="white" if primary else TEXT)
        opts.update(kw)
        return ctk.CTkButton(parent, text=text, command=command, **opts)

    def _label(self, parent, text="", **kw):
        opts = dict(font=FONT_BODY, text_color=TEXT, anchor="w", justify="left")
        opts.update(kw)
        return ctk.CTkLabel(parent, text=text, **opts)

    def _build_interface_step(self):
        self._clear_root()
        self.root.title("FileDrop — подключение")
        self._center_root(520, 360)
        panel = ctk.CTkFrame(self.root, fg_color=PANEL, corner_radius=16,
                             border_width=1, border_color=BORDER)
        panel.pack(fill="both", expand=True, padx=24, pady=24)
        self._label(panel, "Выберите подключение", font=FONT_TITLE).pack(fill="x", padx=24, pady=(24, 8))
        self._label(panel, "Телефон и компьютер должны быть в одной сети.",
                    text_color=MUTED, wraplength=410).pack(fill="x", padx=24)
        self._label(panel, "Адрес компьютера", font=FONT_SMALL).pack(fill="x", padx=24, pady=(20, 4))
        self.ip_menu = ctk.CTkOptionMenu(panel, values=self.ips, variable=self.ip_var,
                                        command=self._interface_hint, height=40,
                                        fg_color=CONTROL, button_color=ACCENT,
                                        button_hover_color=ACCENT_HOVER, text_color=TEXT)
        self.ip_menu.pack(fill="x", padx=24)
        self.hint = self._label(panel, "", font=FONT_SMALL, text_color=MUTED, wraplength=410)
        self.hint.pack(fill="x", padx=24, pady=(8, 12))
        self._interface_hint()
        bar = ctk.CTkFrame(panel, fg_color="transparent")
        bar.pack(fill="x", padx=24, pady=(0, 20))
        self._button(bar, "Обновить", self.refresh_network, width=100).pack(side="left")
        self._button(bar, "Продолжить", self._start_main, True).pack(side="left", fill="x", expand=True, padx=(8, 0))
        self.root.bind("<Return>", lambda e: self._start_main())

    def _interface_hint(self, _value=None):
        value = self.ip_var.get()
        self.hint.configure(text="Только этот компьютер. Подключитесь к сети и обновите список."
                            if value.startswith("127.") else
                            "Рекомендуемый адрес" if value == self.ips[0] else
                            "Другой доступный адрес (например, VPN или Ethernet).")

    def refresh_network(self):
        self.ips = list_local_ips()
        self.ip_menu.configure(values=self.ips)
        if self.ip_var.get() not in self.ips:
            self.ip_var.set(self.ips[0])
        self._interface_hint()

    def _start_main(self):
        if self.httpd or self.busy or self.closing:
            return
        try:
            self.httpd, actual = start_server(self.ip_var.get(), self.port, self.state)
            if not self.httpd:
                raise OSError("Не удалось открыть порт на выбранном адресе.")
        except OSError as e:
            messagebox.showerror("FileDrop", str(e), parent=self.root)
            return
        self.port = actual
        self.url_var.set(f"http://{self.ip_var.get()}:{self.port}")
        self.status_var.set("Готов к обмену" if not self.ip_var.get().startswith("127.") else "Только этот компьютер")
        self._build_main_ui()
        self.render_qr()
        self.refresh_list()

    def _build_main_ui(self):
        self._clear_root()
        self.root.unbind("<Return>")
        self.root.title("FileDrop")
        compact = self._short_screen()
        if compact:
            self._center_root(660, 580)
        else:
            self._center_root(576, 704)
        self.root.resizable(False, False)

        main = ctk.CTkFrame(self.root, fg_color="transparent")
        main.pack(fill="both", expand=True, padx=24, pady=12 if compact else 16)

        header = ctk.CTkFrame(main, fg_color="transparent")
        header.pack(fill="x", pady=(0, 12))
        header.grid_columnconfigure(0, weight=1)
        title_box = ctk.CTkFrame(header, fg_color="transparent")
        title_box.grid(row=0, column=0, sticky="w")
        ctk.CTkLabel(
            title_box, text="FileDrop", font=FONT_TITLE, text_color=TEXT, height=24
        ).pack(anchor="w")
        self.status_header = ctk.CTkLabel(
            title_box, textvariable=self.status_var, font=FONT_SMALL,
            text_color=SUCCESS, height=16
        )
        self.status_header.pack(anchor="w", pady=(2, 0))
        ctk.CTkButton(
            header, text="Сменить сеть", command=self._change_interface,
            font=FONT_SMALL, text_color=TEXT, fg_color=CONTROL,
            hover_color=BORDER, width=112, height=36, corner_radius=8
        ).grid(row=0, column=1, sticky="e")

        qr_card = ctk.CTkFrame(
            main, fg_color=PANEL, corner_radius=16,
            border_width=1, border_color=BORDER
        )
        qr_card.pack(fill="x")
        ctk.CTkLabel(
            qr_card, text="Сканируйте камерой телефона", font=FONT_HEADING,
            text_color=TEXT, height=22
        ).pack(pady=(16, 2))
        ctk.CTkLabel(
            qr_card, text="Устройства должны быть подключены к одной сети",
            font=FONT_SMALL, text_color=MUTED, height=18
        ).pack(pady=(0, 8))
        qr_body = ctk.CTkFrame(qr_card, fg_color="transparent")
        qr_body.pack(fill="x", padx=20, pady=(0, 14))
        self.qr_size = 156 if compact else 184
        self.qr_label = ctk.CTkLabel(qr_body, text="", fg_color="#ffffff", width=self.qr_size, height=self.qr_size, corner_radius=10)
        if compact:
            self.qr_label.pack(side="left", padx=(0, 16))
        else:
            self.qr_label.pack(pady=(0, 10))
        address_box = ctk.CTkFrame(qr_body, fg_color="transparent")
        address_box.pack(side="left" if compact else "top", fill="x", expand=True)
        self.url_label = ctk.CTkLabel(
            address_box, textvariable=self.url_var, font=FONT_MONO,
            text_color=TEXT, fg_color=PANEL_ALT, corner_radius=8,
            height=40, cursor="hand2"
        )
        self.url_label.pack(fill="x")
        self.url_label.bind("<Button-1>", lambda _event: self.copy_url())

        qr_actions = ctk.CTkFrame(address_box, fg_color="transparent")
        qr_actions.pack(pady=(8, 0))
        self.copy_btn = ctk.CTkButton(
            qr_actions, text="Копировать адрес", command=self.copy_url,
            font=FONT_SMALL, text_color=TEXT, fg_color=CONTROL,
            hover_color=BORDER, width=142, height=36, corner_radius=8
        )
        self.copy_btn.pack(side="left")
        ctk.CTkButton(
            qr_actions, text="Открыть здесь", command=self.open_browser,
            font=FONT_SMALL, text_color="#ffffff", fg_color=ACCENT,
            hover_color=ACCENT_HOVER, width=132, height=36, corner_radius=8
        ).pack(side="left", padx=(8, 0))

        tools = ctk.CTkFrame(main, fg_color="transparent")
        tools.pack(fill="x", pady=(8 if compact else 16, 0))
        tools.grid_columnconfigure(0, weight=1, uniform="tools")
        tools.grid_columnconfigure(1, weight=1, uniform="tools")
        self._tool_button(tools, 0, 0, "Файлы этой сессии", self.files_meta_var, self.open_files)
        self._tool_button(tools, 0, 1, "Заметка", "Ссылка или текст для устройств", self.open_notes)
        self._tool_button(tools, 1, 0, "Добавить файлы", "Поделиться с устройствами", self.add_files)
        self._tool_button(tools, 1, 1, "Настройки", "Порт, хранение и PIN-код", self.open_settings)

        self.storage_hint = ctk.CTkLabel(
            main, text="", font=FONT_SMALL, text_color=MUTED, height=18
        )
        self.storage_hint.pack(pady=(8, 0))
        self._update_storage_hint()
        self._build_transfer_bar(main)

    def _tool_button(self, parent, row, column, title, detail, command):
        card = ctk.CTkFrame(
            parent, height=64, fg_color=PANEL, corner_radius=11,
            border_width=1, border_color=BORDER
        )
        card.grid(
            row=row, column=column, sticky="ew",
            padx=(0, 6) if column == 0 else (6, 0),
            pady=(0, 8) if row == 0 else 0
        )
        card.grid_propagate(False)
        card.grid_columnconfigure(0, weight=1)
        title_label = ctk.CTkLabel(
            card, text=title, font=FONT_BODY_BOLD, text_color=TEXT,
            anchor="w", cursor="hand2", height=20
        )
        title_label.grid(row=0, column=0, sticky="ew", padx=(16, 8), pady=(9, 1))
        detail_label = ctk.CTkLabel(
            card, textvariable=detail if hasattr(detail, "get") else None,
            text=detail if not hasattr(detail, "get") else "",
            font=FONT_SMALL, text_color=MUTED, anchor="w", justify="left",
            wraplength=210, cursor="hand2", height=18
        )
        detail_label.grid(row=1, column=0, sticky="ew", padx=(16, 8))
        arrow = ctk.CTkLabel(
            card, text="›", font=("Segoe UI", 20), text_color=ACCENT,
            width=20, cursor="hand2"
        )
        arrow.grid(row=0, column=1, rowspan=2, padx=(0, 12))

        def hover(active):
            card.configure(
                fg_color=PANEL_ALT if active else PANEL,
                border_color="#aebbc0" if active else BORDER
            )

        for widget in (card, title_label, detail_label, arrow):
            widget.bind("<Button-1>", lambda _event, fn=command: fn())
            widget.bind("<Enter>", lambda _event: hover(True))
            widget.bind("<Leave>", lambda _event: hover(False))


    def _build_transfer_bar(self, parent):
        bar = ctk.CTkFrame(parent, fg_color="transparent")
        bar.pack(fill="x", pady=(8, 0))
        self._label(bar, textvariable=self.transfer_var, font=FONT_SMALL,
                    text_color=MUTED, wraplength=390).pack(side="left", fill="x", expand=True)
        self.cancel_button = self._button(bar, "Отмена", self.cancel_transfers, width=74, height=28)
        self.cancel_button.pack(side="right")
        self.cancel_button.configure(state="disabled")
        self.progress = ctk.CTkProgressBar(parent, height=5, fg_color=CONTROL, progress_color=ACCENT)
        self.progress.pack(fill="x", pady=(4, 0))
        self.progress.set(0)

    def render_qr(self):
        qr = qrcode.QRCode(border=4, error_correction=qrcode.constants.ERROR_CORRECT_M)
        qr.add_data(self.url_var.get())
        qr.make(fit=True)
        n = len(qr.get_matrix())
        qr.box_size = max(1, self.qr_size // n)
        image = qr.make_image(fill_color="#22292d", back_color="white").convert("RGB")
        self.qr_image = ctk.CTkImage(light_image=image, size=image.size)
        self.qr_label.configure(image=self.qr_image, text="")

    def _window(self, attr, title, size):
        old = getattr(self, attr)
        if old is not None:
            try:
                if old.winfo_exists():
                    old.lift()
                    old.focus_set()
                    return None
            except TclError:
                pass
        win = ctk.CTkToplevel(self.root)
        win.title("FileDrop — " + title)
        width, height = map(int, size.split("x"))
        scale = self.root._get_window_scaling()
        x = max(0, min(self.root.winfo_x() + 24, self.root.winfo_screenwidth() - int(width*scale) - 16))
        y = max(0, min(self.root.winfo_y() + 32, self.root.winfo_screenheight() - int(height*scale) - 48))
        win.geometry(f"{width}x{height}+{x}+{y}")
        win.configure(fg_color=APP_BG)
        win.transient(self.root)
        setattr(self, attr, win)
        def close():
            if attr == "notes_win" and not self._confirm_notes():
                return
            setattr(self, attr, None)
            win.destroy()
            if attr == "files_win":
                self.tree = None
            if attr == "notes_win":
                self.notes_text = None
        win.protocol("WM_DELETE_WINDOW", close)
        return win

    def _panel(self, win):
        panel = ctk.CTkFrame(win, fg_color=PANEL, corner_radius=14,
                             border_width=1, border_color=BORDER)
        panel.pack(fill="both", expand=True, padx=16, pady=16)
        return panel

    def open_files(self):
        win = self._window("files_win", "файлы этой сессии", "760x490")
        if not win:
            return
        win.minsize(630, 400)
        p = self._panel(win)
        self._label(p, "Файлы этой сессии", font=FONT_TITLE).pack(fill="x", padx=16, pady=(16, 0))
        self._label(p, textvariable=self.count_var, text_color=MUTED).pack(fill="x", padx=16)
        actions = ctk.CTkFrame(p, fg_color="transparent")
        actions.pack(fill="x", padx=16, pady=12)
        self._button(actions, "Добавить файлы", self.add_files, True, width=134).pack(side="left")
        self._button(actions, "Сохранить выбранные", self.save_selected, width=150).pack(side="left", padx=8)
        self._button(actions, "Сохранить все принятые", self.save_all, width=170).pack(side="left")
        self._button(actions, "Обновить", self.refresh_list, width=85).pack(side="right")
        table = ctk.CTkFrame(p, fg_color=PANEL_ALT)
        table.pack(fill="both", expand=True, padx=16)
        style = ttk.Style(self.root)
        style.configure("FD.Treeview", rowheight=32, font=FONT_BODY,
                        background=PANEL_ALT, fieldbackground=PANEL_ALT, foreground=TEXT)
        style.configure("FD.Treeview.Heading", font=FONT_BODY_BOLD)
        self.tree = ttk.Treeview(table, columns=("size", "status"), show="tree headings",
                                 selectmode="extended", style="FD.Treeview")
        self.tree.heading("#0", text="Имя файла")
        self.tree.heading("size", text="Размер")
        self.tree.heading("status", text="Хранение")
        self.tree.column("#0", minwidth=160, width=335)
        self.tree.column("size", width=90, stretch=False)
        self.tree.column("status", width=160, stretch=False)
        scroll = ttk.Scrollbar(table, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.tree.pack(fill="both", expand=True)
        self.tree.bind("<Double-1>", lambda e: self.open_selected())
        if self.dnd_available:
            self.tree.drop_target_register(DND_FILES)
            self.tree.dnd_bind("<<Drop>>", self.on_drop)
        footer = ctk.CTkFrame(p, fg_color="transparent")
        footer.pack(fill="x", padx=16, pady=12)
        self._button(footer, "Открыть", self.open_selected, width=85).pack(side="left")
        self._button(footer, "Убрать из обмена", self.remove_selected, width=140).pack(side="left", padx=8)
        self._button(footer, "Папка приёма", self.open_folder, width=110).pack(side="right")
        self._label(p, "Добавленные оригиналы не перемещаются и не удаляются. Принятые файлы можно сохранить.",
                    font=FONT_SMALL, text_color=MUTED, wraplength=620).pack(fill="x", padx=16, pady=(0, 12))
        self.refresh_list()

    def refresh_list(self):
        entries = self.store.list()
        unsaved = len([e for e in entries if not e.saved])
        summary = f"{len(entries)} · {human_size(sum(e.size for e in entries))}"
        self.files_meta_var.set(summary if entries else "Файлов пока нет")
        self.count_var.set(f"{summary}  •  Не сохранено: {unsaved}")
        if self.tree:
            selected = set(self.tree.selection())
            self.tree.delete(*self.tree.get_children())
            for e in entries:
                status = "Не сохранён" if not e.saved else "Сохранён" if e.temporary else "На диске"
                self.tree.insert("", "end", iid=e.name, text=e.name,
                                 values=(human_size(e.size), status))
            self.tree.selection_set([n for n in selected if self.tree.exists(n)])
        self._update_storage_hint()

    def _selected(self):
        return [e for n in (self.tree.selection() if self.tree else ())
                if (e := self.store.get(n)) is not None]

    def _available(self):
        return not self.closing and not self.busy

    def add_files(self):
        if not self._available() or not self.httpd:
            return
        paths = filedialog.askopenfilenames(parent=self.files_win or self.root, title="Добавить файлы в обмен")
        self._add_paths(paths)

    def _add_paths(self, paths):
        if not self._available() or not self.httpd:
            return
        errors = []
        for path in paths:
            try:
                self.store.import_file(path)
            except OSError as e:
                errors.append(f"{Path(path).name}: {e}")
        self.refresh_list()
        self.transfer_var.set("Файлы добавлены в обмен")
        if errors:
            messagebox.showwarning("Не добавлено", "\n".join(errors), parent=self.root)

    def on_drop(self, event):
        try:
            paths = self.root.tk.splitlist(event.data)
            self._add_paths(paths)
        except TclError:
            return "refuse_drop"
        return "copy"

    def save_selected(self):
        self._save_entries(self._selected())

    def save_all(self):
        self._save_entries(self.store.unsaved())

    def _save_entries(self, entries, closing=False):
        if not entries:
            if closing:
                self._finish_close()
            return
        if not closing and not self._available():
            return
        folder = filedialog.askdirectory(parent=self.root, title="Куда сохранить файлы")
        if not folder:
            if closing:
                self._resume()
            return
        self.busy = True
        def worker():
            error = None
            try:
                with self.state.transfers.track("Сохранение на диск", sum(e.size for e in entries),
                                               internal=closing) as op:
                    for e in entries:
                        self.store.save(e, folder, check=op.check, progress=op.advance)
            except (OSError, TransferCancelled) as e:
                error = str(e)
            finally:
                self.state.changed()
            self.events.put(("saved", (error, closing)))
        threading.Thread(target=worker, daemon=True).start()

    def remove_selected(self):
        entries = self._selected()
        if not self._available() or not entries or self.state.transfers.snapshot():
            return
        if not messagebox.askyesno("Убрать из обмена",
            "Убрать выбранные файлы? Несохранённые принятые файлы будут удалены. Оригиналы останутся.",
            parent=self.files_win):
            return
        try:
            with self.state.transfers.lock:
                active = bool(self.state.transfers.active)
                if not active:
                    for e in entries:
                        self.store.remove(e.name)
            if active:
                messagebox.showinfo("FileDrop", "Дождитесь завершения передачи.", parent=self.root)
                return
        except OSError as e:
            messagebox.showerror("FileDrop", str(e), parent=self.root)
        self.refresh_list()

    def _open_path(self, path):
        try:
            if os.name == "nt":
                os.startfile(str(path))
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(path)])
            else:
                subprocess.Popen(["xdg-open", str(path)])
        except OSError as e:
            messagebox.showerror("FileDrop", str(e), parent=self.root)

    def open_selected(self):
        entries = self._selected()
        if entries:
            self._open_path(entries[0].path)

    def open_folder(self):
        self._open_path(self.store.target())

    def open_notes(self):
        win = self._window("notes_win", "заметка", "540x420")
        if not win:
            return
        p = self._panel(win)
        self._label(p, "Общая заметка", font=FONT_TITLE).pack(fill="x", padx=16, pady=(16, 0))
        self._label(p, "Текст виден всем подключённым устройствам.", text_color=MUTED).pack(fill="x", padx=16)
        self.notes_text = ctk.CTkTextbox(p, fg_color=PANEL_ALT, text_color=TEXT, font=FONT_BODY, wrap="word")
        self.notes_text.pack(fill="both", expand=True, padx=16, pady=12)
        self.notes_base = self.state.notes
        self.notes_text.insert("1.0", self.notes_base)
        bar = ctk.CTkFrame(p, fg_color="transparent")
        bar.pack(fill="x", padx=16, pady=(0, 16))
        self.notes_status = self._label(bar, "", text_color=MUTED, font=FONT_SMALL)
        self.notes_status.pack(side="left", fill="x", expand=True)
        self._button(bar, "Сохранить", self.save_notes, True).pack(side="right")
        win.bind("<Control-s>", lambda e: self.save_notes())

    def _note_value(self):
        return self.notes_text.get("1.0", "end-1c") if self.notes_text else self.notes_base

    def save_notes(self):
        if self.notes_text:
            self.state.notes = self._note_value()
            self.notes_base = self.state.notes
            self.notes_status.configure(text="Сохранено в сессии")

    def _confirm_notes(self):
        if self.notes_text and self._note_value() != self.notes_base:
            answer = messagebox.askyesnocancel("Заметка", "Сохранить изменения заметки?", parent=self.root)
            if answer is None:
                return False
            if answer:
                self.save_notes()
        return True

    def _sync_notes(self):
        if not self.notes_text:
            return
        if self._note_value() == self.notes_base:
            self.notes_base = self.state.notes
            self.notes_text.delete("1.0", "end")
            self.notes_text.insert("1.0", self.notes_base)
            self.notes_status.configure(text="Обновлено с устройства")
        else:
            self.notes_status.configure(text="Есть новая версия с устройства")

    def open_settings(self):
        win = self._window("settings_win", "настройки", "520x430")
        if not win:
            return
        p = self._panel(win)
        self._label(p, "Настройки", font=FONT_TITLE).pack(fill="x", padx=20, pady=(16, 8))
        self._label(p, "Сеть", font=FONT_HEADING).pack(fill="x", padx=20)
        row = ctk.CTkFrame(p, fg_color="transparent")
        row.pack(fill="x", padx=20, pady=(4, 8))
        self._label(row, "Порт", width=64).pack(side="left")
        var = ctk.StringVar(value=str(self.port))
        ctk.CTkEntry(row, textvariable=var, width=100, height=36).pack(side="left")
        self._button(row, "Применить", lambda: self.apply_port(var.get()), width=100).pack(side="left", padx=8)
        self._label(p, "Хранение новых файлов", font=FONT_HEADING).pack(fill="x", padx=20, pady=(8, 0))
        self._label(p, textvariable=self.storage_var, text_color=MUTED,
                    wraplength=420).pack(fill="x", padx=20, pady=4)
        row = ctk.CTkFrame(p, fg_color="transparent")
        row.pack(fill="x", padx=20, pady=(0, 12))
        self._button(row, "Выбрать папку", self.choose_folder, width=140).pack(side="left")
        self._button(row, "Временная", self.use_temp, width=120).pack(side="left", padx=8)
        self._label(p, "Доступ", font=FONT_HEADING).pack(fill="x", padx=20)
        pin = ctk.BooleanVar(value=bool(self.state.pin))
        ctk.CTkSwitch(p, text="Запрашивать PIN", variable=pin,
                      command=lambda: self.apply_pin(pin.get()), text_color=TEXT,
                      progress_color=ACCENT).pack(anchor="w", padx=20, pady=8)
        self._label(p, textvariable=self.pin_var, font=FONT_BODY_BOLD).pack(fill="x", padx=20)
        self._label(p, "Настройки действуют до закрытия FileDrop.", text_color=MUTED,
                    font=FONT_SMALL).pack(fill="x", padx=20, pady=(12, 0))
        self._update_storage_hint()

    def choose_folder(self):
        if not self._available():
            return
        folder = filedialog.askdirectory(parent=self.settings_win or self.root)
        if folder:
            try:
                self.store.set_destination(folder)
                self._update_storage_hint()
            except OSError as e:
                messagebox.showerror("FileDrop", str(e), parent=self.root)

    def use_temp(self):
        if self._available():
            self.store.set_destination()
            self._update_storage_hint()

    def _update_storage_hint(self):
        is_temp = self.store.target() == self.store.temp
        self.storage_var.set("Временная папка" if is_temp else str(self.store.target()))
        if self.storage_hint:
            text = "Временно • сохраните нужные файлы перед выходом" if is_temp else "Новые файлы сохраняются в выбранную папку"
            if self.state.pin:
                text = f"PIN: {self.state.pin}  ·  " + text
            self.storage_hint.configure(text=text)

    def apply_pin(self, enabled):
        self.state.pin = f"{secrets.randbelow(10000):04d}" if enabled else None
        self.state.tokens.revoke_all()
        self.pin_var.set(f"PIN: {self.state.pin}" if self.state.pin else "PIN отключён")
        self._update_storage_hint()

    def _pause_idle(self):
        with self.state.transfers.lock:
            if self.state.transfers.active:
                return False
            self.state.transfers.accepting = False
            return True

    def _change_interface(self):
        if not self._available() or not self._pause_idle():
            messagebox.showinfo("FileDrop", "Завершите или отмените активные передачи.", parent=self.root)
            return
        if not self._confirm_notes():
            self.state.transfers.accepting = True
            return
        self._stop_for_rebind(None)

    def apply_port(self, value):
        try:
            port = int(value)
            if not 1 <= port <= 65535:
                raise ValueError
        except ValueError:
            messagebox.showerror("FileDrop", "Введите порт от 1 до 65535.", parent=self.root)
            return
        if port == self.port:
            return
        if not self._available() or not self._pause_idle():
            messagebox.showinfo("FileDrop", "Дождитесь окончания передачи.", parent=self.root)
            return
        if not self._confirm_notes():
            self.state.transfers.accepting = True
            return
        self._stop_for_rebind(port)

    def _stop_for_rebind(self, port):
        self.busy = True
        server = self.httpd
        def worker():
            stopped = server.stop()
            self.events.put(("rebind", (stopped, port)))
        threading.Thread(target=worker, daemon=True).start()

    def _after_rebind(self, stopped, port):
        self.busy = False
        if not stopped:
            # Listener is already closed; retry draining before allowing a new one.
            self.busy = True
            self.status_var.set("Завершение старых соединений…")
            self.root.after(500, lambda: self._stop_for_rebind(port))
            return
        self.httpd = None
        self.state.transfers.accepting = True
        for win in (self.settings_win, self.files_win, self.notes_win):
            if win is not None and win.winfo_exists():
                win.destroy()
        self.settings_win = self.files_win = self.notes_win = None
        self.tree = self.notes_text = None
        self.ips = list_local_ips()
        if self.ip_var.get() not in self.ips:
            self.ip_var.set(self.ips[0])
        self._build_interface_step()
        if port is not None:
            self.port = port
            self._start_main()

    def copy_url(self):
        self.root.clipboard_clear()
        self.root.clipboard_append(self.url_var.get())
        button = self.copy_btn
        button.configure(text="Скопировано")
        def restore():
            try:
                if button.winfo_exists():
                    button.configure(text="Копировать адрес")
            except TclError:
                pass
        self.root.after(1200, restore)

    def open_browser(self):
        webbrowser.open(self.url_var.get())

    def cancel_transfers(self):
        self.state.transfers.cancel_all()

    def _poll(self):
        try:
            while True:
                kind, value = self.events.get_nowait()
                if kind == "files":
                    self.refresh_list()
                elif kind == "notes":
                    self._sync_notes()
                elif kind == "rebind":
                    self._after_rebind(*value)
                elif kind == "saved":
                    self.busy = False
                    error, closing = value
                    self.refresh_list()
                    if error:
                        messagebox.showwarning("Сохранение", error, parent=self.root)
                        if closing:
                            self._resume()
                    elif closing:
                        self._finish_close()
                    else:
                        messagebox.showinfo("FileDrop", "Файлы сохранены.", parent=self.root)
                elif kind == "closed":
                    if value:
                        messagebox.showwarning("FileDrop", value, parent=self.root)
                    self.root.destroy()
                    return
        except queue.Empty:
            pass
        active = self.state.transfers.snapshot()
        if active:
            label, done, total, elapsed = active[0]
            speed = done / max(elapsed, 0.1)
            pct = min(100, 100*done/total) if total else 0
            self.transfer_var.set(f"{label[:30]} · {pct:.0f}% · {human_size(speed)}/с" +
                                  (f"  (+{len(active)-1})" if len(active)>1 else ""))
            if self.progress:
                self.progress.set(pct/100)
        else:
            self.transfer_var.set("Нет активных передач")
            if self.progress:
                self.progress.set(0)
        if self.cancel_button:
            self.cancel_button.configure(state="normal" if active else "disabled")
        if self.closing and not self.busy and not active:
            self._resolve_close()
        self.root.after(150, self._poll)

    def _resume(self):
        self.closing = False
        self.busy = False
        self.state.transfers.accepting = True

    def on_close(self):
        if self.closing or self.busy or not self._confirm_notes():
            return
        with self.state.transfers.lock:
            self.state.transfers.accepting = False
            active = bool(self.state.transfers.active)
        if active and not messagebox.askyesno("Активные передачи",
            "Сейчас идёт передача. Отменить её и закрыть FileDrop?", parent=self.root):
            self._resume()
            return
        self.closing = True
        if active:
            self.state.transfers.cancel_all(closing=True)
        else:
            self._resolve_close()

    def _resolve_close(self):
        self.busy = True
        unsaved = self.store.unsaved()
        if unsaved:
            answer = messagebox.askyesnocancel("Несохранённые файлы",
                f"Не сохранено файлов: {len(unsaved)}.\n\nДа — сохранить; Нет — удалить временные копии; Отмена — остаться.",
                parent=self.root)
            if answer is None:
                self._resume()
                return
            if answer:
                self._save_entries(unsaved, closing=True)
                return
        self._finish_close()

    def _finish_close(self):
        self.busy = True
        def worker():
            warning = None
            try:
                if self.httpd and not self.httpd.stop():
                    warning = f"Не все соединения завершились. Временные файлы оставлены: {self.store.temp}"
                else:
                    self.store.close()
            except OSError as e:
                warning = f"Не удалось очистить {self.store.temp}: {e}"
            self.events.put(("closed", warning))
        threading.Thread(target=worker, daemon=True).start()

    def run(self):
        self.root.mainloop()

def main():
    FileDropAppCTk().run()
