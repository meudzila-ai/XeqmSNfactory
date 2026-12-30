import tkinter as tk
from tkinter import ttk, filedialog, messagebox, colorchooser
import queue
import threading
import time
import os
import sys
import subprocess
import shutil
from concurrent.futures import ThreadPoolExecutor

from logger import Logger
from controller import Controller
from watchdog import IPWatchdog
from network import Network
from docker_mgr import DockerManager
from exiomnet import ExiomNet
import targets as target_store
from ssh_transport import LocalTransport
from Wallet_modal import wallet_modal

from utils import (
    BG_COLOR, ACCENT_COLOR, TEXT_COLOR, SECONDARY_BG,
    CARD_BG, CARD_EDGE, FIELD_BG, FIELD_EDGE, MUTED, SOFT, OK_GREEN, DANGER,
    FONT_TITLE, FONT_HEAD, FONT_BODY, FONT_SMALL, FONT_MONO, FONT_LOG,
    add_right_click, ToolTip, ScrollableFrameX, ScrollableFrameY, ScrollableFrameXY,
    add_hover_effect, apply_icon,
    tint as wash, card as panel_card, inner as card_inner, field as make_field,
    toggle as make_toggle, spin_field as make_spin,
    button as make_button, pill as make_pill,
)
import colors as color_store


class UnbufferedLogger:
    """Stream redirector (stdout/stderr) ensuring that all print() statements"""
    def __init__(self, text_widget, original_stream, ui_queue=None):
        self.text_widget = text_widget
        self.original_stream = original_stream
        self.ui_queue = ui_queue

    def write(self, message):
        if self.original_stream:
            try:
                self.original_stream.write(message)
                self.original_stream.flush()
            except Exception:
                pass
        
        if message and self.text_widget:
            def append():
                try:
                    if self.text_widget.winfo_exists():
                        self.text_widget.insert(tk.END, message)
                        self.text_widget.see(tk.END)
                except Exception:
                    pass
            
            if threading.current_thread() is threading.main_thread():
                append()
            elif self.ui_queue is not None:
                self.ui_queue.put((append, ()))
            else:
                try:
                    self.text_widget.after(0, append)
                except Exception:
                    pass

    def flush(self):
        if self.original_stream:
            try:
                self.original_stream.flush()
            except Exception:
                pass


_WHEEL_OWNERS = []


def _claim_wheel(area):
    """Says: while this dialog is open, its box takes the wheel."""
    if area not in _WHEEL_OWNERS:
        _WHEEL_OWNERS.append(area)
    return area


def _release_wheel(area):
    """Forgets a closed dialog's box, so the wheel goes back to the page."""
    try:
        _WHEEL_OWNERS.remove(area)
    except ValueError:
        pass


def _wheel_owner_for(widget):
    """The open dialog under the pointer, or None when it is the main window."""
    if widget is None:
        return None
    try:
        hover_top = widget.winfo_toplevel()
    except tk.TclError:
        return None
    for area in list(_WHEEL_OWNERS):
        try:
            if area.winfo_toplevel() is hover_top:
                return area
        except tk.TclError:
            _release_wheel(area)
    return None


def _pick_one(parent, title, prompt, labels):
    """Modal single-choice list."""
    result = {"choice": None}
    win = tk.Toplevel(parent)
    win.title(title)
    win.transient(parent)
    apply_icon(win)
    try:
        win.grab_set()
    except tk.TclError:
        pass
    win.configure(bg=BG_COLOR)
    tk.Label(win, text=prompt, bg=BG_COLOR, fg=SOFT, font=FONT_BODY,
             anchor="w", justify="left", wraplength=360).pack(fill="x",
                                                              padx=14, pady=(14, 6))

    row = tk.Frame(win, bg=BG_COLOR)
    row.pack(side="bottom", fill="x", padx=14, pady=14)

    list_area = ScrollableFrameXY(win, bg_color=BG_COLOR, height=240, min_height=90)
    list_area.pack(fill="both", expand=True, padx=14, pady=(0, 4))
    inner = list_area.scrollable_frame

    var = tk.IntVar(value=-1)
    for i, text in enumerate(labels):
        tk.Radiobutton(inner, text=text, variable=var, value=i, bg=BG_COLOR,
                       fg=TEXT_COLOR, selectcolor=FIELD_BG, activebackground=BG_COLOR,
                       activeforeground=ACCENT_COLOR, font=FONT_BODY, anchor="w",
                       justify="left", wraplength=340).pack(fill="x", padx=6, pady=2)
    list_area.fit()

    win.update_idletasks()
    win.geometry("420x%d" % max(220, min(620, win.winfo_reqheight())))

    _claim_wheel(list_area)

    def confirm():
        if var.get() >= 0:
            result["choice"] = var.get()
        _release_wheel(list_area)
        win.destroy()

    make_button(row, "OPEN", command=confirm, kind="primary",
                padx=16, pady=6).pack(side="right")
    make_button(row, "CANCEL", command=lambda: (_release_wheel(list_area),
                                                win.destroy()),
                kind="ghost", padx=12, pady=6).pack(side="right", padx=6)
    win.wait_window()
    _release_wheel(list_area)
    return result["choice"]


