"""Графический интерфейс приложения balc."""

import ipaddress
import os
import queue
import shutil
import subprocess
import threading
import tkinter as tk
from datetime import datetime
from pathlib import Path
from tkinter import messagebox, simpledialog, ttk
from typing import Dict, Optional, Tuple

import config
from fleet import FleetManager
from inventory import Inventory
from models import PcStatus
from notify import Notifier
from store import History


class BalcApp:
    def __init__(self):
        self.root = tk.Tk()
        self.root.title(config.APP_TITLE)
        self.root.geometry("1280x760")
        self.root.minsize(960, 560)
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)

        icon_path = Path(__file__).with_name("icon.png")
        if icon_path.exists():
            try:
                self._icon = tk.PhotoImage(file=str(icon_path))
                self.root.iconphoto(True, self._icon)
            except tk.TclError:
                self._icon = None

        self.inventory = Inventory()
        self.history = History()
        self.notifier = Notifier()
        self.fleet = FleetManager(self.inventory, self.history, self.notifier)

        self._queue: "queue.Queue[Tuple[str, object]]" = queue.Queue()
        self._refresh_running = False
        self._rebuild_running = False
        self._power_running = False
        self._rename_running = False
        self._settings_running = False
        self._closing = False
        self._auto_ticks = 0
        self._sort_col = "name"
        self._sort_reverse = False
        self._sudo_password = None

        self._build_ui()
        self.log_line("Приложение запущено.")
        self.status_var.set("Подготовка...")
        self.source_var.set(f"База имён: {self.inventory.source}")
        self.root.after(300, self._initial_refresh)
        self.root.after(200, self._poll_queue)
        self.root.after(config.REFRESH_SECONDS * 1000, self._auto_refresh)

    def _build_ui(self) -> None:
        style = ttk.Style()
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure("Treeview", rowheight=26, font=("DejaVu Sans", 10))
        style.configure("Treeview.Heading", font=("DejaVu Sans", 10, "bold"))

        menubar = tk.Menu(self.root)
        fleet_menu = tk.Menu(menubar, tearoff=0)
        fleet_menu.add_command(label="Обновить", command=self.refresh_all)
        fleet_menu.add_command(label="Найти ПК", command=self.discover_async)
        fleet_menu.add_command(label="Подсети…", command=self.edit_subnets)
        fleet_menu.add_separator()
        fleet_menu.add_command(label="Мастер-пароль…", command=self.unlock_token)
        fleet_menu.add_command(label="Забыть токен", command=self.forget_token)
        fleet_menu.add_command(label="Токен GitHub (простой)…", command=self.edit_token)
        fleet_menu.add_separator()
        fleet_menu.add_command(label="Пароль sudo…", command=self.set_sudo_password)
        fleet_menu.add_command(label="Забыть пароль sudo", command=self.forget_sudo_password)
        fleet_menu.add_separator()
        fleet_menu.add_command(label="Выход", command=self.on_close)
        menubar.add_cascade(label="Парк", menu=fleet_menu)

        pc_menu = tk.Menu(menubar, tearoff=0)
        pc_menu.add_command(label="Пересобрать", command=self.rebuild_selected)
        pc_menu.add_command(label="Обновить отстающие", command=self.rebuild_needed)
        pc_menu.add_separator()
        pc_menu.add_command(label="Перезагрузить ПК", command=self.reboot_selected)
        pc_menu.add_command(label="Перезагрузить все ПК", command=self.reboot_all)
        pc_menu.add_command(label="Выключить ПК", command=self.shutdown_selected)
        pc_menu.add_command(label="Выключить все ПК", command=self.shutdown_all)
        pc_menu.add_separator()
        pc_menu.add_command(label="Переименовать", command=self.rename_selected)
        pc_menu.add_command(label="Открыть SSH", command=self.open_ssh)
        pc_menu.add_command(label="Копировать IP", command=self.copy_ip)
        menubar.add_cascade(label="ПК", menu=pc_menu)

        help_menu = tk.Menu(menubar, tearoff=0)
        help_menu.add_command(label="О программе", command=self.about)
        menubar.add_cascade(label="Помощь", menu=help_menu)
        self.root.config(menu=menubar)

        top = ttk.Frame(self.root, padding=(10, 8))
        top.pack(fill="x")
        self.btn_refresh = ttk.Button(top, text="Обновить", command=self.refresh_all)
        self.btn_refresh.pack(side="left")
        self.btn_discover = ttk.Button(top, text="Найти ПК", command=self.discover_async)
        self.btn_discover.pack(side="left", padx=(6, 0))
        self.btn_rebuild = ttk.Button(top, text="Пересобрать", command=self.rebuild_selected)
        self.btn_rebuild.pack(side="left", padx=(6, 0))
        self.btn_rebuild_needed = ttk.Button(
            top, text="Обновить отстающие", command=self.rebuild_needed
        )
        self.btn_rebuild_needed.pack(side="left", padx=(6, 0))
        self.btn_reboot = ttk.Button(top, text="Перезагрузить ПК", command=self.reboot_selected)
        self.btn_reboot.pack(side="left", padx=(6, 0))
        self.btn_shutdown = ttk.Button(top, text="Выключить ПК", command=self.shutdown_selected)
        self.btn_shutdown.pack(side="left", padx=(6, 0))
        self.btn_rename = ttk.Button(top, text="Переименовать", command=self.rename_selected)
        self.btn_rename.pack(side="left", padx=(6, 0))
        self.btn_subnets = ttk.Button(top, text="Подсети…", command=self.edit_subnets)
        self.btn_subnets.pack(side="left", padx=(6, 0))

        self.auto_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(top, text="Автообновление", variable=self.auto_var).pack(
            side="left", padx=(14, 0)
        )

        search_frame = ttk.Frame(top)
        search_frame.pack(side="right")
        ttk.Label(search_frame, text="Поиск:").pack(side="left", padx=(0, 4))
        self.search_var = tk.StringVar()
        self.search_var.trace_add("write", lambda *_: self.render())
        ttk.Entry(search_frame, textvariable=self.search_var, width=26).pack(side="left")

        paned = ttk.PanedWindow(self.root, orient="horizontal")
        paned.pack(fill="both", expand=True, padx=10, pady=(0, 6))

        left = ttk.Frame(paned)
        right = ttk.Frame(paned)
        paned.add(left, weight=4)
        paned.add(right, weight=2)

        columns = ("name", "ip", "state", "build", "commit", "built", "checked", "error")
        headings = {
            "name": "Имя",
            "ip": "IP",
            "state": "Сеть",
            "build": "Обновление",
            "commit": "Коммит",
            "built": "Обновлён",
            "checked": "Проверен",
            "error": "Ошибка",
        }
        widths = {
            "name": 180,
            "ip": 120,
            "state": 100,
            "build": 110,
            "commit": 130,
            "built": 140,
            "checked": 130,
            "error": 300,
        }
        self.tree = ttk.Treeview(left, columns=columns, show="headings", selectmode="browse")
        for column in columns:
            self.tree.heading(
                column,
                text=headings[column],
                command=lambda col=column: self.sort_by(col),
            )
            self.tree.column(
                column,
                width=widths[column],
                anchor="w",
                stretch=column in ("name", "error"),
            )
        self.tree.tag_configure("online", foreground="#0b6b2f")
        self.tree.tag_configure("offline", foreground="#777777")
        self.tree.tag_configure("error", foreground="#b00020")
        self.tree.tag_configure("stale", foreground="#a15c00")
        self.tree.tag_configure("building", foreground="#0050a0")
        self.tree.bind("<<TreeviewSelect>>", lambda _event: self.on_select())
        self.tree.bind("<Button-3>", self.show_context_menu)
        self.tree.bind("<Double-1>", lambda _event: self.open_ssh())

        tree_vscroll = ttk.Scrollbar(left, orient="vertical", command=self.tree.yview)
        tree_hscroll = ttk.Scrollbar(left, orient="horizontal", command=self.tree.xview)
        self.tree.configure(
            yscrollcommand=tree_vscroll.set,
            xscrollcommand=tree_hscroll.set,
        )
        self.tree.grid(row=0, column=0, sticky="nsew")
        tree_vscroll.grid(row=0, column=1, sticky="ns")
        tree_hscroll.grid(row=1, column=0, sticky="ew")
        left.grid_rowconfigure(0, weight=1)
        left.grid_columnconfigure(0, weight=1)

        self.context_menu = tk.Menu(self.root, tearoff=0)
        self.context_menu.add_command(label="Пересобрать", command=self.rebuild_selected)
        self.context_menu.add_command(label="Обновить отстающие", command=self.rebuild_needed)
        self.context_menu.add_separator()
        self.context_menu.add_command(label="Перезагрузить ПК", command=self.reboot_selected)
        self.context_menu.add_command(label="Выключить ПК", command=self.shutdown_selected)
        self.context_menu.add_separator()
        self.context_menu.add_command(label="Переименовать", command=self.rename_selected)
        self.context_menu.add_command(label="Открыть SSH", command=self.open_ssh)
        self.context_menu.add_command(label="Копировать IP", command=self.copy_ip)
        self.context_menu.add_separator()
        self.context_menu.add_command(label="Обновить", command=self.refresh_async)

        details_frame = ttk.LabelFrame(right, text="Состояние ПК", padding=6)
        details_frame.pack(fill="both", expand=True)
        self.details = tk.Text(
            details_frame,
            wrap="word",
            width=50,
            height=24,
            state="disabled",
            font=("DejaVu Sans Mono", 9),
        )
        details_scroll = ttk.Scrollbar(
            details_frame, orient="vertical", command=self.details.yview
        )
        self.details.configure(yscrollcommand=details_scroll.set)
        self.details.pack(side="left", fill="both", expand=True)
        details_scroll.pack(side="right", fill="y")

        log_frame = ttk.LabelFrame(self.root, text="Журнал", padding=4)
        log_frame.pack(fill="x", padx=10, pady=(0, 8))
        self.log = tk.Text(
            log_frame,
            height=7,
            wrap="word",
            state="normal",
            font=("DejaVu Sans Mono", 9),
        )
        log_scroll = ttk.Scrollbar(log_frame, orient="vertical", command=self.log.yview)
        self.log.configure(yscrollcommand=log_scroll.set)
        # Журнал только для чтения, но текст можно выделять и копировать.
        self.log.bind("<Key>", self._log_key_guard)
        self.log.bind("<Control-c>", lambda _e: self.log.event_generate("<<Copy>>"))
        self.log.bind("<Control-a>", self._log_select_all)
        self.log_menu = tk.Menu(self.root, tearoff=0)
        self.log_menu.add_command(label="Копировать", command=self._log_copy)
        self.log_menu.add_command(label="Выделить всё", command=self._log_select_all)
        self.log_menu.add_command(label="Копировать всё", command=self._log_copy_all)
        self.log.bind("<Button-3>", self._log_context_menu)
        self.log.pack(side="left", fill="both", expand=True)
        log_scroll.pack(side="right", fill="y")

        bottom = ttk.Frame(self.root, padding=(10, 4))
        bottom.pack(fill="x", side="bottom")
        self.status_var = tk.StringVar(value="Готово")
        self.source_var = tk.StringVar(value="")
        ttk.Label(bottom, textvariable=self.status_var).pack(side="left")
        ttk.Label(bottom, textvariable=self.source_var).pack(side="right")

    def _initial_refresh(self) -> None:
        # Всегда сканируем сеть при запуске: находим и новые ПК, а не только
        # уже известные из инвентаря.
        self.refresh_async(discover=True)

    def _poll_queue(self) -> None:
        if self._closing:
            return
        try:
            while True:
                kind, payload = self._queue.get_nowait()
                if kind == "log":
                    self.log_line(str(payload))
                elif kind == "status":
                    self.status_var.set(str(payload))
                elif kind == "refresh_done":
                    self.on_refresh_done()
                elif kind == "refresh_finished":
                    self._refresh_running = False
                    self._update_busy()
                    self.status_var.set(self._summary())
                elif kind == "error":
                    self.log_line(f"ОШИБКА: {payload}")
                    self.notifier.error(str(payload))
                    self.status_var.set(str(payload))
                elif kind == "rebuild_done":
                    mac, ok, message = payload  # type: ignore[misc]
                    self.on_rebuild_done(str(mac), bool(ok), str(message))
                elif kind == "batch_rebuild_done":
                    ok_count, fail_count, total = payload  # type: ignore[misc]
                    self._rebuild_running = False
                    self._update_busy()
                    self.log_line(
                        f"Запуск обновления завершён: запущено {ok_count} из {total}, "
                        f"ошибок запуска {fail_count}."
                    )
                    self.status_var.set(self._summary())
                    if fail_count:
                        messagebox.showwarning(
                            "Обновление",
                            f"Запущено: {ok_count} из {total}.\n"
                            f"Не удалось запустить: {fail_count}.\n"
                            "Подробности — в журнале.",
                        )
                    else:
                        messagebox.showinfo(
                            "Обновление",
                            f"Обновление запущено на {ok_count} ПК.\n"
                            "Состояние будет обновляться автоматически.",
                        )
                    self.root.after(1000, self.refresh_async)
                elif kind == "rename_done":
                    ok, message = payload  # type: ignore[misc]
                    self._rename_running = False
                    self._update_busy()
                    self.log_line(f"Имя: {message}")
                    if not ok:
                        messagebox.showerror("Имя ПК", str(message))
                    self.render()
                    self.status_var.set(self._summary())
                elif kind == "power_done":
                    mac, action, ok, message, name = payload  # type: ignore[misc]
                    self._power_running = False
                    self._update_busy()
                    spec = config.POWER_ACTIONS.get(str(action), {})
                    title = spec.get('title', str(action))
                    self.log_line(f"{name}: {title.lower()} — {'успешно' if ok else 'ошибка'}: {message}")
                    if ok:
                        messagebox.showinfo(title, f"{name}: {message}")
                    else:
                        messagebox.showerror(title, f"{name}: {message}")
                    self.status_var.set(self._summary())
                    self.root.after(1500, self.refresh_async)
                elif kind == "batch_power_done":
                    action, ok_count, fail_count, total = payload  # type: ignore[misc]
                    self._power_running = False
                    self._update_busy()
                    spec = config.POWER_ACTIONS.get(str(action), {})
                    title = spec.get('title', str(action))
                    self.log_line(
                        f"{title}: отправлено {ok_count} из {total}, ошибок {fail_count}."
                    )
                    self.status_var.set(self._summary())
                    if fail_count:
                        messagebox.showwarning(
                            title,
                            f"Команда отправлена: {ok_count} из {total}.\n"
                            f"Не удалось отправить: {fail_count}.\n"
                            "Подробности — в журнале.",
                        )
                    else:
                        messagebox.showinfo(
                            title,
                            f"Команда отправлена на {ok_count} ПК.",
                        )
                    self.root.after(5000, self.refresh_async)
                elif kind == "settings_done":
                    ok, message = payload  # type: ignore[misc]
                    self._settings_running = False
                    self._update_busy()
                    self.log_line(f"Подсети: {message}")
                    if not ok:
                        messagebox.showerror("Подсети", str(message))
                    self.source_var.set(f"База имён: {self.inventory.source}")
                    self.status_var.set(self._summary())
                elif kind == "push_done":
                    ok, message = payload  # type: ignore[misc]
                    self.log_line(f"GitHub: {message}")
                    self.status_var.set(str(message))
                    if not ok:
                        self.history.event("error", f"GitHub: {message}")
                        messagebox.showwarning("GitHub", str(message))
                    else:
                        # GitHub — истина: сразу забираем свежий инвентарь
                        # в системную копию /etc/nixos/apps/inventory.json.
                        self._sync_system_inventory()
                    self.source_var.set(f"База имён: {self.inventory.source}")
                    self.render()
        except queue.Empty:
            pass
        self.root.after(200, self._poll_queue)

    def _auto_refresh(self) -> None:
        if self._closing:
            return
        if (
            self.auto_var.get()
            and not self._refresh_running
            and not self._rebuild_running
            and not self._power_running
            and not self._rename_running
            and not self._settings_running
        ):
            # Раз в ~10 минут дополнительно сканируем сеть: находим новые ПК,
            # которые включились позже (Wi-Fi-сон, перезагрузки).
            self._auto_ticks += 1
            self.refresh_async(discover=(self._auto_ticks % 10 == 0))
        self.root.after(config.REFRESH_SECONDS * 1000, self._auto_refresh)

    def _update_busy(self) -> None:
        busy = (
            self._refresh_running
            or self._rebuild_running
            or self._power_running
            or self._rename_running
            or self._settings_running
        )
        state = "disabled" if busy else "normal"
        for button in (
            self.btn_refresh,
            self.btn_discover,
            self.btn_rebuild,
            self.btn_rebuild_needed,
            self.btn_reboot,
            self.btn_shutdown,
            self.btn_rename,
            self.btn_subnets,
        ):
            button.configure(state=state)
        try:
            self.root.configure(cursor="watch" if busy else "")
        except tk.TclError:
            pass

    def refresh_async(self, discover: bool = False, force_reload: bool = False) -> None:
        if self._refresh_running:
            return
        if self._rebuild_running or self._power_running or self._rename_running or self._settings_running:
            self.log_line("Дождитесь завершения текущей операции.")
            return
        self._refresh_running = True
        self._update_busy()
        self.status_var.set("Поиск ПК..." if discover else "Опрос парка...")
        threading.Thread(
            target=self._refresh_worker,
            args=(discover, force_reload),
            daemon=True,
        ).start()

    def refresh_all(self) -> None:
        """«Обновить»: полное обновление — заново прочитать GitHub и сеть."""
        self.refresh_async(discover=True, force_reload=True)

    def _refresh_worker(self, discover: bool, force_reload: bool) -> None:
        try:
            self.fleet.refresh(
                discover=discover,
                force_reload=force_reload,
                progress=lambda message: self._queue.put(("log", message)),
            )
            self._queue.put(("refresh_done", None))
        except Exception as exc:
            self._queue.put(("error", f"Ошибка обновления: {exc}"))
        finally:
            self._queue.put(("refresh_finished", None))

    def discover_async(self) -> None:
        self.refresh_async(discover=True)

    def on_refresh_done(self) -> None:
        self.render()
        self.source_var.set(self._source_text())
        self.status_var.set(self._summary())
        self._update_busy()

    def _source_text(self) -> str:
        target = PcStatus.short_commit(self.fleet.target_commit)
        source = self.fleet.target_source or "—"
        return f"База имён: {self.inventory.source} · Цель: {target} ({source})"

    def _summary(self) -> str:
        total, online, need, errors = self.fleet.summary()
        target = PcStatus.short_commit(self.fleet.target_commit)
        return (
            f"Цель: {target} · Всего: {total} · В сети: {online} · "
            f"Требуют обновления: {need} · Ошибки: {errors}"
        )

    def _build_label(self, status: PcStatus) -> str:
        target = self.fleet.target_commit
        if status.is_syncing():
            return "идёт"
        if status.has_error:
            return "ошибка"
        if target:
            if status.needs_fleet_update(target):
                return "требуется"
            if status.success_commit or status.synced_commit == target:
                return "актуально"
        if not status.online:
            known = status.success_commit or status.synced_commit or status.remote_commit
            return "актуально?" if known else "—"
        if status.success_commit:
            return "готово"
        return "нет данных"

    def _commit_label(self, status: PcStatus) -> str:
        target = self.fleet.target_commit
        success = status.short_commit(status.success_commit)
        remote = status.short_commit(status.remote_commit)
        synced = status.short_commit(status.synced_commit)
        target_s = status.short_commit(target)
        if target and status.needs_fleet_update(target):
            current = success or synced or remote or "—"
            return f"{current} → {target_s}"
        if target and not status.needs_fleet_update(target):
            # Если цель достигнута, показываем фактическую собранную ревизию;
            # при assets-only она может отличаться от target — это нормально.
            return success or target_s or synced or remote or "—"
        if status.stale and status.success_commit and status.remote_commit:
            return f"{success} → {remote}"
        if status.success_commit:
            return success
        if status.remote_commit:
            return f"→ {remote}"
        return "—"

    def _sort_key(self, item: Tuple[str, Dict, PcStatus]):
        mac, record, status = item
        column = self._sort_col
        if column == "name":
            return str(record.get("name") or "яяя").lower()
        if column == "ip":
            return str(status.ip or record.get("ip") or "")
        if column == "state":
            return status.state_label
        if column == "build":
            return self._build_label(status)
        if column == "commit":
            return status.success_commit or status.remote_commit or ""
        if column == "built":
            return self._iso_ts(status.last_success_at)
        if column == "checked":
            return status.checked_at or 0.0
        if column == "error":
            return status.error or status.last_error or ""
        return mac

    def sort_by(self, column: str) -> None:
        if self._sort_col == column:
            self._sort_reverse = not self._sort_reverse
        else:
            self._sort_col = column
            self._sort_reverse = False
        self.render()

    def render(self) -> None:
        selected = self.selected_mac()
        query = self.search_var.get().strip().lower()
        rows = self.fleet.rows()
        rows.sort(key=self._sort_key, reverse=self._sort_reverse)

        children = self.tree.get_children()
        if children:
            self.tree.delete(*children)

        target = self.fleet.target_commit
        for mac, record, status in rows:
            name = str(record.get("name") or "Без имени")
            ip = status.ip or str(record.get("ip") or "—")
            if status.online:
                state = "в сети"
            elif target and status.needs_fleet_update_offline(target):
                state = "оффлайн (нужна)"
            else:
                state = "оффлайн"
            build = self._build_label(status)
            commit = self._commit_label(status)
            built = self._format_iso(status.last_success_at)
            checked = self._format_time(status.checked_at)
            error = " ".join((status.error or status.last_error or "").split())
            if len(error) > 90:
                error = error[:87] + "..."
            haystack = f"{name} {ip} {mac} {state} {build} {commit} {built} {error}".lower()
            if query and query not in haystack:
                continue

            if not status.online:
                tag = "stale" if (target and status.needs_fleet_update_offline(target)) else "offline"
            elif status.is_syncing():
                tag = "building"
            elif status.has_error:
                tag = "error"
            elif target and status.needs_fleet_update(target):
                tag = "stale"
            else:
                tag = "online"

            self.tree.insert(
                "",
                "end",
                iid=mac or f"ip:{ip}",
                values=(name, ip, state, build, commit, built, checked, error),
                tags=(tag,),
            )

        if selected and self.tree.exists(selected):
            self.tree.selection_set(selected)
            self.on_select()
        elif self.tree.get_children():
            first = self.tree.get_children()[0]
            self.tree.selection_set(first)
            self.on_select()
        else:
            self._show_details(None)

    def selected_mac(self) -> Optional[str]:
        selection = self.tree.selection()
        return selection[0] if selection else None

    def on_select(self) -> None:
        mac = self.selected_mac()
        if not mac:
            self._show_details(None)
            return
        for row_mac, record, status in self.fleet.rows():
            if row_mac == mac:
                self._show_details((record, status))
                return
        self._show_details(None)

    def _show_details(self, data: Optional[Tuple[Dict, PcStatus]]) -> None:
        if data is None:
            target = PcStatus.short_commit(self.fleet.target_commit)
            text = (
                "Выберите ПК в списке.\n\n"
                f"Целевой коммит парка: {target or '—'}"
            )
        else:
            record, status = data
            target = self.fleet.target_commit
            target_s = PcStatus.short_commit(target) or "—"
            if target:
                needs = status.needs_fleet_update(target) or (
                    not status.online and status.needs_fleet_update_offline(target)
                )
            else:
                needs = status.stale
            verdict = "ДА" if needs else "НЕТ"
            hint = status.update_hint(target)
            state = status.fleet_state(target)
            lines = [
                f"Имя: {record.get('name') or 'Без имени'}",
                f"MAC: {status.mac or '—'}",
                f"IP: {status.ip or record.get('ip') or '—'}",
                f"Состояние: {state}",
                f"Требуется обновление: {verdict}",
                f"Целевой коммит парка: {target_s}",
                f"Hostname: {status.hostname or '—'}",
                f"Machine-ID: {status.machine_id or '—'}",
                f"NixOS: {status.nixos_version or '—'}",
                f"Поколение: {status.generation or '—'}",
                f"Ревизия: {status.revision or '—'}",
                "",
                f"Последняя проверка: {self._format_time(status.checked_at)}",
                f"Последний результат: {status.last_result or '—'}",
                f"Последняя успешная сборка: {self._format_iso(status.last_success_at)}",
                f"Успешный коммит: {status.success_commit or '—'}",
                f"Синхронизированный коммит: {status.synced_commit or '—'}",
                f"Коммит, видимый ПК: {status.remote_commit or '—'}",
                f"Сборка активна: {status.rebuild_active or '—'}",
                f"Синхронизация активна: {status.sync_active or '—'}",
                f"Uptime: {status.uptime or '—'}",
                f"Диск: {status.disk or '—'}",
                f"/nix/store: {status.store_size or '—'}",
            ]
            if hint:
                lines.extend(["", f"Причина: {hint}"])
            elif (
                target
                and not needs
                and status.success_commit
                and status.success_commit != target
                and status.synced_commit == target
                and status.last_result == "assets-only"
            ):
                lines.extend(
                    [
                        "",
                        "Примечание: целевой коммит достигнут без пересборки "
                        "(изменения только в данных/инвентаре); последняя "
                        "успешная сборка осталась на прежней ревизии.",
                    ]
                )
            if status.error:
                lines.extend(["", f"Ошибка связи: {status.error}"])
            if status.last_error:
                lines.extend(["", f"Ошибка: {status.last_error}"])
            text = "\n".join(lines)

        self.details.configure(state="normal")
        self.details.delete("1.0", "end")
        self.details.insert("1.0", text)
        self.details.configure(state="disabled")

    @staticmethod
    def _format_time(timestamp: float) -> str:
        if not timestamp:
            return "—"
        try:
            return datetime.fromtimestamp(timestamp).strftime("%d.%m.%Y %H:%M")
        except (OSError, ValueError):
            return "—"

    @staticmethod
    def _format_iso(value: str) -> str:
        """ISO-время из status.json в читаемый вид."""
        if not value:
            return "—"
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return parsed.astimezone().strftime("%d.%m.%Y %H:%M")
        except ValueError:
            return "—"

    @staticmethod
    def _iso_ts(value: str) -> datetime:
        """ISO-время для сортировки; некорректное считается самым старым."""
        if not value:
            return datetime.min
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return parsed.astimezone().replace(tzinfo=None)
        except ValueError:
            return datetime.min

    def show_context_menu(self, event) -> None:
        row = self.tree.identify_row(event.y)
        if not row:
            return
        self.tree.selection_set(row)
        self.on_select()
        self.context_menu.tk_popup(event.x_root, event.y_root)

    def rebuild_selected(self) -> None:
        mac = self.selected_mac()
        if not mac:
            messagebox.showinfo("Пересборка", "Сначала выберите ПК.")
            return
        if self._rebuild_running or self._power_running:
            messagebox.showinfo("Пересборка", "Пересборка уже выполняется.")
            return
        status = self.fleet.statuses.get(mac)
        if status is None or not status.online:
            messagebox.showerror("Пересборка", "ПК не в сети.")
            return

        name = self.fleet.display_name(mac)
        if not messagebox.askyesno(
            "Пересборка",
            (
                f"Запустить пересборку на ПК «{name}»?\n\n"
                "Будет скачан GitHub и собрана система. Это может занять несколько минут."
            ),
        ):
            return
        if not self.ensure_sudo_password("Пересобрать"):
            return

        old_attempt = status.last_attempt_at
        self._rebuild_running = True
        self._update_busy()
        self.status_var.set(f"Пересборка: {name}")
        self.log_line(f"{name}: запуск пересборки...")
        threading.Thread(
            target=self._rebuild_worker,
            args=(mac, old_attempt, self._sudo_password),
            daemon=True,
        ).start()

    def _rebuild_worker(self, mac: str, old_attempt: str, sudo_password: Optional[str]) -> None:
        name = self.fleet.display_name(mac)
        try:
            ok, message = self.fleet.request_rebuild(mac, sudo_password=sudo_password)
            if not ok:
                self._queue.put(("rebuild_done", (mac, False, message)))
                return
            self._queue.put(("log", f"{name}: {message}"))
            ok, message, _status = self.fleet.wait_rebuild(
                mac,
                old_attempt,
                progress=lambda text: self._queue.put(("log", f"{name}: {text}")),
            )
        except Exception as exc:
            ok, message = False, f"ошибка: {exc}"
        self._queue.put(("rebuild_done", (mac, ok, message)))

    def on_rebuild_done(self, mac: str, ok: bool, message: str) -> None:
        self._rebuild_running = False
        self._update_busy()
        name = self.fleet.display_name(mac)
        self.log_line(f"{name}: {'успешно' if ok else 'ошибка'}: {message}")
        if ok:
            messagebox.showinfo("Пересборка", f"{name}: {message}")
        else:
            messagebox.showerror("Пересборка", f"{name}: {message}")
        self.root.after(500, self.refresh_async)

    def rebuild_needed(self) -> None:
        if self._rebuild_running or self._power_running:
            messagebox.showinfo("Обновление", "Операция уже выполняется.")
            return
        target = self.fleet.target_commit
        if not target:
            messagebox.showinfo(
                "Обновление",
                "Целевой коммит парка неизвестен. Нажмите «Обновить» и повторите.",
            )
            return
        actionable = self.fleet.actionable_updates()
        pending_offline = [
            item
            for item in self.fleet.needing_update(online_only=False)
            if not item[2].online
        ]
        if not actionable and not pending_offline:
            messagebox.showinfo(
                "Обновление",
                f"Все ПК соответствуют целевому коммиту {PcStatus.short_commit(target)}.",
            )
            return
        if not actionable and pending_offline:
            names = ", ".join(
                self.fleet.display_name(mac) for mac, _r, _s in pending_offline[:6]
            )
            extra = "…" if len(pending_offline) > 6 else ""
            messagebox.showinfo(
                "Обновление",
                "Нет доступных по сети ПК, требующих обновления.\n\n"
                f"Оффлайн и требуют обновления: {names}{extra}\n"
                "Они будут обновлены после включения (таймером или вручную).",
            )
            return

        names = [self.fleet.display_name(mac) for mac, _r, _s in actionable]
        preview = "\n".join(f"• {name}" for name in names[:12])
        if len(names) > 12:
            preview += f"\n… и ещё {len(names) - 12}"
        note = ""
        if pending_offline:
            off_names = ", ".join(
                self.fleet.display_name(mac) for mac, _r, _s in pending_offline[:5]
            )
            more = "…" if len(pending_offline) > 5 else ""
            note = (
                f"\n\nЕщё оффлайн и требуют обновления: {off_names}{more} "
                "(обновятся после включения)."
            )
        if not messagebox.askyesno(
            "Обновить отстающие",
            (
                f"Целевой коммит: {PcStatus.short_commit(target)}\n"
                f"Запустить обновление на {len(names)} ПК?\n\n{preview}{note}\n\n"
                "На каждом ПК будет запущена синхронизация/сборка из GitHub. "
                "Это может занять несколько минут."
            ),
        ):
            return
        if not self.ensure_sudo_password("Обновить отстающие"):
            return

        self._rebuild_running = True
        self._update_busy()
        self.status_var.set(f"Запуск обновления: {len(names)} ПК")
        self.log_line(
            f"Запуск обновления отстающих ПК: {len(names)} (цель {PcStatus.short_commit(target)})"
        )
        threading.Thread(
            target=self._batch_rebuild_worker,
            args=(actionable, self._sudo_password),
            daemon=True,
        ).start()

    def _batch_rebuild_worker(self, items, sudo_password: Optional[str]) -> None:
        ok_count = 0
        fail_count = 0
        for mac, _record, _status in items:
            name = self.fleet.display_name(mac)
            try:
                ok, message = self.fleet.request_rebuild(mac, sudo_password=sudo_password)
            except Exception as exc:
                ok, message = False, f"ошибка: {exc}"
            if ok:
                ok_count += 1
                self._queue.put(("log", f"{name}: {message}"))
            else:
                fail_count += 1
                self._queue.put(("log", f"{name}: ошибка запуска — {message}"))
        self._queue.put(("batch_rebuild_done", (ok_count, fail_count, len(items))))

    def reboot_selected(self) -> None:
        self._power_selected("reboot")

    def shutdown_selected(self) -> None:
        self._power_selected("shutdown")

    def reboot_all(self) -> None:
        self._power_all("reboot")

    def shutdown_all(self) -> None:
        self._power_all("shutdown")

    def _power_selected(self, action: str) -> None:
        spec = config.POWER_ACTIONS.get(action)
        if spec is None:
            return
        mac = self.selected_mac()
        if not mac:
            messagebox.showinfo(spec["title"], "Сначала выберите ПК.")
            return
        if self._power_running or self._rebuild_running:
            messagebox.showinfo(spec["title"], "Сейчас выполняется другая операция.")
            return
        status = self.fleet.statuses.get(mac)
        if status is None or not status.online:
            messagebox.showerror(spec["title"], "ПК не в сети.")
            return
        name = self.fleet.display_name(mac)
        confirm = messagebox.askyesno(
            spec["title"],
            f"{spec['verb']} ПК «{name}»?\n\n"
            "Команда будет отправлена по SSH на выбранный ПК.",
            icon="warning",
        )
        if not confirm:
            return
        if not self.ensure_sudo_password(spec["verb"]):
            return
        self._power_running = True
        self._update_busy()
        self.status_var.set(f"{spec['doing']}: {name}")
        self.log_line(f"{name}: {spec['doing'].lower()}...")
        threading.Thread(
            target=self._power_worker,
            args=(mac, action, self._sudo_password),
            daemon=True,
        ).start()

    def _power_worker(self, mac: str, action: str, sudo_password: Optional[str]) -> None:
        name = self.fleet.display_name(mac)
        try:
            ok, message = self.fleet.request_power(mac, action, sudo_password=sudo_password)
        except Exception as exc:
            ok, message = False, f"ошибка: {exc}"
        self._queue.put(("power_done", (mac, action, ok, message, name)))

    def _power_all(self, action: str) -> None:
        spec = config.POWER_ACTIONS.get(action)
        if spec is None:
            return
        if self._power_running or self._rebuild_running:
            messagebox.showinfo(spec["title"], "Сейчас выполняется другая операция.")
            return
        targets = self.fleet.online_targets()
        if not targets:
            messagebox.showinfo(spec["title"], "Нет доступных по сети ПК.")
            return
        names = [self.fleet.display_name(mac) for mac, _r, _s in targets]
        preview = "\n".join(f"• {name}" for name in names[:12])
        if len(names) > 12:
            preview += f"\n… и ещё {len(names) - 12}"
        confirm = messagebox.askyesno(
            spec["title"],
            f"{spec['verb_all']} ({len(names)} ПК)?\n\n{preview}\n\n"
            "Команда будет отправлена на все ПК, которые сейчас в сети.\n"
            "Действие необратимо.",
            icon="warning",
        )
        if not confirm:
            return
        if not self.ensure_sudo_password(spec["verb_all"]):
            return
        self._power_running = True
        self._update_busy()
        self.status_var.set(f"{spec['doing']}: {len(names)} ПК")
        self.log_line(f"{spec['title']}: отправка на {len(names)} ПК")
        threading.Thread(
            target=self._batch_power_worker,
            args=(targets, action, self._sudo_password),
            daemon=True,
        ).start()

    def _batch_power_worker(self, items, action: str, sudo_password: Optional[str]) -> None:
        ok_count = 0
        fail_count = 0
        for mac, _record, _status in items:
            name = self.fleet.display_name(mac)
            try:
                ok, message = self.fleet.request_power(mac, action, sudo_password=sudo_password)
            except Exception as exc:
                ok, message = False, f"ошибка: {exc}"
            if ok:
                ok_count += 1
                self._queue.put(("log", f"{name}: {message}"))
            else:
                fail_count += 1
                self._queue.put(("log", f"{name}: ошибка — {message}"))
        self._queue.put(("batch_power_done", (action, ok_count, fail_count, len(items))))

    def rename_selected(self) -> None:
        mac = self.selected_mac()
        if not mac:
            messagebox.showinfo("Имя ПК", "Сначала выберите ПК.")
            return
        if self._rename_running:
            return
        old_name = self.inventory.name_for(mac)
        new_name = simpledialog.askstring(
            "Имя ПК",
            f"Новое имя для {old_name or mac}:",
            initialvalue=old_name,
            parent=self.root,
        )
        if new_name is None:
            return
        new_name = new_name.strip()
        if not new_name:
            return
        if not self.ensure_token():
            return
        self._rename_running = True
        self._update_busy()
        self.status_var.set("Сохранение имени...")
        threading.Thread(
            target=self._rename_worker,
            args=(mac, new_name),
            daemon=True,
        ).start()

    def _rename_worker(self, mac: str, name: str) -> None:
        try:
            ok, message = self.inventory.set_name(mac, name)
        except Exception as exc:
            ok, message = False, f"ошибка: {exc}"
        self._queue.put(("rename_done", (ok, message)))
        if ok:
            self._push_worker()

    def _push_worker(self) -> None:
        """Отправка инвентаря в GitHub в фоне: интерфейс не блокируется."""

        def run() -> None:
            try:
                ok, message = self.inventory.push()
            except Exception as exc:
                ok, message = False, f"ошибка: {exc}"
            self._queue.put(("push_done", (ok, message)))

        threading.Thread(target=run, daemon=True).start()

    def _sync_system_inventory(self) -> None:
        """Подтянуть свежий inventory.json из GitHub в /etc/nixos/apps/.

        Запускает службу синка: изменение только инвентаря не вызывает
        пересборку, скрипт лишь обновляет системную копию файла.
        """
        sudo_password = self._sudo_password

        def _needs_password(text: str) -> bool:
            lowered = (text or "").lower()
            return any(
                marker in lowered
                for marker in (
                    "password is required",
                    "a password is required",
                    "no password was provided",
                    "требуется пароль",
                    "пароль не предоставлен",
                    "необходим пароль",
                )
            )

        def run() -> None:
            try:
                result = subprocess.run(
                    ["sudo", "-n", config.SYNC_COMMAND],
                    capture_output=True,
                    text=True,
                    timeout=600,
                )
                detail = (result.stderr or result.stdout).strip()
                if result.returncode != 0 and _needs_password(detail) and sudo_password:
                    result = subprocess.run(
                        ["sudo", "-S", "-p", "", config.SYNC_COMMAND],
                        input=sudo_password + "\n",
                        capture_output=True,
                        text=True,
                        timeout=600,
                    )
                    detail = (result.stderr or result.stdout).strip()
                if result.returncode == 0:
                    self._queue.put(("log", "Системная копия инвентаря обновлена."))
                else:
                    detail = detail[:160]
                    if _needs_password(detail) and not sudo_password:
                        detail = (detail + " (задайте «Парк → Пароль sudo…»)").strip()
                    self._queue.put(("log", f"Синк не выполнен: {detail}"))
            except (OSError, subprocess.SubprocessError) as exc:
                self._queue.put(("log", f"Синк не выполнен: {exc}"))

        threading.Thread(target=run, daemon=True).start()

    def edit_subnets(self) -> None:
        if self._settings_running:
            return
        current = ", ".join(self.inventory.scan_subnets)
        value = simpledialog.askstring(
            "Подсети для поиска",
            "Укажите подсети через запятую (например, 192.168.1.0/24):",
            initialvalue=current,
            parent=self.root,
        )
        if value is None:
            return
        subnets = [part.strip() for part in value.split(",") if part.strip()]
        for subnet in subnets:
            try:
                ipaddress.ip_network(subnet, strict=False)
            except ValueError:
                messagebox.showerror("Подсети", f"Некорректная подсеть: {subnet}")
                return
        if not self.ensure_token():
            return
        self._settings_running = True
        self._update_busy()
        self.status_var.set("Сохранение подсетей...")
        threading.Thread(
            target=self._settings_worker,
            args=(subnets,),
            daemon=True,
        ).start()

    def _settings_worker(self, subnets) -> None:
        try:
            ok, message = self.inventory.set_scan_subnets(subnets)
        except Exception as exc:
            ok, message = False, f"ошибка: {exc}"
        self._queue.put(("settings_done", (ok, message)))
        if ok:
            self._push_worker()

    def ensure_token(self) -> bool:
        """Гарантировать токен перед записью в GitHub."""
        if self.inventory.has_token():
            return True
        if self.inventory.vault_available():
            return self.unlock_token()
        messagebox.showinfo(
            "Токен GitHub",
            "Токен не задан.\n\n"
            "Положите token.enc в папку приложения или задайте токен "
            "через «Парк → Токен GitHub (простой)…».",
        )
        return False

    def unlock_token(self) -> bool:
        if not self.inventory.vault_available():
            messagebox.showinfo(
                "Мастер-пароль",
                "Файл token.enc не найден.\n\n"
                "Создайте его командой:\n"
                "python3 apps/balc/token_tool.py apps/balc/token.enc",
            )
            return False
        password = simpledialog.askstring(
            "Мастер-пароль",
            "Введите мастер-пароль для token.enc:",
            show="*",
            parent=self.root,
        )
        if password is None:
            return False
        ok, message = self.inventory.unlock(password)
        if ok:
            self.log_line("Токен GitHub расшифрован.")
            return True
        self.log_line(f"ОШИБКА: {message}")
        messagebox.showerror("Мастер-пароль", message)
        return False

    def forget_token(self) -> None:
        self.inventory.forget_token()
        self.log_line("Токен GitHub забыт до перезапуска.")

    def edit_token(self) -> None:
        try:
            has_token = (
                config.GITHUB_TOKEN_FILE.is_file()
                and config.GITHUB_TOKEN_FILE.stat().st_size > 0
            )
        except OSError:
            has_token = False
        state = "задан" if has_token else "не задан"
        token = simpledialog.askstring(
            "Токен GitHub",
            f"Токен сейчас {state}.\n"
            "Вставьте новый токен (пусто — удалить):",
            show="*",
            parent=self.root,
        )
        if token is None:
            return
        token = token.strip()
        try:
            if token:
                config.GITHUB_TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
                fd = os.open(
                    config.GITHUB_TOKEN_FILE,
                    os.O_WRONLY | os.O_CREAT | os.O_TRUNC,
                    0o600,
                )
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    handle.write(token + "\n")
                os.chmod(config.GITHUB_TOKEN_FILE, 0o600)
                self.log_line("Токен GitHub сохранён локально.")
                messagebox.showinfo(
                    "Токен GitHub",
                    "Токен сохранён в ~/.config/balc/github_token.",
                )
            else:
                config.GITHUB_TOKEN_FILE.unlink(missing_ok=True)
                self.log_line("Токен GitHub удалён.")
                messagebox.showinfo("Токен GitHub", "Токен удалён.")
        except OSError as exc:
            messagebox.showerror(
                "Токен GitHub",
                f"Не удалось сохранить токен: {exc}",
            )

    def set_sudo_password(self) -> bool:
        password = simpledialog.askstring(
            "Пароль sudo",
            "Введите пароль sudo пользователя balc.\n"
            "Пароль хранится только в памяти до закрытия приложения\n"
            "или нажатия «Забыть пароль sudo».",
            show="*",
            parent=self.root,
        )
        if password is None:
            return False
        self._sudo_password = password
        self.log_line("Пароль sudo сохранён в памяти (до закрытия приложения).")
        return True

    def forget_sudo_password(self) -> None:
        self._sudo_password = None
        self.log_line("Пароль sudo забыт.")

    def ensure_sudo_password(self, purpose: str) -> bool:
        if self._sudo_password:
            return True
        messagebox.showinfo(
            "Требуется пароль sudo",
            f"Для действия «{purpose}» нужен пароль sudo.\n\n"
            "Если на ПК ещё не применены правила NOPASSWD, "
            "приложение использует введённый пароль.",
        )
        return self.set_sudo_password()

    def open_ssh(self) -> None:
        mac = self.selected_mac()
        if not mac:
            return
        status = self.fleet.statuses.get(mac)
        ip = status.ip if status and status.ip else self.inventory.ip_for(mac)
        if not ip:
            messagebox.showerror("SSH", "Неизвестен IP-адрес ПК.")
            return
        command = f"ssh -o StrictHostKeyChecking=accept-new {config.SSH_USER}@{ip}"
        if shutil.which("xfce4-terminal"):
            try:
                subprocess.Popen(["xfce4-terminal", "--command", command])
                return
            except OSError:
                pass
        if shutil.which("xterm"):
            try:
                subprocess.Popen(["xterm", "-e", "sh", "-c", command])
                return
            except OSError:
                pass
        messagebox.showinfo("SSH", f"Выполните в терминале:\n\n{command}")

    def copy_ip(self) -> None:
        mac = self.selected_mac()
        if not mac:
            return
        status = self.fleet.statuses.get(mac)
        ip = status.ip if status and status.ip else self.inventory.ip_for(mac)
        if not ip:
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(ip)
        self.log_line(f"IP скопирован: {ip}")

    def log_line(self, message: str) -> None:
        timestamp = datetime.now().strftime("%H:%M:%S")
        self.log.insert("end", f"[{timestamp}] {message}\n")
        self.log.see("end")
        self._log_to_file(f"[{timestamp}] {message}")

    def _log_key_guard(self, event) -> str:
        # Ctrl-сочетания пропускаем (копирование/выделение), остальные клавиши
        # блокируем: журнал нельзя редактировать.
        if event.state & 0x0004:
            return None
        return "break"

    def _log_select_all(self, _event=None) -> str:
        self.log.tag_add("sel", "1.0", "end-1c")
        return "break"

    def _log_copy(self) -> None:
        try:
            selection = self.log.get("sel.first", "sel.last")
        except tk.TclError:
            return
        if selection:
            self.root.clipboard_clear()
            self.root.clipboard_append(selection)

    def _log_copy_all(self) -> None:
        text = self.log.get("1.0", "end-1c")
        self.root.clipboard_clear()
        self.root.clipboard_append(text)

    def _log_context_menu(self, event) -> None:
        self.log_menu.tk_popup(event.x_root, event.y_root)

    def _log_to_file(self, line: str) -> None:
        """Дублировать журнал в файл, чтобы ошибки можно было посмотреть после."""
        try:
            config.LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
            with config.LOG_FILE.open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")
            if config.LOG_FILE.stat().st_size > 1_000_000:
                lines = config.LOG_FILE.read_text(encoding="utf-8").splitlines()
                config.LOG_FILE.write_text(
                    "\n".join(lines[-3000:]) + "\n",
                    encoding="utf-8",
                )
        except OSError:
            pass

    def about(self) -> None:
        messagebox.showinfo(
            "О программе",
            (
                f"balc {config.APP_VERSION}\n"
                "Управление парком NixOS.\n\n"
                "Идентификация ПК — по MAC-адресу.\n"
                "Данные: инвентарь GitHub + живой статус по SSH."
            ),
        )

    def on_close(self) -> None:
        self._closing = True
        self.root.destroy()

    def run(self) -> None:
        self.root.mainloop()