class App:
    def __init__(self, root):
        self.root = root
        self.root.title("XeqM SN Factory - Mainnet")
        self.root.geometry("780x780")
        self.root.minsize(700, 560)

        apply_icon(self.root, default=True)
        self.root.configure(bg=BG_COLOR)

        # --- SCROLLBAR SYSTEM ---
        main_container = tk.Frame(self.root, bg=BG_COLOR)
        main_container.pack(fill="both", expand=True)

        self.main_canvas = tk.Canvas(main_container, bg=BG_COLOR, highlightthickness=0)
        self.main_canvas.pack(side="left", fill="both", expand=True)

        scrollbar = ttk.Scrollbar(main_container, orient="vertical", command=self.main_canvas.yview)
        scrollbar.pack(side="right", fill="y")

        self.main_canvas.configure(yscrollcommand=scrollbar.set)
        
        # Deployment locks
        self.is_deploying = False
        self._deploy_lock = threading.Lock()
        
        # Inner container for all UI content
        self.content_frame = tk.Frame(self.main_canvas, bg=BG_COLOR)
        self.canvas_window = self.main_canvas.create_window((0, 0), window=self.content_frame, anchor="nw")

        def configure_scroll(event):
            self.main_canvas.configure(scrollregion=self.main_canvas.bbox("all"))
        self.content_frame.bind("<Configure>", configure_scroll)

        def configure_width(event):
            self.main_canvas.itemconfig(self.canvas_window, width=event.width)
        self.main_canvas.bind("<Configure>", configure_width)

        def _is_descendant(widget, container):
            while widget is not None:
                if widget == container:
                    return True
                widget = getattr(widget, "master", None)
            return False

        def _on_mousewheel(event):
            if not self.root.winfo_exists():
                return

            num = getattr(event, "num", None)
            if num == 4:
                units = -1
            elif num == 5:
                units = 1
            else:
                delta = getattr(event, "delta", 0)
                if not delta:
                    return
                units = int(-delta / 120)
                if units == 0:
                    units = -1 if delta > 0 else 1

            try:
                widget = self.root.winfo_containing(event.x_root, event.y_root)
            except tk.TclError:
                widget = None

            try:
                owner = _wheel_owner_for(widget)
                if owner is not None:
                    owner.scroll(units)
                    return
                if isinstance(widget, tk.Text) and widget.winfo_exists():
                    widget.yview_scroll(units, "units")
                    return
                box = None
                if widget is not None:
                    for name in self.SCROLL_BOX_NAMES:
                        candidate = getattr(self, name, None)
                        if candidate is not None and candidate.winfo_exists() \
                                and _is_descendant(widget, candidate):
                            box = candidate
                            break
                if box is not None:
                    finished = box.at_bottom() if units > 0 else box.at_top()
                    if not finished:
                        box.scroll(units)
                        return
                if self.main_canvas.winfo_exists():
                    self.main_canvas.yview_scroll(units, "units")
            except tk.TclError:
                pass

        self.root.bind_all("<MouseWheel>", _on_mousewheel)
        self.root.bind_all("<Button-4>", _on_mousewheel)
        self.root.bind_all("<Button-5>", _on_mousewheel)

        # 1. Control variables
        self.folder_path = tk.StringVar()
        self.nodes_count = tk.StringVar(value="0")
        self.block_counts = {}
        self._adopted_counts = set()
        self.wallet_addr = tk.StringVar()
        self.stake_amount = tk.StringVar(value="200000")
        self.current_ip_var = tk.StringVar(value="Detecting IP...")
        self.net_height_var = tk.StringVar(value="Height: ---")
        self.net_status_var = tk.StringVar(value="Status: Offline")
        self.max_out_peers = tk.StringVar(value="16")
        self.max_in_peers = tk.StringVar(value="5")
        self.auto_restart = tk.BooleanVar(value=False)
        self.seed_chain = tk.BooleanVar(value=True)

        self.target_blocks = []
        self.node_vars = []
        self.targets = target_store.load()
        self.target_choices = [entry.name for entry in self.targets]
        self.target_row_notes = {}
        self._node_table = None
        self._node_tables = []
        self._node_table_job = None
        self._node_table_close_job = None
        self.running = True
        self.ui_queue = queue.Queue()
        self.snapshot_event = threading.Event()
        self.ui_snapshot_data = {}
        self.last_status_cache = {}
        self._status_round = 0
        self._last_infos = {}
        self._rpc_backoff = {}
        self._warmed_hosts = set()
        self._pending_revive = None
        self.RPC_BACKOFF_ROUNDS = 2
        self.watchdog_cooldown = 0
        self._nodes_debounce_job = None
        self._tick_refresh_job = None
        self._running_cache = set()
        self._running_by_target = {}
        self._last_deploy = None

        # Progress bar setup
        self.style = ttk.Style(self.root)
        self.style.theme_use("default")
        self.style.configure(
            "Custom.Horizontal.TProgressbar",
            troughcolor=SECONDARY_BG,
            background=ACCENT_COLOR,
            thickness=8,
            borderwidth=0,
            relief="flat"
        )

        # 3. Inside content_frame UI setup
        self.setup_ui()

        sys.stdout = UnbufferedLogger(self.log_widget, sys.stdout, self.ui_queue)
        sys.stderr = UnbufferedLogger(self.log_widget, sys.stderr, self.ui_queue)

        for entry in target_store.servers(self.targets):
            key_ok, key_message = entry.key_ok()
            if not key_ok:
                print("⚠️ " + entry.name + ": " + key_message
                      + " — pick the key again in ADD SERVER, or remove the entry.")

        # 5. Initialize Logger and Controller 
        self.logger = Logger(self.log_widget, self.root, self.ui_queue)
        self.ctrl = Controller(self, self.logger)

        # Start the main-thread UI queue drainer
        self.root.after(0, self._drain_ui_queue)

        self.update_ip_display()

        self.ip_watchdog = IPWatchdog(self)
        self.ip_watchdog.start()

        threading.Thread(target=self.status_updater, daemon=True).start()

    def setup_ui(self):
        self.content_frame.grid_columnconfigure(0, weight=1, minsize=430)
        self.content_frame.grid_columnconfigure(1, weight=0, minsize=190)
        self._wide_layout = None
        self._wide_job = None
        self.root.bind("<Configure>", self._watch_width, add="+")

        header = tk.Frame(self.content_frame, bg=BG_COLOR)
        header.grid(row=0, column=0, columnspan=2, sticky="ew", padx=15, pady=(12, 0))

        mark = tk.Label(header, bg=BG_COLOR)
        portrait = getattr(self.root, "_xeqm_icon_image", None)
        if portrait is not None:
            try:
                mark.small = portrait.subsample(12, 12)     # kept, or it vanishes
                mark.configure(image=mark.small)
            except tk.TclError:
                pass
        mark.pack(side="left", padx=(0, 9))
        tk.Label(header, text="XeqM SN Factory", bg=BG_COLOR, fg=TEXT_COLOR,
                 font=("Segoe UI", 14, "bold")).pack(side="left")
        self.net_pill = make_pill(header, "●  Mainnet  ·  waiting", fg=MUTED, bg=BG_COLOR)
        self.net_pill.pack(side="right")
        ToolTip(self.net_pill, "Whether this window can reach a service node. It turns green as soon as one of your nodes answers.")

        config_base_frame = tk.Frame(self.content_frame, bg=BG_COLOR)
        config_base_frame.grid(row=1, column=0, sticky="nsew", padx=(15, 7), pady=12)

        folder_frame = panel_card(config_base_frame, " 📂  Deployment Directory")
        folder_frame.pack(fill="x", pady=(0, 10))

        folder_inner = card_inner(folder_frame)

        path_row = tk.Frame(folder_inner, bg=CARD_BG)
        path_row.pack(fill="x")

        self.folder_entry = make_field(path_row, textvariable=self.folder_path,
                                       selectbackground=ACCENT_COLOR,
                                       selectforeground=BG_COLOR)
        self.folder_entry.pack(side="left", fill="x", expand=True, padx=(0, 8), ipady=5)
        self.folder_entry.bind("<Return>", self.commit_folder)
        self.folder_entry.bind("<FocusOut>", self.commit_folder)

        self.browse_btn = make_button(path_row, "Browse", command=self.browse_folder,
                                      padx=14)
        self.browse_btn.pack(side="right")

        self.folder_hint = tk.Label(folder_inner, text="", bg=CARD_BG, fg=MUTED,
                                    font=FONT_SMALL, anchor="w", justify="left")
        self.folder_hint.pack(fill="x", pady=(6, 0))
        ToolTip(self.folder_entry, "Where nodes on THIS PC keep their chain data. Type it, paste it, or press Browse - ~ at the start means your home folder. Press Enter and a folder that is not there yet is created. Nodes on a server keep their data on that server, so this box plays no part for them.")
        ToolTip(self.browse_btn, "Pick the folder instead of typing it.")
        ToolTip(self.folder_hint, "Only nodes that run on this PC need that folder. While every node lives on a server, nothing is written here.")

        settings_frame = panel_card(config_base_frame, " ⚙️  Factory Settings")
        settings_frame.pack(fill="x", pady=(0, 10))

        settings_inner = card_inner(settings_frame)
        settings_inner.grid_columnconfigure(0, weight=0)
        settings_inner.grid_columnconfigure(1, weight=0)

        tk.Label(settings_inner, text="Max Out Peers", fg=MUTED, bg=CARD_BG,
                 font=FONT_SMALL, anchor="w").grid(row=0, column=0, sticky="w")
        tk.Label(settings_inner, text="Max In Peers", fg=MUTED, bg=CARD_BG,
                 font=FONT_SMALL, anchor="w").grid(row=0, column=1, sticky="w", padx=(10, 0))

        peers_container = tk.Frame(settings_inner, bg=CARD_BG)
        peers_container.grid(row=1, column=0, sticky="w", pady=(3, 6))

        self.peers_entry = make_spin(peers_container, textvariable=self.max_out_peers,
                                     font=FONT_HEAD, width=5, from_=0, to=512,
                                     fg=ACCENT_COLOR)
        self.peers_entry.pack(side="left")

        self.peers_warn_lbl = tk.Label(peers_container, text="", bg=CARD_BG,
                                       font=FONT_SMALL)
        self.peers_warn_lbl.pack(side="left", padx=7)

        def on_peers_change(*args):
            val_str = self.max_out_peers.get().strip()
            if not val_str or val_str == "0":
                self.peers_entry.config(fg=ACCENT_COLOR)
                self.peers_warn_lbl.config(text="0 = use 16", fg=MUTED)
                return
            try:
                val = int(val_str)
                if val <= 8:
                    self.peers_entry.config(fg="#ff6b66")
                    self.peers_warn_lbl.config(text="⚠ low", fg="#ff6b66")
                else:
                    self.peers_entry.config(fg=OK_GREEN)
                    self.peers_warn_lbl.config(text="✓ good", fg=OK_GREEN)
            except ValueError:
                self.peers_entry.config(fg="#ff6b66")
                self.peers_warn_lbl.config(text="✗ not a number", fg="#ff6b66")

        self.max_out_peers.trace_add("write", on_peers_change)
        on_peers_change()
        ToolTip(self.peers_entry, "Controls the maximum number of outgoing connections.")

        in_peers_container = tk.Frame(settings_inner, bg=CARD_BG)
        in_peers_container.grid(row=1, column=1, sticky="w", pady=(3, 6), padx=(10, 0))

        self.in_peers_entry = make_spin(in_peers_container,
                                        textvariable=self.max_in_peers,
                                        font=FONT_HEAD, width=5, from_=0, to=512,
                                        fg=ACCENT_COLOR)
        self.in_peers_entry.pack(side="left")
        ToolTip(self.in_peers_entry, "Controls incoming connections (Set 0 to prevent port overload).")

        def schedule_node_checkboxes():
            if self._nodes_debounce_job is not None:
                try:
                    self.root.after_cancel(self._nodes_debounce_job)
                except Exception:
                    pass
            self._nodes_debounce_job = self.root.after(300, self.update_node_checkboxes)

        self.schedule_node_checkboxes = schedule_node_checkboxes
        self.root.after(0, self.update_node_checkboxes)

        self.auto_restart.trace_add("write", lambda *a: self._show_watchdog_state())
        watchdog_row = tk.Frame(settings_inner, bg=CARD_BG)
        watchdog_row.grid(row=2, column=0, columnspan=2, sticky="w", pady=(6, 0))
        self.chk_watchdog = make_toggle(watchdog_row, variable=self.auto_restart,
                                        command=self._on_watchdog_toggle)
        self.chk_watchdog.pack(side="left")
        tk.Label(watchdog_row, text="Auto-Watchdog", bg=CARD_BG, fg=SOFT,
                 font=FONT_BODY).pack(side="left", padx=(8, 0))
        self.watchdog_word = tk.Label(watchdog_row, text="", bg=CARD_BG,
                                      fg=MUTED, font=FONT_SMALL)
        self.watchdog_word.pack(side="left", padx=(7, 0))
        for spot in (self.chk_watchdog, watchdog_row):
            ToolTip(spot, "Every few seconds the factory looks for a node that "
                          "stopped and starts it again - on this PC and on every "
                          "server. Switch it off to keep stopped nodes stopped.")
        self._show_watchdog_state()

        self.seed_chain.trace_add("write", lambda *a: self._show_seed_state())
        seed_row = tk.Frame(settings_inner, bg=CARD_BG)
        seed_row.grid(row=3, column=0, columnspan=2, sticky="w", pady=(4, 0))
        self.chk_seed = make_toggle(seed_row, variable=self.seed_chain,
                                    command=self._on_seed_toggle)
        self.chk_seed.pack(side="left")
        tk.Label(seed_row, text="Start new nodes from a synced node", bg=CARD_BG,
                 fg=SOFT, font=FONT_BODY).pack(side="left", padx=(8, 0))
        self.seed_word = tk.Label(seed_row, text="", bg=CARD_BG, fg=MUTED,
                                  font=FONT_SMALL)
        self.seed_word.pack(side="left", padx=(7, 0))
        for spot in (self.chk_seed, seed_row):
            ToolTip(spot, "A new node copies the blockchain from a node on that "
                          "computer that already has it, instead of downloading it "
                          "for hours. The node that lends its copy is paused for the "
                          "length of the copy and started again right after. Nothing "
                          "is ever copied into a node that already has a chain, and "
                          "only the chain moves - never a key, wallet or peer list.")
        self._show_seed_state()

        grid_frame = panel_card(config_base_frame, " 🖥️  Node Manager Selection")
        grid_frame.pack(fill="both", expand=True, pady=(5, 0))

        sel_buttons_frame = tk.Frame(grid_frame, bg=CARD_BG)
        sel_buttons_frame.pack(fill="x", padx=12, pady=(6, 0))

        self.btn_toggle_select = make_button(
            sel_buttons_frame, "SELECT ALL", command=self.toggle_all_checkboxes,
            font=FONT_SMALL, padx=9, pady=2)
        self.btn_toggle_select.pack(side="left")

        self.scroll_container = ScrollableFrameXY(grid_frame, bg_color=CARD_BG,
                                                   height=210, min_height=70)
        self.scroll_container.pack(fill="x", padx=12, pady=8)
        self.check_frame = self.scroll_container.scrollable_frame

        targets_frame = panel_card(config_base_frame, " 🌐  Where Nodes Run")
        targets_frame.pack(fill="x", pady=(5, 0))

        self.targets_area = ScrollableFrameXY(targets_frame, bg_color=CARD_BG,
                                              height=120, min_height=44)
        self.targets_area.pack(fill="x", padx=12, pady=(8, 2))
        self.targets_inner = self.targets_area.scrollable_frame

        bottom_row = tk.Frame(targets_frame, bg=CARD_BG)
        bottom_row.pack(fill="x", padx=12, pady=(0, 10))

        self.btn_add_target = make_button(
            bottom_row, "+  Add SSH server", command=self.add_server_dialog,
            font=FONT_SMALL, padx=9, pady=3)
        self.btn_add_target.pack(side="left")

        ToolTip(self.btn_add_target,
                "Add a computer you own and can reach over ssh with a key. Nodes made "
                "there are started, stopped and watched from this window as well.")

        self.targets_note = tk.Label(
            bottom_row, text="", bg=CARD_BG, fg=MUTED, font=FONT_SMALL,
            justify="left", anchor="w", wraplength=250)
        self.targets_note.pack(side="left", padx=10)

        self.refresh_target_rows()

        stats_base_frame = tk.Frame(self.content_frame, bg=BG_COLOR)
        self.stats_base_frame = stats_base_frame
        stats_base_frame.grid(row=1, column=1, sticky="nsew", padx=(7, 15), pady=12)

        net_box = panel_card(stats_base_frame, " 🌐  Network Pulse")
        net_box.pack(fill="x", pady=(0, 10))

        net_inner = card_inner(net_box)

        self.lbl_ip = tk.Label(net_inner, textvariable=self.current_ip_var,
                               fg=TEXT_COLOR, bg=CARD_BG, font=FONT_MONO, anchor="w")
        self.lbl_ip.pack(fill="x", pady=1)

        self.lbl_status = tk.Label(net_inner, textvariable=self.net_status_var,
                                   fg=SOFT, bg=CARD_BG, font=FONT_MONO, anchor="w")
        self.lbl_status.pack(fill="x", pady=1)

        self.lbl_height = tk.Label(net_inner, textvariable=self.net_height_var,
                                   fg=MUTED, bg=CARD_BG, font=FONT_SMALL, anchor="w")
        self.lbl_height.pack(fill="x", pady=1)

        progress_frame = tk.Frame(net_inner, bg=CARD_BG)
        progress_frame.pack(fill="x", pady=(6, 2))

        self.bar = ttk.Progressbar(progress_frame, style="Custom.Horizontal.TProgressbar", orient="horizontal", mode="determinate")
        self.bar.pack(fill="x")

        ops_box = panel_card(stats_base_frame, " 🚀  Factory Actions")
        self.ops_box = ops_box
        ops_box.pack(fill="x")

        ops_inner = tk.Frame(ops_box, bg=CARD_BG)
        ops_inner.pack(fill="both", expand=True, padx=12, pady=10)

        self.btn_deploy = make_button(ops_inner, "DEPLOY NODES", command=self.deploy,
                                      font=("Segoe UI", 10, "bold"), pady=8,
                                      kind="primary")
        self.btn_deploy.pack(fill="x", pady=(0, 7))

        self.btn_wallet_cli = make_button(ops_inner, "OPEN WALLET CLI",
                                          command=self.open_wallet)
        self.btn_wallet_cli.pack(fill="x", pady=(0, 7))

        self.btn_check_updates = make_button(ops_inner, "CHECK IMAGE UPDATES",
                                             command=self.check_image_updates)
        self.btn_check_updates.pack(fill="x", pady=(0, 7))
        ToolTip(self.btn_check_updates, "Check for any updates regarding Docker Node Images.")

        # --- EXIOMnet relay: opt-in, never touched unless you click it ----
        self.exiomnet_auto = tk.BooleanVar(value=False)
        self.chk_exiomnet = tk.Checkbutton(
            ops_inner, text="Join EXIOMnet after deploy", variable=self.exiomnet_auto,
            bg=CARD_BG, fg=MUTED, selectcolor=FIELD_BG, activebackground=CARD_BG,
            activeforeground=ACCENT_COLOR, font=FONT_SMALL, anchor="w", cursor="hand2",
            highlightthickness=0
        )
        self.chk_exiomnet.pack(fill="x", pady=(2, 5))
        ToolTip(self.chk_exiomnet, "Sets up the EXIOMnet relay (session-router) for the selected nodes on the machine this app runs on: Ubuntu 22.04+/Debian 12+. Your stake, rewards and uptime checks do not change.")

        self.btn_exiomnet = make_button(ops_inner, "JOIN EXIOMNET",
                                        command=self.join_exiomnet)
        self.btn_exiomnet.pack(fill="x", pady=(0, 7))
        ToolTip(self.btn_exiomnet, "Downloads the pinned session-router release, checks its SHA-256, writes one settings file per node (udp 1190, 1191, ...) and enables the systemd units. Needs root on the server. Off this machine it writes a ready-made script instead.")

        exiomnet_row = tk.Frame(ops_inner, bg=CARD_BG)
        exiomnet_row.pack(fill="x", pady=(0, 7))
        self.btn_exiomnet_status = make_button(exiomnet_row, "Status",
                                               command=self.show_exiomnet_status)
        self.btn_exiomnet_status.pack(side="left", fill="x", expand=True,
                                      padx=(0, 4))
        ToolTip(self.btn_exiomnet_status, "Shows whether each relay unit is running and whether the node replies to it.")
        self.btn_exiomnet_off = make_button(exiomnet_row, "Turn Off",
                                            command=self.leave_exiomnet,
                                            kind="danger")
        self.btn_exiomnet_off.pack(side="left", fill="x", expand=True, padx=(4, 0))
        ToolTip(self.btn_exiomnet_off, "Disables and stops the relay units only. The service nodes keep running and keep earning.")

        # --- EXIOM Oracle sidecar: explicit, one-node lifecycle ---
        tk.Label(ops_inner, text="EXIOM Oracle sidecar (choose one node):",
                 bg=CARD_BG, fg=MUTED, font=FONT_SMALL, anchor="w").pack(
            fill="x", pady=(3, 2))
        oracle_key_row = tk.Frame(ops_inner, bg=CARD_BG)
        oracle_key_row.pack(fill="x", pady=(0, 5))
        self.btn_oracle_init = make_button(
            oracle_key_row, "ORACLE INIT", command=self.oracle_init, font=FONT_SMALL)
        self.btn_oracle_init.pack(side="left", fill="x", expand=True, padx=(0, 4))
        ToolTip(self.btn_oracle_init,
                "Creates the config, passphrase and committee key once. Windows uses Docker Desktop Linux containers; Linux uses local Docker or SSH.")
        self.btn_oracle_enroll = make_button(
            oracle_key_row, "ORACLE ENROLL", command=self.oracle_enroll, font=FONT_SMALL)
        self.btn_oracle_enroll.pack(side="left", fill="x", expand=True, padx=(4, 0))
        ToolTip(self.btn_oracle_enroll,
                "Run once against a registered, staked, active and synced node. Committee admission is separate on-chain.")

        oracle_run_row = tk.Frame(ops_inner, bg=CARD_BG)
        oracle_run_row.pack(fill="x", pady=(0, 7))
        self.btn_oracle_start = make_button(
            oracle_run_row, "START", command=self.oracle_start, font=FONT_SMALL)
        self.btn_oracle_start.pack(side="left", fill="x", expand=True, padx=(0, 3))
        self.btn_oracle_status = make_button(
            oracle_run_row, "STATUS", command=self.oracle_status, font=FONT_SMALL)
        self.btn_oracle_status.pack(side="left", fill="x", expand=True, padx=(3, 0))
        self.btn_oracle_stop = make_button(
            oracle_run_row, "STOP", command=self.oracle_stop, font=FONT_SMALL, kind="danger")
        self.btn_oracle_stop.pack(side="left", fill="x", expand=True, padx=(3, 0))
        ToolTip(self.btn_oracle_stop, "Stops only the oracle sidecar; the service node keeps running.")
        self.btn_oracle_remove = make_button(
            oracle_run_row, "REMOVE", command=self.oracle_remove, font=FONT_SMALL, kind="danger")
        self.btn_oracle_remove.pack(side="left", fill="x", expand=True, padx=(3, 0))
        ToolTip(self.btn_oracle_remove,
                "Stops and detaches the sidecar from compose. Key and passphrase files stay on disk.")

        self.btn_clear_logs = make_button(ops_inner, "CLEAR CONSOLE LOGS",
                                          command=self.clear_console_logs)
        self.btn_clear_logs.pack(fill="x", pady=(0, 7))
        ToolTip(self.btn_clear_logs, "Flush and clean the console log box under these buttons.")

        self.btn_restart = make_button(ops_inner, "RESTART DOCKER",
                                       command=self.hard_restart_docker,
                                       kind="danger")
        self.btn_restart.pack(fill="x", pady=(0, 2))
        ToolTip(self.btn_restart, "Use only in emergency situations: restarts Docker Desktop or the\n"
                                  "Docker daemon on THIS computer. Nodes running on your servers are not touched.")

        log_frame = panel_card(stats_base_frame, " 📝  Console Logs")
        log_frame.pack(fill="both", expand=True, pady=(10, 0))

        log_inner = tk.Frame(log_frame, bg=CARD_BG)
        log_inner.pack(fill="both", expand=True, padx=10, pady=(6, 10))

        self.log_widget = tk.Text(log_inner, width=24, height=10, bg=FIELD_BG,
                                  fg="#a8bcc2", font=FONT_LOG, bd=0, wrap="word",
                                  relief="flat", highlightthickness=1,
                                  highlightbackground=CARD_EDGE, padx=8, pady=6)
        log_scroll = ttk.Scrollbar(log_inner, orient="vertical",
                                   command=self.log_widget.yview)
        self.log_widget.configure(yscrollcommand=log_scroll.set)
        log_scroll.pack(side="right", fill="y")
        self.log_widget.pack(side="left", fill="both", expand=True)

        reg = panel_card(self.content_frame, " REGISTRATION")
        reg.grid(row=2, column=0, columnspan=2, sticky="ew", padx=15, pady=(0, 12))

        reg_grid = tk.Frame(reg, bg=CARD_BG)
        reg_grid.pack(fill="x", padx=12, pady=(8, 4))
        reg_grid.grid_columnconfigure(0, weight=1)
        reg_grid.grid_columnconfigure(1, weight=1)

        f_w = tk.Frame(reg_grid, bg=CARD_BG)
        f_w.grid(row=0, column=0, sticky="ew", padx=(0, 10))
        tk.Label(f_w, text="Reward Wallet Address", bg=CARD_BG, fg=MUTED,
                 font=FONT_SMALL).pack(anchor="w")
        self.entry_wallet = make_field(f_w, textvariable=self.wallet_addr,
                                       insertbackground=ACCENT_COLOR)
        self.entry_wallet.pack(fill="x", ipady=4, pady=3)

        f_s = tk.Frame(reg_grid, bg=CARD_BG)
        f_s.grid(row=0, column=1, sticky="ew")
        tk.Label(f_s, text="Staking Amount (XEQM)", bg=CARD_BG, fg=MUTED,
                 font=FONT_SMALL).pack(anchor="w")
        self.entry_stake = make_field(f_s, textvariable=self.stake_amount,
                                      insertbackground=ACCENT_COLOR,
                                      font=FONT_HEAD, justify="center")
        self.entry_stake.pack(fill="x", ipady=4, pady=3)

        self.reg_btn = make_button(reg, "GENERATE REGISTRATION COMMANDS",
                                   command=self.generate_reg, state="disabled",
                                   bg="#22303a", fg=MUTED, pady=8)
        self.reg_btn.pack(fill="x", padx=12, pady=(4, 6))
        self.reg_tooltip = ToolTip(self.reg_btn, "Please wait until blockchain synchronization is 100% finished.")

        cmd_frame = tk.Frame(reg, bg=CARD_BG)
        cmd_frame.pack(fill="x", padx=12, pady=(0, 12))

        self.out_text = tk.Text(
            cmd_frame,
            height=6,
            bg=FIELD_BG,
            fg=ACCENT_COLOR,
            font=FONT_MONO,
            bd=0,
            relief="flat",
            highlightthickness=1,
            highlightbackground=CARD_EDGE,
            padx=10,
            pady=10,
            insertbackground=ACCENT_COLOR,
            wrap="word"
        )
        
        cmd_scrollbar = ttk.Scrollbar(cmd_frame, orient="vertical", command=self.out_text.yview)
        self.out_text.configure(yscrollcommand=cmd_scrollbar.set)

        cmd_scrollbar.pack(side="right", fill="y")
        self.out_text.pack(side="left", fill="both", expand=True)
        self.out_text.bind("<Button-1>", self.copy_on_click)


        # Bind right-click menu to all input widgets
        for widget in [
            self.folder_entry,
            self.peers_entry,
            self.in_peers_entry,  # Max In Peers entry added to context menu
            self.entry_wallet,
            self.entry_stake,
            self.out_text,
            self.log_widget
        ]:
            add_right_click(widget)
            
    WIDE_FROM = 1000

    def _watch_width(self, event=None):
        """Note the window's width; the actual re-layout happens once, shortly"""
        if self._wide_job is not None:
            try:
                self.root.after_cancel(self._wide_job)
            except Exception:
                pass
        try:
            self._wide_job = self.root.after(80, self._balance_columns)
        except tk.TclError:
            self._wide_job = None

    def _balance_columns(self):
        """Give the right column - the actions and the console - some of the"""
        self._wide_job = None
        try:
            wide = self.root.winfo_width() >= self.WIDE_FROM
        except tk.TclError:
            return
        if wide == self._wide_layout:
            return
        self._wide_layout = wide
        self.content_frame.grid_columnconfigure(0, weight=3 if wide else 1,
                                                minsize=430)
        self.content_frame.grid_columnconfigure(1, weight=1 if wide else 0,
                                                minsize=190)
        for name in ("scroll_container", "targets_area"):
            box = getattr(self, name, None)
            if box is not None:
                try:
                    box.fit()
                except tk.TclError:
                    pass

    def clear_console_logs(self):
        self.log_widget.delete("1.0", tk.END)
        self.logger.log("🧹 Console logs cleared successfully.")

    def update_folder(self):
        """Folder for the update check, or None when it must not run."""
        path = self.folder_path.get().strip()
        if path:
            return path
        if self.needs_local_folder():
            messagebox.showwarning(
                "Folder needed",
                "Nodes ticked on this PC keep their chain data in that folder, so "
                "pick one before updating them.")
            self.logger.log("⚠️ Update check skipped: no folder chosen and nodes on "
                            "this PC are ticked.")
            return None
        path = self.working_folder()
        self.logger.log("✅ No folder needed: no node runs on this PC, so the image "
                        "baseline is kept in " + path + ".")
        return path

    def check_image_updates(self):
        path = self.update_folder()
        if path is None:
            messagebox.showwarning(
                "Folder Required", 
                "Please select your XeqM installation folder before checking for updates."
            )
            self.logger.log("⚠️ Update check skipped: Installation folder not selected.")
            return

        def _thread_task():
            try:
                status = self.ctrl.check_for_updates(path)
                if status == "update":
                    self.logger.log("💡 A newer image version is available on the registry!")
                    self.ui_queue.put((self.prompt_for_update, ()))
                elif status == "no_update":
                    self.logger.log("✅ Docker images are already up to date.")
                    self.ui_queue.put((lambda: messagebox.showinfo(
                        "Up to Date", "Your Docker images are already up to date."
                    ), ()))
                elif status == "baseline":
                    self.logger.log("ℹ️ Baseline image digest saved. Future checks will compare against it.")
                    self.ui_queue.put((lambda: messagebox.showinfo(
                        "Baseline Saved", "The current image digest was saved as a baseline."
                    ), ()))
                else:
                    self.logger.log("❌ Update check failed: registry or Docker error.")
                    self.ui_queue.put((lambda: messagebox.showerror(
                        "Update Check Failed",
                        "Could not check the remote image registry. Please verify Docker and your connection."
                    ), ()))
            except Exception as e:
                self.logger.log(f"❌ Error during image update check: {e}")

        threading.Thread(target=_thread_task, daemon=True).start()

    def prompt_for_update(self):
        if messagebox.askyesno("Update Available", "A new Docker image version was found on GHCR Registry.\n\nDo you want to download it and update your nodes now?"):
            self.logger.log("🚀 User confirmed update. Downloading new image and restarting containers...")
            
            def _apply_task():
                path = self.folder_path.get().strip()
                if not path:
                    self.logger.log("ℹ️ Nothing to update on this PC: no data folder "
                                    "and no nodes here. Each server gets the new "
                                    "image when you DEPLOY there.")
                    return
                success = self.ctrl.apply_update(path)
                if success:
                    self.ui_queue.put((self.update_node_checkboxes, ()))
                else:
                    self.logger.log("❌ Update failed. Keeping the current image.")
            
            threading.Thread(target=_apply_task, daemon=True).start()
        else:
            self.logger.log("⏸️ Update deferred. Remaining on the current version.")

    def block_for(self, identity):
        """The node block of one computer, or None."""
        for block in self.target_blocks:
            if block["identity"] == identity:
                return block
        return None

    def assignments(self):
        """Every ticked (computer, node) pair, this computer first."""
        out = []
        for block in self.target_blocks:
            for index, var in enumerate(block["vars"]):
                if var.get():
                    out.append((block["entry"], index, block["names"][index]))
        return out

    LOCAL_TINT = color_store.LOCAL_COLOR
    SERVER_TINT = color_store.SERVER_PALETTE[0]
    RUN_GREEN = "#2ecc71"
    DOWN_RED = "#d64541"
    OFF_GRAY = "#313b40"
    BLOCK_BG = "#10181d"
    MAX_NODES_PER_COMPUTER = 32
    SCROLL_BOX_NAMES = ("scroll_container", "targets_area")

    def _cell_color(self, block, index):
        """Background for one node cell: running, sitting idle, or not deployed."""
        if not block["vars"][index].get():
            # Not asked to run on this computer at all.
            return self.OFF_GRAY
        running = self._running_by_target.get(block["identity"])
        if running is not None and block["names"][index] in running:
            return self.RUN_GREEN
        return self.DOWN_RED

    def _repaint_cells(self):
        """Recolor every node cell from the running cache (main thread only)."""
        for block in self.target_blocks:
            for index, cell in enumerate(block["cells"]):
                try:
                    if not cell.winfo_exists():
                        continue
                    color = self._cell_color(block, index)
                    text = color_store.text_color_on(color)
                    for child in cell.winfo_children():
                        try:
                            child.config(bg=color)
                            child.config(activebackground=color)
                            child.config(fg=text)
                        except tk.TclError:
                            pass
                except tk.TclError:
                    continue

    def _set_block_ticks(self, block, value):
        """ALL / NONE in a block header: assign that whole computer in one click."""
        for var in block["vars"]:
            var.set(value)
        self._on_node_tick()

    def _grow_counts_to_running(self):
        """Makes a block big enough to show the nodes already running there."""
        grew = False
        for identity, names in list((self._running_by_target or {}).items()):
            key = str(identity)
            if key in self._adopted_counts:
                continue
            highest = 0
            for name in (names or ()):
                text = str(name).strip()
                if text.startswith("sn") and text[2:].isdigit():
                    highest = max(highest, int(text[2:]))
            self._adopted_counts.add(key)
            if highest <= 0:
                continue
            current = self.block_counts.get(key)
            if current is None:
                current = 0
            if highest > current:
                self.block_counts[key] = min(highest, self.MAX_NODES_PER_COMPUTER)
                grew = True
        return grew

    def _set_block_count(self, block, raw):
        """The SN box of one block: how many nodes THAT computer runs."""
        try:
            count = int(str(raw).strip())
        except (TypeError, ValueError):
            return
        count = max(0, min(self.MAX_NODES_PER_COMPUTER, count))
        identity = block["identity"]
        var = block.get("count_var")
        if self.block_counts.get(identity) == count:
            if var is not None and var.get() != str(count):
                var.set(str(count))
            return
        self.block_counts[identity] = count
        self._adopted_counts.add(str(identity))
        if var is not None:
            var.set(str(count))
        self.update_node_checkboxes()
        self._on_node_tick()

    def _update_assigned_labels(self):
        """Says in every header and in every server row what is assigned there."""
        if getattr(self, "_node_table", None) is not None:
            self._close_node_table()
        for block in self.target_blocks:
            names = [block["names"][i] for i, var in enumerate(block["vars"]) if var.get()]
            summary = ", ".join(names) if names else "nothing yet"
            label = block.get("assigned_lbl")
            if label is not None:
                if names:
                    text = "✔ run on " + block["name"] + ": " + summary
                    color = color_store.shade(block.get("color") or self.SERVER_TINT, 1.7)
                else:
                    text = "› nothing runs here: set a number in the SN box above"
                    color = "#8fa3ad"
                try:
                    label.config(text=text, fg=color)
                except tk.TclError:
                    pass
            note = getattr(self, "target_row_notes", {}).get(block["identity"])
            if note is not None:
                running = self._running_by_target.get(block["identity"])
                live = len([n for n in names
                            if running is not None and n in running])
                if not names:
                    text = "› 0 SN here"
                    color = "#8fa3ad"
                elif running is None:
                    text = "? 0/%d · no answer" % len(names)
                    color = "#f0ad4e"
                elif live == len(names):
                    text = "● %d/%d running" % (live, len(names))
                    color = "#2ecc71"
                elif live:
                    text = "◐ %d/%d running" % (live, len(names))
                    color = "#f0ad4e"
                else:
                    text = "○ 0/%d running" % len(names)
                    color = "#e05a56"
                try:
                    note.config(text=text + " · hover", fg=color)
                except tk.TclError:
                    pass
        self._refresh_folder_hint()

    def _node_table_rows(self, identity):
        """Every node that computer has, with what each one is doing."""
        block = self.block_for(identity)
        if block is None:
            return []
        running = self._running_by_target.get(identity)
        rows = []
        for index, name in enumerate(block["names"]):
            if not block["vars"][index].get():
                rows.append((name, "not deployed", "#8fa3ad"))
            elif running is None:
                rows.append((name, "no answer yet", "#f0ad4e"))
            elif name in running:
                rows.append((name, "running", self.RUN_GREEN))
            else:
                rows.append((name, "down", self.DOWN_RED))
        return rows

    def _node_table_windows(self):
        """Every hover table on screen."""
        live = []
        try:
            children = self.root.winfo_children()
        except tk.TclError:
            self._node_table = None
            return live
        for widget in children:
            if not getattr(widget, "_xeqm_node_table", False):
                continue
            try:
                if widget.winfo_exists():
                    live.append(widget)
            except tk.TclError:
                pass
        self._node_tables = live
        self._node_table = live[-1] if live else None
        return live

    def _pointer_over(self, widget):
        """Is the mouse sitting inside that widget right now?"""
        try:
            if not widget.winfo_exists():
                return False
            x = widget.winfo_pointerx()
            y = widget.winfo_pointery()
            return (widget.winfo_rootx() <= x
                    < widget.winfo_rootx() + widget.winfo_width()
                    and widget.winfo_rooty() <= y
                    < widget.winfo_rooty() + widget.winfo_height())
        except tk.TclError:
            return False

    def _cancel_node_table_close(self):
        job = getattr(self, "_node_table_close_job", None)
        self._node_table_close_job = None
        if job is not None:
            try:
                self.root.after_cancel(job)
            except Exception:
                pass

    def _schedule_node_table_close(self, delay=240):
        """Schedules the look-around that decides whether a table may go away."""
        self._cancel_node_table_close()
        self._node_table_close_job = self.root.after(delay, self._close_if_pointer_left)

    def _close_if_pointer_left(self):
        """Closes the tables only when the mouse is on none of them."""
        self._node_table_close_job = None
        tables = self._node_table_windows()
        if not tables:
            return
        for widget in tables + [note for note in
                                getattr(self, "target_row_notes", {}).values()]:
            if self._pointer_over(widget):
                return
        self._close_node_table()

    def _close_node_table(self, *_event):
        """Destroys every hover table."""
        job = getattr(self, "_node_table_job", None)
        self._node_table_job = None
        if job is not None:
            try:
                self.root.after_cancel(job)
            except Exception:
                pass
        self._cancel_node_table_close()
        for popup in self._node_table_windows():
            try:
                popup.destroy()
            except tk.TclError:
                pass
        self._node_tables = []
        self._node_table = None

    def _open_node_table(self, anchor, identity, delay=180):
        """The small table of one computer's nodes, while you hover its number."""
        self._cancel_node_table_close()
        replacing = bool(self._node_table_windows())
        self._close_node_table()

        def show():
            self._node_table_job = None
            if not (self.root.winfo_exists() and anchor.winfo_exists()):
                return
            if anchor.winfo_ismapped() and not self._pointer_over(anchor):
                return
            self._close_node_table()        # nothing may be open but this one

            rows = self._node_table_rows(identity)
            block = self.block_for(identity)
            top = tk.Toplevel(self.root)
            top.withdraw()
            top.overrideredirect(True)
            try:
                top.transient(self.root)
            except tk.TclError:
                pass
            top._xeqm_node_table = True
            body = tk.Frame(top, bg="#0b1216", highlightbackground="#2c3d47",
                            highlightthickness=1)
            body.pack(fill="both", expand=True)
            tint = color_store.shade((block or {}).get("color") or self.SERVER_TINT, 1.5)
            tk.Label(body,
                     text=(block["name"] if block else "nodes") + " · "
                          + "%d node%s" % (len(rows), "" if len(rows) == 1 else "s"),
                     bg="#16222a", fg=tint, font=("Segoe UI", 8, "bold"),
                     anchor="w", padx=8, pady=3).grid(row=0, column=0,
                                                      columnspan=3, sticky="ew")
            if not rows:
                tk.Label(body, text="no nodes yet: set a number in its SN box",
                         bg="#0b1216", fg="#8fa3ad", font=("Consolas", 8),
                         anchor="w", padx=8, pady=4).grid(row=1, column=0,
                                                          columnspan=3, sticky="ew")
            for index, (name, state, color) in enumerate(rows):
                row_bg = "#0b1216" if index % 2 == 0 else "#0e1720"
                tk.Label(body, text=name, bg=row_bg, fg=TEXT_COLOR,
                         font=("Consolas", 8), anchor="w",
                         padx=8, pady=1).grid(row=index + 1, column=0, sticky="ew")
                tk.Label(body, text=state, bg=row_bg, fg=color,
                         font=("Consolas", 8, "bold"), anchor="e",
                         padx=8, pady=1).grid(row=index + 1, column=1, sticky="ew")
                info = tk.Button(body, text="ℹ",
                                 command=lambda n=name, i=identity:
                                 self.node_status_action(i, n),
                                 bg=row_bg, fg="#7f97a3",
                                 activebackground="#1d2c35",
                                 activeforeground="#ffffff", bd=0,
                                 font=("Arial", 7, "bold"), padx=4, pady=0,
                                 cursor="hand2")
                info.grid(row=index + 1, column=2, sticky="ew")
                ToolTip(info, "Write the full status of " + str(name)
                        + " into the console: whether it really runs, since when, "
                          "its image, and the last lines it printed.")
            top.update_idletasks()
            width, height = top.winfo_reqwidth(), top.winfo_reqheight()
            x = anchor.winfo_rootx() + anchor.winfo_width() + 8
            y = anchor.winfo_rooty() - 4
            try:
                if x + width > anchor.winfo_screenwidth() - 8:
                    x = max(4, anchor.winfo_rootx() - width - 8)
                if y + height > anchor.winfo_screenheight() - 8:
                    y = max(4, anchor.winfo_screenheight() - height - 8)
            except tk.TclError:
                pass
            top.geometry("+%d+%d" % (max(4, x), max(4, y)))
            top.deiconify()
            try:
                top.lift()
            except tk.TclError:
                pass
            self._node_table_windows()
            top.bind("<Enter>", lambda event: self._cancel_node_table_close())
            top.bind("<Leave>", lambda event: self._schedule_node_table_close())

        wait = 70 if replacing else delay
        self._node_table_job = self.root.after(wait, show)

    def _on_node_tick(self):
        """A box was ticked or unticked."""
        self._schedule_tick_refresh()

    def _schedule_tick_refresh(self):
        """One repaint for a whole batch of ticks, not one per box."""
        job = getattr(self, "_tick_refresh_job", None)
        if job is not None:
            try:
                self.root.after_cancel(job)
            except Exception:
                pass
        try:
            self._tick_refresh_job = self.root.after(0, self._refresh_tick_state)
        except tk.TclError:
            self._tick_refresh_job = None

    def _refresh_tick_state(self):
        """Colours, the "assigned here" lines and the SELECT ALL caption."""
        self._tick_refresh_job = None
        self._repaint_cells()
        self._update_assigned_labels()
        self.update_toggle_button_text()

    def _on_var_change(self, *_args):
        """A tick changed for any reason: a click, a button, or the code."""
        self._schedule_tick_refresh()

    def toggle_all_checkboxes(self):
        if self.btn_toggle_select.cget("text") == "SELECT ALL":
            for var in self.node_vars:
                var.set(True)
            self.btn_toggle_select.configure(text="DESELECT ALL")
        else:
            for var in self.node_vars:
                var.set(False)
            self.btn_toggle_select.configure(text="SELECT ALL")

    def update_toggle_button_text(self):
        if not self.node_vars:
            self.btn_toggle_select.configure(text="SELECT ALL")
            return
        all_checked = all(var.get() for var in self.node_vars)
        if all_checked:
            self.btn_toggle_select.configure(text="DESELECT ALL")
        else:
            self.btn_toggle_select.configure(text="SELECT ALL")

    def browse_folder(self):
        path = filedialog.askdirectory()
        if path:
            self.folder_path.set(path)
            self._refresh_folder_hint()

    def _show_watchdog_state(self):
        """The word beside the switch always tells the truth about it."""
        if not hasattr(self, "watchdog_word"):
            return
        on = bool(self.auto_restart.get())
        try:
            self.watchdog_word.config(text="ON" if on else "OFF",
                                      fg=OK_GREEN if on else MUTED)
        except tk.TclError:
            pass

    def _on_watchdog_toggle(self):
        """The switch was moved: say what that means, in the console."""
        self._show_watchdog_state()
        if self.auto_restart.get():
            self.logger.log("✅ Auto-Watchdog ON - a node that stops will be "
                            "started again by itself, on every computer.")
        else:
            self.logger.log("⚪ Auto-Watchdog OFF - stopped nodes stay stopped "
                            "until you press RESTART or DEPLOY.")

    def _show_seed_state(self):
        """The word beside the chain-copy switch always tells the truth about it."""
        if not hasattr(self, "seed_word"):
            return
        on = bool(self.seed_chain.get())
        try:
            self.seed_word.config(text="ON" if on else "OFF",
                                  fg=OK_GREEN if on else MUTED)
        except tk.TclError:
            pass

    def _on_seed_toggle(self):
        """The switch was moved: say what the next deploy will do, in the console."""
        self._show_seed_state()
        if self.seed_chain.get():
            self.logger.log("✅ Chain copy ON - a new node takes the blockchain "
                            "from a node on that computer that already has it. The "
                            "node lending it is paused for the length of the copy.")
        else:
            self.logger.log("⚪ Chain copy OFF - every new node syncs the blockchain "
                            "from the network itself.")

    def update_node_checkboxes(self, *args):
        """Redraw the Node Manager: one clearly separated block per computer."""
        if not hasattr(self, "check_frame"):
            return

        old_checked = {}
        for block in self.target_blocks:
            old_checked[block["identity"]] = [var.get() for var in block["vars"]]

        for child in self.check_frame.winfo_children():
            child.destroy()
        self.target_blocks = []
        self.node_vars = []

        counts = {}
        for entry in self.targets:
            identity = entry.identity
            if identity in self.block_counts:
                try:
                    wanted = int(self.block_counts[identity])
                except (TypeError, ValueError):
                    wanted = 0
            else:
                wanted = 0 if getattr(entry, "kind", "local") != "local" else 1
            counts[identity] = max(0, min(self.MAX_NODES_PER_COMPUTER, wanted))
        self.block_counts.update(counts)
        self.nodes_count.set(str(max(counts.values()) if counts else 0))

        for entry in self.targets:
            identity = entry.identity
            nodes_count_int = counts[identity]
            remote = getattr(entry, "kind", "local") != "local"
            tint = target_store.color_of(entry)
            header_text = entry.describe() if remote else (entry.name + " — this computer")

            block = {"entry": entry, "identity": identity, "name": entry.name,
                     "remote": remote, "color": tint, "vars": [], "cells": [],
                     "names": [], "height_var": None, "bar": None,
                     "assigned_lbl": None, "count_var": None}

            soft = wash(self.BLOCK_BG, tint, 0.07)
            bright = color_store.shade(tint, 1.75)
            quiet = wash(FIELD_BG, tint, 0.16)
            block["soft"] = soft
            block_frame = tk.Frame(self.check_frame, bg=soft,
                                   highlightbackground=tint, highlightthickness=1)
            block_frame.pack(fill="x", pady=(0, 8), anchor="w")
            tk.Frame(block_frame, bg=tint, height=3).pack(fill="x")

            header = tk.Frame(block_frame, bg=soft)
            header.pack(fill="x")
            header_text_color = bright
            tk.Label(header, text=(" ⚙ " if remote else " ⌂ ") + entry.name,
                     bg=soft, fg=header_text_color, font=("Segoe UI", 10, "bold"),
                     anchor="w", padx=6, pady=3).pack(side="left")
            count_var = tk.StringVar(value=str(nodes_count_int))
            block["count_var"] = count_var

            def apply_count(b=block, v=count_var):
                self._set_block_count(b, v.get())

            spin = tk.Spinbox(header, from_=0, to=self.MAX_NODES_PER_COMPUTER, width=3,
                              textvariable=count_var, justify="center",
                              bg=FIELD_BG, fg=bright,
                              insertbackground=TEXT_COLOR,
                              buttonbackground=self.OFF_GRAY, bd=0, relief="flat",
                              highlightthickness=1,
                              highlightbackground=wash(soft, tint, 0.5),
                              font=("Segoe UI", 10, "bold"),
                              command=apply_count)
            spin.pack(side="left", padx=(4, 2))
            spin.bind("<Return>", lambda event: apply_count())
            spin.bind("<FocusOut>", lambda event: apply_count())
            add_right_click(spin)
            ToolTip(spin, "How many nodes run on " + header_text +
                            ". 2 here and 5 there means two nodes on this PC and "
                              "five on that server; the boxes below become "
                              "sn01..snN of that computer.")
            tk.Label(header, text="SN here", bg=soft, fg=bright,
                     font=FONT_SMALL).pack(side="left", padx=(3, 4))
            for caption, value in (("NONE", False), ("ALL", True)):
                make_button(header, caption,
                            command=lambda b=block, v=value: self._set_block_ticks(b, v),
                            font=FONT_SMALL, padx=7, pady=1,
                            bg=quiet, fg=bright,
                            activebackground=wash(soft, tint, 0.7),
                            activeforeground=BG_COLOR,
                            highlightbackground=wash(soft, tint, 0.55)).pack(
                    side="left", padx=(3, 0))
            make_button(header, "🎨",
                        command=lambda b=block: self._pick_block_color(b),
                        font=FONT_SMALL, padx=5, pady=1,
                        bg=quiet, fg=bright,
                        activebackground=wash(soft, tint, 0.7),
                        activeforeground=BG_COLOR,
                        highlightbackground=wash(soft, tint, 0.55)).pack(
                side="left", padx=(6, 0))
            ToolTip(header, "Nodes ticked in this block run on " + header_text
                            + ". The same sn01 can also be ticked in another "
                              "block: that is a second node on a second machine."
                              "  🎨 paints this computer's own colour.")

            block["assigned_lbl"] = tk.Label(block_frame, text="", bg=soft,
                                             fg=bright,
                                             font=FONT_SMALL, anchor="w")
            block["assigned_lbl"].pack(fill="x", padx=8, pady=(4, 0))

            cells_row = tk.Frame(block_frame, bg=soft)
            cells_row.pack(fill="x", padx=6, pady=6)

            previous = old_checked.get(identity)
            vars_, cells, names = [], [], []
            for i in range(nodes_count_int):
                name = f"sn{i+1:02d}"
                names.append(name)
                if previous is not None and i < len(previous):
                    value = previous[i]
                else:
                    value = True
                var = tk.BooleanVar(value=value)
                var.trace_add("write", self._on_var_change)
                vars_.append(var)

            for i, var in enumerate(vars_):
                cell = tk.Frame(cells_row, bg=tint, padx=3, pady=3)
                cb = tk.Checkbutton(cell, text=names[i], variable=var,
                                    command=self._on_node_tick,
                                    bg=self.OFF_GRAY, fg=TEXT_COLOR,
                                    selectcolor="#0b1114",
                                    activebackground=self.OFF_GRAY,
                                    activeforeground=ACCENT_COLOR,
                                    highlightbackground=soft,
                                    highlightcolor=tint,
                                    font=("Segoe UI", 10, "bold"),
                                    padx=9, pady=5)
                cb.pack()
                cell.pack(side="left", padx=4)
                ToolTip(cb, f"{names[i]} on {header_text}\n"
                            "green = running · red = ticked but down · "
                            "gray = not used here")
                cells.append(cell)

            height_var = tk.StringVar(value="Height: —")
            bar_holder = tk.Frame(block_frame, bg=soft)
            bar_holder.pack(fill="x", padx=8, pady=(0, 7))
            tk.Label(bar_holder, textvariable=height_var, bg=soft,
                     fg=MUTED, font=FONT_MONO, anchor="w").pack(fill="x")
            bar = ttk.Progressbar(bar_holder, style="Custom.Horizontal.TProgressbar",
                                  orient="horizontal", mode="determinate")
            bar.pack(fill="x")

            block["vars"], block["cells"], block["names"] = vars_, cells, names
            block["height_var"], block["bar"] = height_var, bar
            self.target_blocks.append(block)
            self.node_vars.extend(vars_)

        self._repaint_cells()
        self._update_assigned_labels()
        self.update_toggle_button_text()
        self.scroll_container.fit()

    def refresh_target_rows(self):
        """Redraws the list of computers and the server choices in every row."""
        if not hasattr(self, "targets_inner"):
            return
        for child in self.targets_inner.winfo_children():
            child.destroy()

        self.targets = target_store.assign_colors(self.targets)
        self.target_row_notes = {}

        for entry in self.targets:
            remote = getattr(entry, "kind", "local") != "local"
            tint = target_store.color_of(entry)
            row = tk.Frame(self.targets_inner, bg=CARD_BG, highlightthickness=1,
                           highlightbackground=CARD_EDGE)
            row.pack(fill="x", pady=(0, 6), anchor="w")

            top = tk.Frame(row, bg=CARD_BG)
            top.pack(fill="x", padx=8, pady=(5, 0))

            tk.Frame(top, bg=tint, width=10, height=10,
                     highlightbackground=color_store.shade(tint, 0.55),
                     highlightthickness=1).pack(side="left", padx=(0, 7))

            if remote:
                make_button(top, "REMOVE",
                            command=lambda e=entry: self.forget_target(e),
                            font=FONT_SMALL, padx=7, pady=1, kind="danger").pack(
                    side="right")
            make_button(top, "TEST", command=lambda e=entry: self.test_target(e),
                        font=FONT_SMALL, padx=7, pady=1).pack(side="right", padx=(0, 5))

            text = "▸ " + entry.name + ("" if remote else " · this PC")
            name_lbl = tk.Label(top, text=text, bg=CARD_BG, fg=TEXT_COLOR,
                                font=("Segoe UI", 10, "bold"), anchor="w")
            name_lbl.pack(side="left")
            ToolTip(name_lbl, (entry.describe() + " — reached over ssh from here. "
                               if remote else "The computer this window runs on. ")
                              + "Its nodes are in the block of the same colour.")

            actions = tk.Frame(row, bg=CARD_BG)
            actions.pack(fill="x", padx=8, pady=(2, 6))
            for caption, action, colour in (
                    ("DELETE", "delete", DANGER),
                    ("RESTART", "restart", ACCENT_COLOR),
                    ("STOP", "stop", "#f0ad4e")):
                button = make_button(actions, caption,
                                     command=lambda e=entry, a=action:
                                     self.node_action(e, a),
                                     font=FONT_SMALL, padx=7, pady=1, kind="link",
                                     fg=colour, activebackground=wash(CARD_BG, colour, 0.3),
                                     activeforeground=BG_COLOR)
                button.pack(side="right", padx=(3, 0))
                ToolTip(button, self.NODE_ACTION_HINTS[action].replace(
                    "{name}", entry.name))

            note = tk.Label(actions, text="", bg=FIELD_BG, fg=MUTED,
                            font=FONT_SMALL, anchor="w", padx=8, pady=3,
                            highlightbackground=FIELD_EDGE, highlightthickness=1,
                            cursor="hand2")
            note.pack(side="left")
            note.bind("<Enter>", lambda event, a=note, i=entry.identity:
                      self._open_node_table(a, i))
            note.bind("<Leave>", lambda event: self._schedule_node_table_close())
            note.bind("<Destroy>", lambda event: self._close_node_table())
            self.target_row_notes[entry.identity] = note

        self.target_choices = [entry.name for entry in self.targets]
        if len(self.targets) > 1:
            self.targets_note.config(text="Each computer gets its own node block "
                                          "and its own colour above.")
        else:
            self.targets_note.config(text="")
        self.update_node_checkboxes()
        self.targets_area.fit()

    def test_target(self, entry):
        """Asks one computer what it can run; the answer goes to the log."""
        self.logger.log("Checking " + entry.describe() + " ...")
        self.ctrl.run_async(self.ctrl.target_probe, None, entry)

    NODE_ACTIONS = {
        "stop": (["stop"], "stopped"),
        "restart": (["restart"], "restarted"),
        "delete": (["rm", "-f"], "deleted"),
    }
    NODE_ACTION_HINTS = {
        "stop": "docker stop on {name}: the nodes ticked in its block are "
                "stopped, nothing is deleted. RESTART or DEPLOY brings them back.",
        "restart": "docker restart on {name}: the nodes ticked in its block "
                   "start again with the data they already have.",
        "delete": "docker rm -f on {name}: those containers are removed. Their "
                  "folders and chain data stay on that computer, so DEPLOY can "
                  "bring the same nodes back. Asks first and names every node.",
    }

    def node_status_action(self, identity, name):
        """The ℹ button: ask one computer about ONE node, answer in the console."""
        block = self.block_for(identity)
        entry = (block or {}).get("entry")
        if entry is None:
            self.logger.log("ℹ️ That computer is no longer in your list.")
            return False
        wanted = False
        if block:
            try:
                wanted = bool(block["vars"][block["names"].index(name)].get())
            except (ValueError, IndexError, tk.TclError):
                wanted = False
        self.logger.log("⏳ STATUS " + str(name) + " on " + str(entry.name) + " ...")
        self.ctrl.run_async(self._run_node_status, None, entry, str(name), wanted)
        return True

    def _run_node_status(self, entry, name, wanted):
        """Worker thread: what that computer says about that node, line by line."""
        try:
            lines = self.ctrl.node_status(entry, name) or []
        except Exception as exc:
            lines = ["❌ Could not ask " + str(entry.name) + " about " + name
                     + ": " + str(exc)]
        for line in lines:
            self.logger.log(line)
        self.logger.log("    " + ("ticked in your " + str(entry.name)
                                  + " block: you want it running" if wanted else
                                  "not ticked in its block: the app leaves it alone"))
        return lines

    def needs_local_folder(self):
        """True when a node you ticked runs on THIS computer (its data lands here)."""
        return any(getattr(transport, "kind", "local") == "local"
                   for transport, _index, _name in self.assignments())

    def working_folder(self):
        """The chosen folder, or the app's own spot when no node needs a real one."""
        path = self.folder_path.get().strip()
        if path:
            return path
        path = os.path.join(os.path.expanduser("~"), ".xeqm_deploy")
        try:
            os.makedirs(path, exist_ok=True)
        except OSError:
            pass
        return path

    def commit_folder(self, event=None):
        """Take the path you typed in the box: ~ and quotes are allowed."""
        raw = self.folder_path.get().strip().strip('"').strip("'").strip()
        if not raw:
            self.folder_path.set("")
            self._refresh_folder_hint()
            return ""
        path = os.path.abspath(os.path.expandvars(os.path.expanduser(raw)))
        if os.path.isdir(path):
            self.folder_path.set(path)
            self._refresh_folder_hint()
            return path
        wants_it = event is not None and getattr(event, "keysym", "") == "Return"
        if not wants_it:
            self.logger.log("ℹ️ That folder does not exist yet: press Enter in the "
                            "box to create it, or Browse for one that does.")
            self._refresh_folder_hint()
            return ""
        try:
            os.makedirs(path, exist_ok=True)
        except OSError as exc:
            self.logger.log("❌ That folder cannot be used: " + str(exc))
            return ""
        self.folder_path.set(path)
        self.logger.log("✅ Using " + path + " - nodes on this PC keep their data "
                        "there. Folder created.")
        self._refresh_folder_hint()
        return path

    def _refresh_folder_hint(self):
        """One short word under the box; the tooltip says the rest."""
        if self.folder_path.get().strip():
            self.folder_hint.config(text="✓ in use for nodes on this PC",
                                    fg="#2ecc71")
        elif self.needs_local_folder():
            self.folder_hint.config(text="✎ needed here: type it or Browse",
                                    fg="#e0a03c")
        else:
            self.folder_hint.config(text="○ not needed: no node runs on this PC",
                                    fg="#8aa0a6")

    DAEMON_DOWN_MARKS = ("failed to connect to the docker api",
                         "cannot connect the docker daemon",
                         "daemon not running", "is it running",
                         "the system cannot find the file specified")

    @classmethod
    def _daemon_down(cls, text):
        """True when docker says the daemon itself is not there."""
        low = str(text or "").lower()
        return any(mark in low for mark in cls.DAEMON_DOWN_MARKS)

    def revive_dead_nodes(self, dead):
        """Watchdog: bring stopped nodes back up WITHOUT a full redeploy."""
        if not dead:
            return False
        self.logger.log("⚠️ WATCHDOG: stopped "
                        + ", ".join(str(name) + " · " + str(entry.name)
                                    for entry, name in dead)
                        + " — starting them again (no redeploy).")
        self.ctrl.run_async(self._run_revive, None, list(dead))
        return True

    def _run_revive(self, dead):
        """Worker thread: docker start each stopped node; deploy only what is gone."""
        need_deploy, daemon_down_local, daemon_down_remote = [], [], []
        for entry, name in dead:
            reason = ""
            try:
                result = entry.docker(["start", str(name)],
                                      timeout=entry.ps_timeout + 60)
                code = getattr(result, "returncode", 1)
                reason = (str(getattr(result, "stdout", "") or "") + " "
                          + str(getattr(result, "stderr", "") or ""))
            except Exception as exc:
                code, reason = 1, str(exc)
            if code == 0:
                self.logger.log("▶ " + str(name) + " is running again on "
                                + str(entry.name) + ".")
                continue
            if self._daemon_down(reason):
                (daemon_down_local
                 if getattr(entry, "kind", "local") == "local"
                 else daemon_down_remote).append(entry)
                continue
            if "no such container" in reason.lower():
                need_deploy.append((entry, name))
                continue
            line = next((part.strip() for part in reason.splitlines() if part.strip()),
                         "exit code " + str(code))
            self.logger.log("❌ docker start " + str(name) + " on " + str(entry.name)
                            + " said: " + line)
            need_deploy.append((entry, name))

        if daemon_down_local:
            self.logger.log("🐳 Docker on THIS computer is not answering - the nodes "
                            "are fine, the daemon is asleep. Waking it up...")
            self._pending_revive = [pair for pair in dead
                                    if getattr(pair[0], "kind", "local") == "local"]
            self.ui_queue.put((self.wake_docker, ()))
        for entry in daemon_down_remote:
            self.logger.log("🐳 Docker is not running on " + entry.describe()
                            + ". On that server: sudo systemctl start docker — then "
                              "the watchdog raises the nodes by itself.")
        if need_deploy and not daemon_down_local:
            self.logger.log("🛠 Those containers are gone, so they are deployed again "
                            "from your blocks...")
            self.ui_queue.put((self.deploy, ()))
        return True

    def wake_docker(self):
        """Start Docker Desktop here; the stopped nodes are raised once it answers."""
        if os.name != "nt":
            self.logger.log("ℹ️ Start the daemon: sudo systemctl start docker")
            return False
        path = os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"),
                            "Docker", "Docker", "Docker Desktop.exe")
        try:
            os.startfile(path if os.path.exists(path) else "docker-desktop://")
        except OSError as exc:
            self.logger.log("❌ Could not start Docker Desktop: " + str(exc))
            return False
        self.logger.log("🚀 Docker Desktop is starting. The nodes come up by "
                        "themselves the moment it answers.")
        self.ctrl.run_async(self._wait_for_docker, None)
        return True

    def _wait_for_docker(self, tries=24):
        """Wait for the daemon to answer, then finish what the watchdog started."""
        entry = target_store.find(self.targets, target_store.LOCAL_NAME)
        if entry is None:
            return False
        for _ in range(int(tries)):
            if not self.running:
                return False
            try:
                probe = entry.docker(["version", "--format", "{{.Server.Version}}"],
                                     timeout=entry.ps_timeout + 10)
                if getattr(probe, "returncode", 1) == 0:
                    self.logger.log("✅ Docker answers again.")
                    dead = getattr(self, "_pending_revive", None)
                    self._pending_revive = None
                    if dead:
                        self._run_revive(dead)
                    return True
            except Exception:
                pass
            time.sleep(3)
        self.logger.log("❌ Docker still does not answer. Open Docker Desktop and "
                        "start it once by hand; after that the nodes come up on "
                        "their own.")
        return False

    def node_action(self, entry, action):
        """STOP / RESTART / DELETE for one computer's nodes (its own row)."""
        if action not in self.NODE_ACTIONS:
            return False
        if getattr(self, "is_deploying", False):
            self.logger.log("⚠️ Wait for the deploy to finish before "
                            + action + "ing nodes on " + entry.name + ".")
            return False
        block = self.block_for(entry.identity)
        ticked = [block["names"][i] for i, var in enumerate(block["vars"])
                  if var.get()] if block else []
        running = sorted(self._running_by_target.get(entry.identity) or ())
        if action == "delete":
            names = sorted(set(ticked) | set(running))
        else:
            names = ticked
        if not names:
            self.logger.log("ℹ️ Nothing to " + action + " on " + entry.name
                            + " yet: put a number in its SN box and tick the nodes.")
            return False
        if action == "delete":
            answer = messagebox.askyesno(
                "Delete nodes on " + entry.name,
                "Remove these containers on " + entry.describe() + "?\n\n    "
                + ", ".join(names)
                + "\n\nThe containers are gone (docker rm -f). Their folders and "
                "chain data stay on that computer, so DEPLOY brings the same "
                "nodes back with the same data.\n\nThis removes nodes only on "
                + entry.name + ". The computer stays on your list.")
            if not answer:
                self.logger.log("ℹ️ DELETE on " + entry.name + " cancelled: "
                                + ", ".join(names) + " untouched.")
                return False
        if action == "stop" and self.auto_restart.get():
            self.logger.log("ℹ️ Auto-Watchdog is on: it will start these again within "
                            "a minute. Untick it to keep them stopped.")
        self.logger.log("⏳ " + action.upper() + " " + ", ".join(names)
                        + " on " + entry.name + " ...")
        local_base = None
        if getattr(entry, "kind", "local") == "local":
            local_base = self.folder_path.get().strip() or self.working_folder()
        self.ctrl.run_async(self._run_node_action, None, entry, action, names, local_base)
        return True

    def _run_node_action(self, entry, action, names, local_base=None):
        """Worker thread: one docker call on that computer, then the answer."""
        if action in ("stop", "delete"):
            if not self.ctrl.stop_oracle_for_nodes(entry, names, local_base=local_base):
                self.logger.log("❌ " + action.upper() +
                                " cancelled because the attached oracle could not be stopped.")
                return
        argv, past = self.NODE_ACTIONS[action]
        try:
            result = entry.docker(list(argv) + list(names),
                                  timeout=entry.ps_timeout + 90)
        except Exception as exc:
            self.logger.log("❌ " + action.upper() + " could not run on "
                            + entry.name + ": " + str(exc))
            return
        code = getattr(result, "returncode", 1)
        text = (str(getattr(result, "stdout", "") or "")
                + "\n" + str(getattr(result, "stderr", "") or "")).strip()
        if code == 0:
            self.logger.log("✅ " + ", ".join(names) + " " + past + " on "
                            + entry.name + ". The boxes update in a moment.")
            return
        reason = next((line for line in text.splitlines() if line.strip()),
                      "exit code " + str(code))
        self.logger.log("❌ " + action.upper() + " on " + entry.name + " said: "
                        + reason)

    def _pick_block_color(self, block):
        """Paints one computer's block a colour you choose yourself."""
        entry = block["entry"]
        current = color_store.normal(block.get("color")
                                     or target_store.color_of(entry)) \
            or color_store.LOCAL_COLOR
        try:
            _rgb, chosen = colorchooser.askcolor(
                color=current, title="The colour of " + entry.name)
        except tk.TclError as exc:
            self.logger.log("❌ The colour box could not open: " + str(exc))
            return
        chosen = color_store.normal(chosen)
        if not chosen:
            return          # cancelled: nothing changes
        entry.color = chosen
        try:
            target_store.save(self.targets)
        except OSError as exc:
            self.logger.log("⚠️ The colour is shown but could not be saved: " + str(exc))
        sharing = [other.name for other in self.targets
                   if other is not entry
                   and color_store.normal(target_store.color_of(other)) == chosen]
        self.targets = target_store.assign_colors(self.targets)
        self.refresh_target_rows()
        if sharing:
            self.logger.log("⚠️ 🎨 " + entry.name + " is " + chosen + " now, the "
                            "same colour as " + ", ".join(sharing)
                            + ". Blocks still say which machine is which, but "
                              "the colours no longer tell them apart.")
        else:
            self.logger.log("🎨 " + entry.name + " is " + chosen + " now.")

    def forget_target(self, entry):
        """Stops managing a server here."""
        block = self.block_for(entry.identity)
        mine = [block["names"][i] for i, var in enumerate(block["vars"])
                if var.get()] if block else []
        warning = ""
        if mine:
            warning = ("\n\nTicked nodes there: " + ", ".join(mine)
                       + ". Their boxes disappear with the block. They are NOT "
                       "moved to this computer: nothing will be deployed here "
                       "behind your back.")
        answer = messagebox.askyesno(
            "Stop managing this server",
            "Remove " + entry.describe() + " from this window?\n\n"
            "Its nodes keep running there and keep their data. Start and stop them "
            "yourself on the server, or add the server back here." + warning)
        if not answer:
            return
        rest, removed = target_store.remove(self.targets, entry.name)
        if not removed:
            self.logger.log(entry.describe() + " could not be removed.")
            return
        self.targets = rest
        try:
            target_store.save(self.targets)
        except OSError as exc:
            self.logger.log("Could not save the server list: " + str(exc))
        self.logger.log(entry.describe() + " is no longer managed here. Its nodes keep "
                        "running there until you stop them yourself.")
        self.refresh_target_rows()

    def _form_config(self, fields):
        """The dialog fields as the settings of one server."""
        return {"kind": "ssh",
                "name": fields["Name"].get().strip(),
                "host": fields["Host"].get().strip(),
                "user": fields["User"].get().strip(),
                "port": fields["Port"].get().strip() or "22",
                "key_path": fields["Key file"].get().strip(),
                "remote_dir": fields["Folder on the server"].get().strip() or "~/xeqm"}

    def _probe_shown(self, status, transport, info):
        """Writes what one computer answered into the dialog and the log."""
        try:
            if not status.winfo_exists():
                return
        except tk.TclError:
            return
        if not isinstance(info, dict):
            status.config(text="Could not reach " + transport.describe()
                          + ". Check the address, the port and the key.", fg="#e74c3c")
            return
        if info.get("ok"):
            status.config(text=transport.describe() + " is ready: Docker "
                          + str(info.get("docker_version", "")) + ", "
                          + str(round(int(info.get("ram_mb", 0) or 0) / 1024.0, 1)) + " GB RAM, "
                          + str(info.get("cores", "?")) + " cores.", fg="#2ecc71")
        else:
            first = (info.get("problems") or ["Docker is not usable there yet."])[0]
            status.config(text=first, fg="#e74c3c")

    def _pick_key_file(self, variable):
        """Chooses a private key file and puts its path in the dialog field."""
        start = os.path.expanduser(os.path.join("~", ".ssh"))
        path = filedialog.askopenfilename(
            title="Your private key",
            initialdir=start if os.path.isdir(start) else os.path.expanduser("~"))
        if path:
            variable.set(path)

    def add_server_dialog(self):
        """A small window to describe a server this computer can reach over ssh."""
        win = tk.Toplevel(self.root)
        win.title("Add a server")
        apply_icon(win)
        win.configure(bg=BG_COLOR)
        win.transient(self.root)
        win.resizable(False, False)

        rows = [("Name", "vps1", "a short name you will recognise"),
                ("Host", "", "IP or hostname, e.g. 45.60.1.20"),
                ("User", "ubuntu", "the login whose key this computer has"),
                ("Port", "22", "ssh port"),
                ("Key file", "", "private key without a password, e.g. ~/.ssh/id_ed25519"),
                ("Folder on the server", "~/xeqm", "where that server keeps its node data")]
        fields = {}
        for row_index, (label, value, hint) in enumerate(rows):
            tk.Label(win, text=label, bg=BG_COLOR, fg=MUTED,
                     font=FONT_SMALL, anchor="w").grid(
                row=row_index, column=0, sticky="w", padx=(12, 6), pady=4)
            var = tk.StringVar(value=value)
            fields[label] = var
            box = make_field(win, textvariable=var, width=32)
            box.grid(row=row_index, column=1, sticky="we", padx=2, pady=4, ipady=3)
            ToolTip(box, hint)
            if label == "Key file":
                make_button(win, "…", command=lambda v=var: self._pick_key_file(v),
                            width=3, padx=0).grid(row=row_index, column=2,
                                                  padx=(6, 12))

        status = tk.Label(win, text="Docker must be installed there and your key must be "
                                    "accepted. Nothing is changed until you press TEST.",
                          bg=BG_COLOR, fg=MUTED, font=FONT_SMALL, justify="left",
                          wraplength=380, anchor="w")
        status.grid(row=len(rows), column=0, columnspan=3, sticky="w",
                    padx=12, pady=(6, 2))

        buttons = tk.Frame(win, bg=BG_COLOR)
        buttons.grid(row=len(rows) + 1, column=0, columnspan=3, sticky="ew",
                     padx=12, pady=(4, 12))

        def test():
            try:
                transport = target_store.build(self._form_config(fields))
            except (ValueError, OSError) as exc:
                status.config(text=str(exc), fg="#e74c3c")
                return
            status.config(text="Reaching " + transport.describe() + " ...", fg=TEXT_COLOR)
            self.ctrl.run_async(self.ctrl.target_probe,
                                lambda info: self._probe_shown(status, transport, info),
                                transport)

        def save():
            try:
                transport = target_store.build(self._form_config(fields))
            except (ValueError, OSError) as exc:
                status.config(text=str(exc), fg="#e74c3c")
                return
            if target_store.find(self.targets, transport.name):
                status.config(text="There is already an entry with that name.", fg="#e74c3c")
                return
            self.targets = target_store.assign_colors(self.targets + [transport])
            try:
                target_store.save(self.targets)
            except OSError as exc:
                status.config(text="Could not save the list: " + str(exc), fg="#e74c3c")
                return
            self.logger.log("Saved " + transport.describe() + " in its own colour "
                            + transport.color + ". Tick nodes inside its block to run "
                            "them there - ALL does the whole set in one click.")
            self.refresh_target_rows()
            win.destroy()

        make_button(buttons, "TEST CONNECTION", command=test).pack(side="left")
        make_button(buttons, "SAVE", command=save, kind="primary",
                    padx=16).pack(side="left", padx=6)
        make_button(buttons, "CANCEL", command=win.destroy, kind="link",
                    padx=10, pady=5).pack(side="right")

    def update_ip_display(self):
        """Safely retrieves the IP address and prevents sticking at 'Detecting IP...'"""
        def fetch():
            try:
                ip = Network.get_public_ip()
            except Exception:
                ip = "Unknown"

            if not self.running:
                return

            if ip and ip != "Unknown":
                self.ui_queue.put((lambda: self.current_ip_var.set(f"IP: {ip}"), ()))
            else:
                self.ui_queue.put(
                    (lambda: self.root.after(5000, self.update_ip_display), ())
                )

        threading.Thread(target=fetch, daemon=True).start()

    def ip_changed(self, new_ip):
        """Called from the watchdog thread; defers all Tk work to the main thread."""
        if not self.running:
            return
        self.ui_queue.put((self._apply_ip_change, (new_ip,)))

    def _apply_ip_change(self, new_ip):
        """Runs on the main thread: updates the IP and triggers auto-redeploy if enabled."""
        if not self.running:
            return

        if new_ip and new_ip != "Unknown":
            self.current_ip_var.set(f"IP: {new_ip}")

        if getattr(self, 'is_deploying', False):
            self.logger.log(f"🌐 IP change detected ({new_ip}), but deployment is already in progress.")
            return

        if self.auto_restart.get():
            self.logger.log(f"⚠️ WATCHDOG: IP Change detected -> {new_ip}. Triggering auto-redeploy...")
            self.deploy()

    def deploy(self):
        with self._deploy_lock:
            if self.is_deploying:
                self.logger.log("⚠️ WATCHDOG/DEPLOY: Deployment already in progress. Command ignored.")
                return
            self.is_deploying = True
            
        path = self.folder_path.get().strip().strip('"').strip("'")
        wanted = self.assignments()
        if not wanted:
            self.is_deploying = False
            return
        needs_local = any(getattr(transport, "kind", "local") == "local"
                          for transport, _i, _n in wanted)
        if not path:
            if needs_local:
                self.logger.log("❌ DEPLOY needs a data folder: nodes ticked on THIS "
                                "computer keep their chain data there - pick one above.")
                self.is_deploying = False
                return
            path = os.path.join(os.path.expanduser("~"), ".xeqm_deploy")
            try:
                os.makedirs(path, exist_ok=True)
            except OSError:
                pass
            self.logger.log("✅ No folder needed for this deploy: every node runs on "
                            "its own server and keeps its data there. Working notes: " + path)
        elif not os.path.isdir(path):
            try:
                os.makedirs(path, exist_ok=True)
                self.logger.log("✅ Created the folder you typed: " + path)
            except OSError as exc:
                self.logger.log("❌ That data folder cannot be used: " + str(exc))
                self.is_deploying = False
                return
            
        try:
            # Validate Outgoing Peers
            peers_str = self.max_out_peers.get().strip()
            peers_val = 16 if (not peers_str or peers_str == "0") else int(peers_str)
            
            # Validate Incoming Peers
            in_peers_str = self.max_in_peers.get().strip()
            in_peers_val = 0 if not in_peers_str else int(in_peers_str)
        except ValueError:
            self.logger.log("❌ DEPLOY ERROR: Invalid numeric fields.")
            self.is_deploying = False
            return

        if peers_val < 0 or in_peers_val < 0:
            self.logger.log("❌ DEPLOY ERROR: Peer counts cannot be negative.")
            self.is_deploying = False
            return

        total_pairs = len(wanted)
        if total_pairs == 0:
            self.logger.log("⚠️ DEPLOY CANCELLED: no node to run. Put a number in "
                            "the SN box of the computer that should run some.")
            self.is_deploying = False
            return

        groups = {}
        for transport, index, _name in wanted:
            groups.setdefault(transport.identity, [transport, []])[1].append(index)
        ordered = sorted(groups.values(),
                         key=lambda pair: (getattr(pair[0], "kind", "local") != "local",
                                           str(pair[0].name).lower()))

        local_entry = target_store.find(self.targets, target_store.LOCAL_NAME)
        local_indices = next((indices for transport, indices in ordered
                              if transport is local_entry), [])
        if local_indices:
            known_running = set(self._running_cache)
            tracked = DockerManager.load_deployed(path, fallback_names=known_running)
            extra_running = DockerManager.running_deselected(tracked, local_indices,
                                                             known_running)
            if extra_running:
                self.logger.log(
                    f"ℹ️ RAM check also counts {len(extra_running)} running node(s) "
                    f"from an earlier deploy: {', '.join(extra_running)}"
                )

            is_safe, error_msg = DockerManager.validate_ram_safety(
                local_indices, extra_nodes=len(extra_running))
            if not is_safe:
                messagebox.showerror("Resource Limit", error_msg)
                self.logger.log("❌ DEPLOY ABORTED: Insufficient system RAM available.")
                self.is_deploying = False
                return

        known_running_by_target = {
            transport.identity: set(self._running_by_target.get(transport.identity, ()))
            for transport, _indices in ordered}
        
        current_ip = self.current_ip_var.get().replace("IP: ", "").strip()
        if current_ip in ("", "Detecting IP...", "Unknown"):
            current_ip = Network.get_public_ip()
        if not current_ip or current_ip == "Unknown":
            if needs_local:
                messagebox.showerror(
                    "IP Detection Failed",
                    "Could not detect a valid public IPv4 address.\n"
                    "Deployment aborted because nodes on this computer need a "
                    "reachable public IP."
                )
                self.logger.log("❌ DEPLOY ABORTED: Public IP could not be detected.")
                self.is_deploying = False
                return
            current_ip = ""

        places = ", ".join(
            transport.describe() + ": " + ", ".join(f"sn{i + 1:02d}" for i in indices)
            for transport, indices in ordered)

        self.logger.log(
            f"🚀 Deploying {total_pairs} node(s)... "
            + (f"IP: {current_ip} | " if current_ip else "IP: each server detects its own | ")
            + f"Max Out Peers: {peers_val} | Max In Peers: {in_peers_val}"
            + (" | chain copy: ON" if self.seed_chain.get() else " | chain copy: OFF")
        )
        self.logger.log("🗺️ " + places)
        self._last_deploy = {
            "path": path, "ip": current_ip,
            "groups": [(transport, [f"sn{i + 1:02d}" for i in indices])
                       for transport, indices in ordered],
        }

        self.ctrl.run_async(
            self.ctrl.deploy_groups,
            self.on_deploy_finished,
            ordered,
            path,
            current_ip,
            peers_val,
            in_peers_val,
            known_running_by_target,
            bool(self.seed_chain.get())
        )

    def on_deploy_finished(self, result):
        self.is_deploying = False

        failed = []
        if isinstance(result, list):
            if not result:
                return
            failed = [transport.describe() for transport, done in result if not done]
        elif result is False:
            failed = [target_store.LOCAL_NAME]

        if failed:
            self.logger.log("❌ DOCKER ERROR: Failed to deploy nodes on: "
                            + ", ".join(failed))
            if len(failed) < (len(result) if isinstance(result, list) else 1):
                self.logger.log("The other computers finished — read the lines above "
                                "for what each one said.")
            return

        self.logger.log("✅ Docker configuration applied successfully.")
        if self.exiomnet_auto.get():
            info = getattr(self, "_last_deploy", None) or {}
            join_groups = []
            for transport, names in info.get("groups", []):
                if not names:
                    continue
                if getattr(transport, "kind", "local") == "local":
                    ip = info.get("ip") or Network.get_public_ip()
                    base = info.get("path")
                else:
                    ip = transport.public_ip()
                    base = None
                if not ip or ip == "Unknown":
                    self.logger.log("ℹ️ EXIOMnet: skipped " + transport.describe()
                                    + " — its public IPv4 is unknown; join it manually"
                                    " once the network answers.")
                    continue
                join_groups.append((transport, names, base, ip))
            if join_groups:
                self.logger.log(
                    "ℹ️ EXIOMnet: setting up the relay for the freshly deployed nodes."
                    " The node needs a minute to open its socket; the setup script keeps"
                    " retrying until it appears."
                )
                self.ctrl.run_async(self.ctrl.exiomnet_join_groups,
                                    self._on_exiomnet_join, join_groups)

    def _exiomnet_groups(self, need_local_folder=True):
        """Group the ticked nodes per machine: [(transport, names, base, ip)]."""
        by_target = {}
        for transport, _index, name in self.assignments():
            by_target.setdefault(transport.identity, [transport, []])[1].append(name)
        if not by_target:
            self.logger.log("❌ EXIOMnet: tick at least one node in the Node Manager.")
            return None

        local_path = self.folder_path.get()
        window_ip = self.current_ip_var.get().replace("IP: ", "").strip()
        groups = []
        for _identity, (transport, names) in by_target.items():
            if getattr(transport, "kind", "local") != "local":
                ip = transport.public_ip()
                if not ip or ip == "Unknown":
                    self.logger.log("❌ EXIOMnet: could not learn the public IPv4 of "
                                    + transport.describe() + " over ssh. Check the server"
                                    " connection and try again - nothing was changed.")
                    return None
                groups.append((transport, names, None, ip))
                continue
            if need_local_folder and not local_path:
                self.logger.log("❌ EXIOMnet: local nodes need the data folder chosen first.")
                return None
            ip = window_ip
            if ip in ("", "Detecting IP...", "Unknown"):
                ip = Network.get_public_ip()
            if not ip or ip == "Unknown":
                self.logger.log("❌ EXIOMnet: it needs your public IPv4 for the relay settings."
                                " Find it with: curl -4 ifconfig.me")
                return None
            groups.append((transport, names, local_path, ip))
        return groups

    def _exiomnet_name_groups(self):
        """Same grouping, but only (transport, names) - for status and leave."""
        by_target = {}
        for transport, _index, name in self.assignments():
            by_target.setdefault(transport.identity, [transport, []])[1].append(name)
        return [(transport, names) for transport, names in by_target.values()]

    def join_exiomnet(self):
        groups = self._exiomnet_groups()
        if not groups:
            return
        lines = []
        for transport, names, _base, ip in groups:
            where = ("this computer" if getattr(transport, "kind", "local") == "local"
                     else transport.describe())
            lines.append(where + ": " + ", ".join(sorted(names)) + "  (ip " + ip + ")")
        if not messagebox.askyesno(
                "Join EXIOMnet",
                "This installs the EXIOMnet relay (session-router "
                + ExiomNet.VERSION + ") on every selected machine:\n\n"
                + "\n".join(lines) + "\n\n"
                "It downloads the official package, checks its SHA-256, writes one settings"
                " file per node in /etc/xeqm-session-router, opens a UDP port per node"
                " (1190 onwards) and enables a systemd service for each one. Servers are"
                " reached over ssh with the same script.\n\n"
                "Your stake, rewards and uptime checks stay the same, and TURN OFF undoes it."
                "\n\nContinue?"):
            self.logger.log("EXIOMnet: cancelled, nothing was changed.")
            return
        self.ctrl.run_async(self.ctrl.exiomnet_join_groups,
                            self._on_exiomnet_join, groups)

    def _on_exiomnet_join(self, result):
        if result is False:
            self.logger.log("❌ EXIOMnet: not joined everywhere. Read the lines above, fix"
                            " the cause and try again - the setup script is safe to run twice.")

    def show_exiomnet_status(self):
        groups = self._exiomnet_name_groups()
        if not groups:
            self.logger.log("❌ EXIOMnet: tick at least one node in the Node Manager.")
            return
        names = sorted({n for _t, group in groups for n in group})
        self.logger.log("Checking EXIOMnet for: " + ", ".join(names))
        self.ctrl.run_async(self.ctrl.exiomnet_status_groups, None,
                            groups, self.folder_path.get())

    def leave_exiomnet(self):
        groups = self._exiomnet_name_groups()
        if not groups:
            self.logger.log("❌ EXIOMnet: tick the node(s) you want to take off EXIOMnet.")
            return
        lines = []
        for transport, names in groups:
            where = ("this computer" if getattr(transport, "kind", "local") == "local"
                     else transport.describe())
            lines.append(where + ": " + ", ".join(sorted(names)))
        if not messagebox.askyesno(
                "Leave EXIOMnet",
                "Stops and disables the relay service(s):\n\n" + "\n".join(lines) + "\n\n"
                "The service nodes keep running exactly as they were. Continue?"):
            self.logger.log("EXIOMnet: cancelled, the relay stays as it is.")
            return
        self.ctrl.run_async(self.ctrl.exiomnet_leave_groups, None, groups)

    def _oracle_selection(self):
        """Choose exactly one assigned node for the one-seat oracle workflow."""
        wanted = self.assignments()
        if not wanted:
            self.logger.log("❌ EXIOM Oracle: tick at least one node first.")
            return None
        if len(wanted) == 1:
            return wanted[0]
        labels = []
        for transport, _index, name in wanted:
            where = ("this computer" if getattr(transport, "kind", "local") == "local"
                     else transport.describe())
            labels.append(name + "  on  " + where)
        choice = _pick_one(
            self.root, "EXIOM Oracle node",
            "Choose the one node that will use the oracle sidecar:", labels)
        if choice is None:
            self.logger.log("EXIOM Oracle: cancelled, no node picked.")
            return None
        if not 0 <= int(choice) < len(wanted):
            return None
        return wanted[int(choice)]

    def _oracle_action(self, action):
        selected = self._oracle_selection()
        if selected is None:
            return
        transport, _index, name = selected
        where = ("this computer" if getattr(transport, "kind", "local") == "local"
                 else transport.describe())
        if action == "init" and not messagebox.askyesno(
                "EXIOM Oracle INIT",
                "Prepare the sidecar for " + name + " on " + where + ".\n\n"
                "A new committee key is created only if no key exists. "
                "Never run INIT again for an already enrolled seat. Continue?"):
            self.logger.log("EXIOM Oracle INIT: cancelled, nothing was changed.")
            return
        if action == "enroll" and not messagebox.askyesno(
                "EXIOM Oracle ENROLL",
                "Enroll the oracle for " + name + " on " + where + "?\n\n"
                "The node must be registered, staked, active and synced. "
                "This registers the oracle address with the platform; committee admission is separate. "
                "Founder rules: one seat per operator, self-hosted/own VPS, diverse infrastructure; "
                "managed node-as-a-service is not eligible. Continue?"):
            self.logger.log("EXIOM Oracle ENROLL: cancelled, nothing was changed.")
            return
        if action == "stop" and not messagebox.askyesno(
                "EXIOM Oracle STOP",
                "Stop only the EXIOM Oracle sidecar for " + name + "?\n\n"
                "The service node will keep running. Continue?"):
            self.logger.log("EXIOM Oracle STOP: cancelled, the sidecar stays running.")
            return
        if action == "remove" and not messagebox.askyesno(
                "EXIOM Oracle REMOVE",
                "Stop and detach the EXIOM Oracle sidecar for " + name + "?\n\n"
                "The service node and the key/passphrase files stay on disk. "
                "This does not undo platform enrollment or on-chain committee membership. Continue?"):
            self.logger.log("EXIOM Oracle REMOVE: cancelled, nothing was changed.")
            return
        local_base = None
        if getattr(transport, "kind", "local") == "local":
            local_base = self.folder_path.get().strip() or self.working_folder()
        self.ctrl.run_async(
            self.ctrl.oracle_action, None, transport, name, action, local_base)

    def oracle_init(self):
        self._oracle_action("init")

    def oracle_enroll(self):
        self._oracle_action("enroll")

    def oracle_start(self):
        self._oracle_action("start")

    def oracle_status(self):
        self._oracle_action("status")

    def oracle_stop(self):
        self._oracle_action("stop")

    def oracle_remove(self):
        self._oracle_action("remove")

    def hard_restart_docker(self):
        if messagebox.askyesno("Docker", "Emergency restart Docker?"):
            self.logger.log("🔄 Restarting Docker...")

            def _restart_task():
                try:
                    if os.name == "nt":
                        subprocess.run(["taskkill", "/F", "/IM", "Docker Desktop.exe"], capture_output=True)
                        subprocess.run(["taskkill", "/F", "/IM", "com.docker.backend.exe"], capture_output=True)
                        subprocess.run(["taskkill", "/F", "/IM", "dockerd.exe"], capture_output=True)

                        time.sleep(3)

                        docker_path = os.path.join(
                            os.environ.get("ProgramFiles", r"C:\Program Files"),
                            "Docker", "Docker", "Docker Desktop.exe"
                        )
                        if os.path.exists(docker_path):
                            os.startfile(docker_path)
                            self.logger.log("🚀 Docker Desktop restarted successfully.")
                        else:
                            os.startfile("docker-desktop://")
                            self.logger.log("🚀 Docker restart command sent (via protocol).")
                    else:
                        self.logger.log("🔄 Restarting Docker daemon...")
                        restart_cmds = [
                            ["systemctl", "restart", "docker"],
                            ["sudo", "-n", "systemctl", "restart", "docker"],
                            ["service", "docker", "restart"],
                            ["sudo", "-n", "service", "docker", "restart"],
                        ]
                        for cmd in restart_cmds:
                            try:
                                res = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
                                if res.returncode == 0:
                                    self.logger.log("🚀 Docker daemon restarted successfully.")
                                    return
                            except (FileNotFoundError, OSError, subprocess.TimeoutExpired):
                                continue
                        self.logger.log(
                            "❌ Could not restart Docker automatically. "
                            "Run: sudo systemctl restart docker"
                        )
                except Exception as e:
                    self.logger.log(f"❌ Error restarting Docker: {e}")

            threading.Thread(target=_restart_task, daemon=True).start()

    def generate_reg(self):
        if "synced" not in self.net_status_var.get().lower():
            self.logger.log("⚠️ Registration waits: no node is fully synced yet.")
            return

        nodes, over_there = [], []
        for transport, index, name in self.assignments():
            nodes.append((index, transport))
            if getattr(transport, "kind", "local") != "local":
                over_there.append(name + " on " + transport.short)
        if not nodes:
            return
        if over_there:
            self.logger.log(
                "ℹ️ " + ", ".join(over_there) + " — asked over ssh. Each line is named"
                " after its machine; open the wallet there (WALLET button) and paste"
                " that line into it.")
        selected = sorted({index for index, _transport in nodes})

        self.logger.log("⚙️ Generating registration commands for selected nodes...")

        self.ctrl.run_async(
            Network.get_registration_cmd,
            self.on_reg_finished,
            selected,
            self.stake_amount.get(),
            self.wallet_addr.get(),
            nodes
        )

    def on_reg_finished(self, res):
        if not self.running or not self.root.winfo_exists():
            return
        if res is False:
            self.logger.log("❌ Error generating registration commands.")
            return

        try:
            self.out_text.delete("1.0", tk.END)
            if isinstance(res, list):
                for r in res:
                    self.out_text.insert(tk.END, f"{r}\n\n")
            else:
                self.out_text.insert(tk.END, f"{res}\n\n")

            self.logger.log("✅ Registration commands generated successfully.")
        except (tk.TclError, AttributeError) as e:
            self.logger.log(f"❌ Error writing registration commands: {e}")

    def copy_on_click(self, event):
        try:
            line_start = self.out_text.index(f"@{event.x},{event.y} linestart")
            line_end = self.out_text.index(f"@{event.x},{event.y} lineend")
            text = self.out_text.get(line_start, line_end).strip()
            
            if text:
                if ":" in text and text.startswith("SN"):
                    head, rest = text.split(":", 1)
                    if "Error" not in head:
                        text = rest.strip()
                
                if text and not text.startswith("SN") and not text.startswith("Error"):
                    self.root.clipboard_clear()
                    self.root.clipboard_append(text)
                    self.logger.log("📋 Command auto-copied!")
        except (tk.TclError, RuntimeError, AttributeError):
            pass

    def open_wallet(self):
        wanted = self.assignments()
        if not wanted:
            self.logger.log("⚠️ Wallet manager: tick at least one node first.")
            return
        if len(wanted) == 1:
            transport, _index, node_name = wanted[0]
        else:
            labels = [name + "  on  " + (tr.describe() if getattr(tr, "kind", "local") != "local"
                                          else "this computer")
                      for tr, _i, name in wanted]
            choice = _pick_one(self.root, "Open whose wallet?",
                               "Tick shows where each node runs. Pick one:", labels)
            if choice is None:
                self.logger.log("Wallet manager: cancelled, no node picked.")
                return
            transport, _index, node_name = wanted[choice]
        where = ("this computer" if getattr(transport, "kind", "local") == "local"
                 else transport.describe())
        self.logger.log("💰 Opening wallet for " + node_name + " on " + where + "...")
        wallet_modal(node_name, transport=transport, log=self.logger.log)

    def _drain_ui_queue(self):
        if not self.running:
            return
        try:
            while True:
                callback, args = self.ui_queue.get_nowait()
                try:
                    callback(*args)
                except Exception as e:
                    print(f"UI queue callback error: {e}")
        except queue.Empty:
            pass

        if self.running:
            try:
                self.root.after(100, self._drain_ui_queue)
            except tk.TclError:
                pass

    def _safe_update_ui(self, ip, container_status_map, sync_by_target, all_nodes_synced=False):
        """Main thread: color the node blocks and fill every machine's own bar."""
        if not self.running or not self.root.winfo_exists():
            return

        if hasattr(self, 'current_ip_var') and ip and ip != "Detecting IP..." and ip != "Unknown":
            self.current_ip_var.set(f"IP: {ip}")

        if container_status_map is not None:
            self._repaint_cells()
            if self._grow_counts_to_running():
                self.schedule_node_checkboxes()

        best = None
        for block in self.target_blocks:
            data = (sync_by_target or {}).get(str(block["identity"]).lower())
            ticked = any(var.get() for var in block["vars"])
            try:
                if not ticked:
                    block["height_var"].set("Height: —")
                    block["bar"].configure(value=0)
                    continue
                if data is None:
                    continue
                h, t, is_synced = data
                display_target = max(t, h)
                block["height_var"].set("Height: %d / %d%s" % (
                    h, display_target, "  ✅" if is_synced else "  ⏳"))
                if display_target > 0:
                    block["bar"].configure(value=min((h / display_target) * 100.0, 100.0))
                if best is None or (h, 1 if is_synced else 0) > (best[0], 1 if best[2] else 0):
                    best = data
            except tk.TclError:
                continue

        if hasattr(self, 'net_status_var'):
            if best is None:
                self.net_status_var.set("⏸  no nodes ticked")
            else:
                self.net_status_var.set("✅ synced" if all_nodes_synced else "⏳ syncing")
        if hasattr(self, 'net_pill'):
            try:
                if best is None:
                    self.net_pill.configure(text="●  Mainnet  ·  no node answering",
                                            fg=DANGER)
                else:
                    self.net_pill.configure(text="●  Mainnet  ·  connected",
                                            fg=OK_GREEN)
            except tk.TclError:
                pass
        if hasattr(self, 'net_height_var'):
            self.net_height_var.set(
                "Height: %d / %d (best machine)" % (best[0], max(best[1], best[0]))
                if best else "Height: 0 / 0")
        if hasattr(self, 'bar'):
            try:
                self.bar.configure(value=min((best[0] / max(best[1], best[0], 1)) * 100.0, 100.0)
                                   if best else 0)
            except tk.TclError:
                pass

        if hasattr(self, 'reg_btn'):
            if all_nodes_synced:
                self.reg_btn.config(state="normal", bg=OK_GREEN, fg="#03231a")
            else:
                self.reg_btn.config(state="disabled", bg="#22303a", fg=MUTED)

    def _snapshot_ui_state(self):
        try:
            nodes_count_int = 0
            try:
                nodes_count_int = int(self.nodes_count.get())
            except (ValueError, AttributeError):
                nodes_count_int = 0

            assignments = []
            for block in self.target_blocks:
                for index, var in enumerate(block["vars"]):
                    if var.get():
                        assignments.append((block["identity"], index, block["names"][index]))

            self.ui_snapshot_data = {
                "nodes_count_int": nodes_count_int,
                "auto_restart_enabled": self.auto_restart.get(),
                "assignments_snapshot": assignments,
                "targets_snapshot": [(entry.identity, entry) for entry in self.targets],
                "current_ip_display": self.current_ip_var.get().replace("IP: ", "")
            }
        except Exception as e:
            print(f"UI snapshot error: {e}")
        finally:
            self.snapshot_event.set()

    def _rpc_cold(self, label):
        """True while a node that could not answer is being left alone."""
        return self._status_round < self._rpc_backoff.get(str(label), 0)

    def _fetch_node_infos(self, jobs):
        """Ask many nodes at once: jobs is [(label, port), ...] -> {label: info}."""
        out = {}
        if not jobs:
            return out
        try:
            with ThreadPoolExecutor(max_workers=min(8, len(jobs))) as pool:
                answers = list(pool.map(lambda job: Network.get_info(job[1]), jobs))
        except Exception as exc:
            answers = [{"error": str(exc)}] * len(jobs)
        for (label, _port), info in zip(jobs, answers):
            if not isinstance(info, dict):
                info = {"error": str(info)}
            if "error" in info:
                text = str(info.get("error", "")).lower()
                if "timed out" in text or "busy" in text:
                    self._rpc_backoff[label] = (self._status_round
                                                + self.RPC_BACKOFF_ROUNDS)
                else:
                    self._rpc_backoff.pop(label, None)
                continue
            self._rpc_backoff.pop(label, None)
            self._last_infos[label] = info
            out[label] = info
        return out

    def _quiet_running(self, entry):
        """What one computer reports as running, without log spam or exceptions."""
        try:
            return set(DockerManager.list_running_containers(entry, quiet=True))
        except Exception:
            return set()

    def _fetch_running_by_target(self, entries):
        """What each computer is running, asked side by side."""
        out = {}
        warm, fresh = [], []
        for entry in entries:
            (warm if entry.identity in self._warmed_hosts else fresh).append(entry)
        for entry in fresh:
            self._warmed_hosts.add(entry.identity)
            out[entry.identity] = self._quiet_running(entry)
        if warm:
            try:
                with ThreadPoolExecutor(max_workers=min(8, len(warm))) as pool:
                    answers = list(pool.map(self._quiet_running, warm))
            except Exception:
                answers = [set() for _ in warm]
            for entry, names in zip(warm, answers):
                out[entry.identity] = names
        return out

    def status_updater(self):
        last_watchdog_trigger = 0.0

        while self.running:
            try:
                if not self.running:
                    break

                self.snapshot_event.clear()
                self.ui_queue.put((self._snapshot_ui_state, ()))
                if not self.snapshot_event.wait(timeout=2.0):
                    time.sleep(5)          # do not spin when the UI queue is busy
                    continue

                snapshot = dict(self.ui_snapshot_data)
                nodes_count_int = snapshot.get("nodes_count_int", 0)
                auto_restart_enabled = snapshot.get("auto_restart_enabled", False)
                assignments = snapshot.get("assignments_snapshot", [])
                current_ip_display = snapshot.get("current_ip_display", "")

                targets_in_order = [entry for _identity, entry
                                    in snapshot.get("targets_snapshot", [])]
                targets_by_identity = {}
                for entry in targets_in_order:
                    targets_by_identity[str(entry.identity).strip().lower()] = entry
                local_entry = targets_by_identity.get(
                    str(target_store.LOCAL_NAME).strip().lower())
                local_docker_missing = (
                    local_entry is not None and shutil.which("docker") is None
                )
                slot_of_target = {entry.identity: index
                                  for index, entry in enumerate(targets_in_order)}

                def entry_for(identity):
                    return targets_by_identity.get(str(identity).strip().lower())

                wanted_entries = []
                for identity, _index, _name in assignments:
                    transport = entry_for(identity)
                    if transport is not None and transport not in wanted_entries:
                        wanted_entries.append(transport)
                if local_entry is not None and local_entry not in wanted_entries:
                    wanted_entries.append(local_entry)
                running_by_target = self._fetch_running_by_target(wanted_entries)

                self._running_by_target = running_by_target
                self._running_cache = (set(running_by_target.get(local_entry.identity, ()))
                                       if local_entry else set())

                container_status_map = {}
                for identity, index, name in assignments:
                    transport = entry_for(identity)
                    container_status_map[(identity, index)] = bool(
                        transport is not None and
                        name in running_by_target.get(transport.identity, ()))

                current_time = time.time()
                is_currently_deploying = getattr(self, 'is_deploying', False)

                # 3. AUTO-WATCHDOG LOGIC
                if auto_restart_enabled and not is_currently_deploying and (current_time - last_watchdog_trigger > 30):
                    dead = []
                    for identity, _index, name in assignments:
                        transport = entry_for(identity)
                        if transport is None:
                            continue
                        if (getattr(transport, "kind", "local") == "local"
                                and local_docker_missing):
                            continue        # installing Docker is not a node restart
                        if name not in running_by_target.get(transport.identity, ()):
                            dead.append((transport, name))

                    if dead:
                        last_watchdog_trigger = current_time
                        self.ui_queue.put((self.revive_dead_nodes, (dead,)))

                all_nodes_synced = bool(assignments)
                sync_by_target = {}
                tunnel_ports = {}
                for identity, index, _name in assignments:
                    transport = entry_for(identity)
                    if (transport is not None
                            and getattr(transport, "kind", "local") != "local"):
                        tunnel_ports.setdefault(str(identity).lower(),
                                                []).append(9231 + index * 10)

                jobs = []
                for identity, index, name in assignments:
                    target = entry_for(identity)
                    if target is None:
                        continue
                    rpc_of_this = 9231 + (index * 10)
                    if name not in running_by_target.get(target.identity, ()):
                        continue        # nothing to ask: the box is gray anyway
                    remote = getattr(target, "kind", "local") != "local"
                    label = name if not remote else name + " · " + target.short
                    if self._rpc_cold(label):
                        continue        # quiet for a round, keeps its last height
                    if remote:
                        slot = slot_of_target.get(target.identity, index)
                        remote_ports = tunnel_ports.get(str(identity).lower(),
                                                        [rpc_of_this])
                        if (not target.tunnel_alive()
                                or any(target.forwarded(port) is None
                                       for port in remote_ports)):
                            target.open_tunnel(remote_ports, slot=slot)
                        rpc_port = target.status_rpc_port(rpc_of_this, slot=slot)
                        if not rpc_port or not target.tunnel_alive():
                            continue    # the round below says what is wrong
                    else:
                        rpc_port = rpc_of_this
                    jobs.append((label, rpc_port))
                answers = self._fetch_node_infos(jobs)

                for identity, index, name in assignments:
                    target = entry_for(identity)
                    if target is None:
                        all_nodes_synced = False
                        continue
                    remote = getattr(target, "kind", "local") != "local"
                    label = name if not remote else name + " · " + target.short
                    slot = slot_of_target.get(target.identity, index)
                    rpc_of_this = 9231 + (index * 10)

                    if name not in running_by_target.get(target.identity, ()):
                        all_nodes_synced = False
                        if (getattr(target, "kind", "local") == "local"
                                and local_docker_missing):
                            status_str = "Docker is not installed on this computer."
                        else:
                            status_str = "Container is not running."
                        if self.last_status_cache.get(label) != status_str:
                            self.last_status_cache[label] = status_str
                            self.logger.log(f"⚠️ [DIAGNOSTICS] {label}: {status_str}")
                        continue

                    if remote:
                        remote_ports = tunnel_ports.get(str(identity).lower(),
                                                        [rpc_of_this])
                        if (not target.tunnel_alive()
                                or any(target.forwarded(port) is None
                                       for port in remote_ports)):
                            target.open_tunnel(remote_ports, slot=slot)
                        rpc_port = target.status_rpc_port(rpc_of_this, slot=slot)
                        if not rpc_port:
                            all_nodes_synced = False
                            status_str = "Cannot reach this server over ssh."
                            if self.last_status_cache.get(label) != status_str:
                                self.last_status_cache[label] = status_str
                                self.logger.log("⛔ [DIAGNOSTICS] " + label + ": "
                                                + target.describe()
                                                + " — check the address, port and key.")
                            continue
                    else:
                        rpc_port = rpc_of_this

                    if not remote or target.tunnel_alive():
                        if self._rpc_cold(label):
                            info = self._last_infos.get(label)
                            if not isinstance(info, dict):
                                all_nodes_synced = False
                                continue
                        else:
                            info = answers.get(label)
                            if not isinstance(info, dict):
                                # Asked, but nothing came back this round.
                                all_nodes_synced = False
                                continue

                        if not isinstance(info, dict) or "error" in info:
                            err_msg = str(info.get("error", "No response") if isinstance(info, dict) else info)
                            
                            if "timed out" in err_msg.lower() or "busy" in err_msg.lower():
                                status_str = "Syncing blocks (Node busy writing DB...)"
                                log_prefix = "⏳"
                            else:
                                status_str = f"Waiting for RPC... Status: {err_msg}"
                                log_prefix = "🔍"

                            if self.last_status_cache.get(label) != status_str:
                                self.last_status_cache[label] = status_str
                                self.logger.log(f"{log_prefix} [DIAGNOSTICS] {label} (RPC Port {rpc_port}): {status_str}")
                                
                            all_nodes_synced = False
                            continue

                        try:
                            h = int(info.get("height", 0))
                            t = int(info.get("target_height", 0))
                            outgoing = int(info.get("outgoing_connections_count", 0))
                            incoming = int(info.get("incoming_connections_count", 0))
                        except (ValueError, TypeError):
                            h, t, outgoing, incoming = 0, 0, 0, 0

                        total_peers = outgoing + incoming
                        target_display = max(t, h)

                        is_synced = (h > 0 and h >= target_display)

                        if h > 0:
                            prev = sync_by_target.get(str(target.identity).lower())
                            if prev is None or h >= prev[0]:
                                sync_by_target[str(target.identity).lower()] = \
                                    (h, target_display, is_synced)

                        if h == 0:
                            all_nodes_synced = False
                            status_str = "Initializing blockchain data..."
                        elif not is_synced:
                            all_nodes_synced = False
                            left = target_display - h
                            status_str = f"Syncing blocks... ({h}/{target_display}) - {left} blocks left."
                        elif total_peers == 0:
                            all_nodes_synced = False
                            status_str = f"Blocks synced ({h}/{target_display}), searching for peers..."
                        else:
                            status_str = f"Fully Synced ({h}/{target_display}) | Active Peers: {total_peers}"

                        if self.last_status_cache.get(label) != status_str:
                            self.last_status_cache[label] = status_str
                            prefix = "✅" if is_synced and total_peers > 0 else ("⚠️" if is_synced else "🔍")
                            self.logger.log(f"{prefix} [DIAGNOSTICS] {label}: {status_str}")

                self._status_round += 1
                if self.running:
                    self.ui_queue.put(
                        (
                            self._safe_update_ui,
                            (current_ip_display, container_status_map, sync_by_target, all_nodes_synced)
                        )
                    )

            except Exception as e:
                import traceback
                print(f"⚠️ Status updater error: {e}")
                traceback.print_exc()

            time.sleep(5)     

    def on_closing(self):
        if messagebox.askokcancel("Quit", "Do you really want to exit?"):
            self.running = False
            
            if hasattr(self, 'ip_watchdog'):
                self.ip_watchdog.stop()

            if hasattr(self, 'ctrl'):
                self.ctrl.shutdown()

            self.root.destroy()    

if __name__ == "__main__":
    import traceback

    temp_root = tk.Tk()
    temp_root.withdraw()

    docker_installed = shutil.which("docker") is not None
    docker_running = False
    if docker_installed:
        try:
            info_res = subprocess.run(
                ["docker", "info"],
                capture_output=True,
                text=True,
                timeout=8
            )
            docker_running = info_res.returncode == 0
        except (subprocess.TimeoutExpired, OSError):
            docker_running = False

    if not docker_running:
        response = messagebox.askyesno(
            "Docker Daemon Error",
            "Docker is not running. Would you like to try starting it automatically?\n\n"
            "(If you click No, the application will still launch, but nodes might stay offline).",
            parent=temp_root
        )
        if response:
            if not docker_installed:
                messagebox.showwarning(
                    "Docker Not Installed",
                    "The Docker CLI is not installed. Install Docker and start the daemon.",
                    parent=temp_root
                )
            elif os.name == "nt":
                try:
                    subprocess.Popen(
                        "start docker-desktop://",
                        shell=True,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)
                    )
                    prog_files = os.environ.get("ProgramFiles", "C:\\Program Files")
                    direct_path = os.path.join(
                        prog_files, "Docker", "Docker", "Docker Desktop.exe"
                    )

                    if os.path.exists(direct_path):
                        os.startfile(direct_path)
                    else:
                        subprocess.Popen(
                            'cmd /c start "" "docker"',
                            shell=True,
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)
                        )
                    time.sleep(3)
                except Exception:
                    pass
            else:
                started = False
                for cmd in (
                    ["systemctl", "start", "docker"],
                    ["sudo", "-n", "systemctl", "start", "docker"],
                    ["service", "docker", "start"],
                    ["sudo", "-n", "service", "docker", "start"],
                ):
                    try:
                        res = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
                        if res.returncode == 0:
                            started = True
                            break
                    except (FileNotFoundError, OSError, subprocess.TimeoutExpired):
                        continue

                if not started:
                    messagebox.showwarning(
                        "Docker Start Failed",
                        "Could not start Docker automatically.\nRun: sudo systemctl start docker",
                        parent=temp_root
                    )
                time.sleep(2)

    temp_root.update_idletasks()
    temp_root.destroy()

    try:
        root = tk.Tk()
        app = App(root)
        root.protocol("WM_DELETE_WINDOW", app.on_closing)
        root.mainloop()
    except Exception as e:
        print("\n❌ CRITICAL LAUNCH ERROR:")
        traceback.print_exc()
