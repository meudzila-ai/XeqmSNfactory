import subprocess
import tkinter as tk
import os
import sys
import shutil
import shlex
import tempfile
import time  
import re    
from tkinter import messagebox
from utils import (BG_COLOR, ACCENT_COLOR, TEXT_COLOR, MUTED, SOFT, FIELD_BG,
                   FONT_TITLE, FONT_BODY, FONT_SMALL, FONT_LOG,
                   add_right_click, apply_icon, button as make_button,
                   field as make_field, toggle as make_toggle)

_NEW_CONSOLE = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)   # Windows only


def _safe_title(title):
    """A window title cmd.exe can swallow: no quotes and no cmd metacharacters."""
    text = str(title or "")
    for character in ('"', "'", "&", "|", "<", ">", "^", "%", "\n", "\r"):
        text = text.replace(character, " ")
    return " ".join(text.split())[:60] or "Wallet CLI"


def _wallet_script(title, argv):
    """The little .bat that titles its window and runs the wallet CLI."""
    safe = "".join(ch if (ch.isalnum() or ch in "-_") else "_" for ch in str(title))[:40]
    path = os.path.join(tempfile.gettempdir(), "xeqm_wallet_" + (safe or "cli") + ".bat")
    parts = []
    for part in argv:
        text = str(part)
        parts.append('"' + text + '"' if any(ch in text for ch in " &|<>^") else text)
    body = ("@echo off\r\n"
            "title " + _safe_title(title) + "\r\n"
            + " ".join(parts) + "\r\n")
    with open(path, "w", encoding="utf-8", newline="") as handle:
        handle.write(body)
    return path


def _build_terminal_command(title, argv):
    """Builds a command that opens argv in a real terminal on Windows or Linux."""
    if os.name == "nt":
        try:
            return ["cmd.exe", "/c", _wallet_script(title, argv)]
        except OSError:
            return [str(part) for part in argv]

    # Some Linux -e terminals treat one joined string as an executable name.
    # Run those through /bin/sh -c with a safely quoted command instead.
    command = shlex.join(argv)
    candidates = [
        ("gnome-terminal", ["gnome-terminal", "--", *argv]),
        ("konsole", ["konsole", "-e", "/bin/sh", "-c", command]),
        ("xfce4-terminal", ["xfce4-terminal", "--command", command]),
        ("xterm", ["xterm", "-e", "/bin/sh", "-c", command]),
        ("x-terminal-emulator", ["x-terminal-emulator", "-e", "/bin/sh", "-c", command]),
    ]
    for name, cmd in candidates:
        path = shutil.which(name)
        if path:
            return [path, *cmd[1:]]

    return None


def _terminal_flags():
    """On Windows the wallet CLI gets its own console window, like `start` gave."""
    return _NEW_CONSOLE if os.name == "nt" else 0


WALLET_PROCESS = "xeqm-wallet"

_SESSION_SCAN = (
    'for d in /proc/[0-9]*; do c=$(cat "$d/comm" 2>/dev/null); '
    'case "$c" in *wallet*) l=$(tr \'\\0\' \' \' < "$d/cmdline" 2>/dev/null); '
    'printf \'%s|%s\\n\' "${d#/proc/}" "$l";; esac; done'
)

_STOP_SCRIPT = (
    'kill {pid} 2>/dev/null; sleep 0.5; sleep 0.5; sleep 0.5; sleep 0.5; sleep 0.5; '
    'FORCED=""; '
    'if [ -d /proc/{pid} ]; then kill -9 {pid} 2>/dev/null; sleep 1; FORCED=1; fi; '
    'if [ -d /proc/{pid} ]; then echo STILL; '
    'elif [ -n "$FORCED" ]; then echo FORCED; else echo CLOSED; fi'
)


def wallet_sessions(transport, node):
    """The wallet programs running inside a container: [{pid, command}]."""
    try:
        res = transport.docker(["exec", node, "sh", "-c", _SESSION_SCAN], timeout=20)
    except (subprocess.SubprocessError, OSError):
        return []
    text = (getattr(res, "stdout", "") or "").decode("utf-8", "replace") \
        if isinstance(getattr(res, "stdout", ""), bytes) \
        else str(getattr(res, "stdout", "") or "")
    sessions = []
    for line in text.splitlines():
        pid, _sep, command = line.partition("|")
        if pid.strip().isdigit():
            sessions.append({"pid": pid.strip(), "command": command.strip()})
    return sessions


def _holds(command, wallet_name):
    """True when a wallet command line points at this wallet file."""
    tokens = str(command).split()
    return ("/data/" + str(wallet_name)) in tokens


def stop_wallet_session(transport, node, pid):
    """Close one wallet program: 'CLOSED', 'FORCED', 'STILL' or '' when we could not ask."""
    try:
        res = transport.docker(["exec", node, "sh", "-c",
                                _STOP_SCRIPT.format(pid=int(pid))], timeout=30)
    except (subprocess.SubprocessError, OSError):
        return ""
    text = getattr(res, "stdout", "")
    if isinstance(text, bytes):
        text = text.decode("utf-8", "replace")
    text = str(text)
    for state in ("STILL", "FORCED", "CLOSED"):
        if state in text:
            return state
    return ""


def move_wallet_cache(transport, node, wallet_name):
    """Put the wallet cache file aside instead of deleting it."""
    stamp = time.strftime("%Y%m%d-%H%M%S")
    script = ('F="/data/' + wallet_name + '"; '
              'if [ -f "$F" ]; then B="$F.cache-' + stamp + '"; mv "$F" "$B"; '
              'echo "MOVED $B"; else echo NONE; fi')
    try:
        res = transport.docker(["exec", node, "sh", "-c", script], timeout=20)
    except (subprocess.SubprocessError, OSError):
        return None
    text = getattr(res, "stdout", "")
    if isinstance(text, bytes):
        text = text.decode("utf-8", "replace")
    text = str(text).strip()
    return text.split("MOVED")[-1].strip() if "MOVED" in text else None


def wallet_files(transport, node, wallet_name):
    """Which of the two wallet files are there: ('keys', 'cache') as a set."""
    script = ('D="/data/' + wallet_name + '"; '
              'if [ -f "$D.keys" ]; then echo KEYS; fi; '
              'if [ -f "$D" ]; then echo CACHE; fi')
    try:
        res = transport.docker(["exec", node, "sh", "-c", script], timeout=20)
    except (subprocess.SubprocessError, OSError):
        return None
    text = getattr(res, "stdout", "")
    if isinstance(text, bytes):
        text = text.decode("utf-8", "replace")
    return {word.lower() for word in str(text).split() if word in ("KEYS", "CACHE")}


def restore_moved_cache(transport, node, wallet_name):
    """Put back a cache this app moved aside, when the wallet has no cache now."""
    script = ('D="/data/' + wallet_name + '"; '
              'if [ -e "$D" ]; then echo THERE; else '
              'newest=$(ls -1 "$D".cache-* 2>/dev/null | tail -1); '
              'if [ -n "$newest" ]; then mv "$newest" "$D" && echo "RESTORED $newest"; '
              'else echo NONE; fi; fi')
    try:
        res = transport.docker(["exec", node, "sh", "-c", script], timeout=20)
    except (subprocess.SubprocessError, OSError):
        return None
    text = getattr(res, "stdout", "")
    if isinstance(text, bytes):
        text = text.decode("utf-8", "replace")
    text = str(text)
    return text.strip().split("RESTORED")[-1].strip() if "RESTORED" in text else None


def prepare_wallet_slot(transport, node, wallet_name, log=None, wipe_cache=False):
    """Free this wallet file before a new window opens it."""
    say = log or (lambda message: None)
    sessions = wallet_sessions(transport, node)
    holders = [item for item in sessions if _holds(item["command"], wallet_name)]
    others = [item for item in sessions if item not in holders]

    for item in holders:
        say("🧹 " + str(node) + ": closing the wallet window that still holds '"
            + str(wallet_name) + "' (pid " + item["pid"] + ")")
        state = stop_wallet_session(transport, node, item["pid"])
        if state in ("CLOSED", "FORCED"):
            say("✅ '" + str(wallet_name) + "' is free now (pid " + item["pid"]
                + (" closed by force)" if state == "FORCED" else " closed)"))
        else:
            say("⚠️ " + ("pid " + item["pid"] + " is still running. Close that wallet"
                         " window yourself and try again - the file stays locked while"
                         " it runs." if state == "STILL"
                         else "could not reach " + str(node) + " to close pid "
                         + item["pid"] + "."))
            return False

    if others:
        say("ℹ️ " + str(node) + " also has "
            + ", ".join("pid " + item["pid"] for item in others)
            + " running another wallet. Those are separate files and do not block this one.")

    if wipe_cache:
        moved = move_wallet_cache(transport, node, wallet_name)
        if moved:
            say("🧹 Moved the wallet cache to " + moved + " (nothing deleted)."
                " The wallet reads the chain again from its key file, so the first"
                " balance may take a minute. Move that file back to /data/"
                + str(wallet_name) + " to undo it.")
    return True


def wallet_modal(target_node="sn01", transport=None, log=None):
    """Main UI for the XEQM Wallet Manager."""
    if transport is None:
        from ssh_transport import LocalTransport
        transport = LocalTransport()
    host_label = getattr(transport, "name", "LOCAL")
    try:
        node_idx = int(target_node.replace("sn", "")) - 1
    except ValueError:
        node_idx = 0
        
    rpc_port = 9231 + (node_idx * 10)
    
    w = tk.Toplevel()
    w.title("XEQM WALLET MANAGER - " + str(host_label))
    w.transient(w.master)
    
    try:
        apply_icon(w)
    except Exception as e:
        print(f"Icon loading warning: {e}")
        
    w.configure(bg=BG_COLOR)
    w.geometry("420x500")
    w.resizable(False, False)

    mode = tk.StringVar(value="open")

    # Header
    tk.Label(w, text="WALLET GATEWAY", bg=BG_COLOR, fg=ACCENT_COLOR,
             font=FONT_TITLE, pady=18).pack()
    tk.Label(w, text="Node " + target_node + " on " + str(host_label),
             bg=BG_COLOR, fg=MUTED, font=FONT_SMALL).pack(pady=(0, 5))

    # Mode Selection
    m_frame = tk.Frame(w, bg=BG_COLOR)
    m_frame.pack(pady=10)
    
    rb_style = {
        "bg": BG_COLOR, "fg": TEXT_COLOR, "activebackground": BG_COLOR,
        "activeforeground": ACCENT_COLOR, "selectcolor": FIELD_BG,
        "font": FONT_BODY, "cursor": "hand2", "highlightthickness": 0,
    }
    
    tk.Radiobutton(m_frame, text="OPEN EXISTING", variable=mode, value="open", **rb_style).pack(side="left", padx=15)
    tk.Radiobutton(m_frame, text="CREATE NEW", variable=mode, value="create", **rb_style).pack(side="left", padx=15)

    # Input field
    tk.Label(w, text="WALLET FILENAME", bg=BG_COLOR, fg=MUTED,
             font=FONT_SMALL).pack(pady=(20, 0))

    name_ent = make_field(w, width=30, font=FONT_LOG, justify="center")
    name_ent.insert(0, "main_wallet")
    name_ent.pack(pady=10, ipady=8)
    
    add_right_click(name_ent)

    clear_cache = tk.BooleanVar(value=False)
    cache_row = tk.Frame(w, bg=BG_COLOR)
    cache_row.pack(pady=(6, 0))
    chk_cache = make_toggle(cache_row, variable=clear_cache, parent_bg=BG_COLOR)
    chk_cache.pack(side="left", padx=(0, 8))
    tk.Label(cache_row, text="Clear the wallet cache first", bg=BG_COLOR,
             fg=MUTED, font=FONT_SMALL).pack(side="left")

    def self_say(message):
        """One line in the app console: what this window did, and why."""
        try:
            (log or (lambda text: None))(message)
        except Exception:
            pass                      # a console that went away must not stop a wallet

    def launch():
        wallet_name = name_ent.get().strip()
        if not wallet_name:
            messagebox.showerror("Error", "Wallet file name cannot be empty.", parent=w)
            return

        if not re.match(r"^[a-zA-Z0-9_\-]+$", wallet_name):
            messagebox.showerror(
                "Security Error", 
                "Invalid characters in wallet name.\nUse only letters, numbers, hyphens, and underscores.", 
                parent=w
            )
            return

        w.config(cursor="watch")
        launch_btn.config(state="disabled")
        w.update_idletasks()

        selected_mode = mode.get()

        try:
            probe = transport.docker(
                ["inspect", "-f", "{{.State.Running}}", target_node], timeout=8)
        except (subprocess.SubprocessError, OSError):
            probe = None
        if probe is not None and probe.returncode != 0:
            probe_text = ((getattr(probe, "stderr", "") or "")
                          + (getattr(probe, "stdout", "") or "")).lower()
            if "no such" in probe_text:
                w.config(cursor="")
                launch_btn.config(state="normal")
                messagebox.showerror(
                    "Node Not Deployed",
                    str(target_node) + " is not set up on " + str(host_label) + " yet.\n\n"
                    "The wallet lives inside the node container, so close this window,"
                    " tick " + str(target_node) + " in its block and press DEPLOY first."
                    "\n\n(To deploy a node you do not even need a data folder: servers"
                    " keep their data on the server itself.)",
                    parent=w)
                return

        if selected_mode == "open":
            present = wallet_files(transport, target_node, wallet_name)
            if present is None:
                w.config(cursor="")
                launch_btn.config(state="normal")
                messagebox.showerror(
                    "Docker Error",
                    f"Could not check the wallet file inside {target_node}"
                    f" on {host_label}.",
                    parent=w
                )
                return

            if not present:
                back = restore_moved_cache(transport, target_node, wallet_name)
                if back:
                    self_say("🔄 " + str(target_node) + ": the wallet cache was missing,"
                             " but a copy this app had set aside was found - put back"
                             " (" + back + ").")
                    present = {"keys"}

            if not present:
                w.config(cursor="")
                launch_btn.config(state="normal")
                
                create_new = messagebox.askyesno(
                    "Wallet Not Found", 
                    f"Wallet '{wallet_name}' does not exist on {host_label}!\n\nWould you like to CREATE a new wallet with this name?",
                    parent=w
                )
                if create_new:
                    selected_mode = "create"
                    mode.set("create")
                    w.config(cursor="watch")
                    launch_btn.config(state="disabled")
                    w.update_idletasks()
                else:
                    return

            elif present == {"keys"}:
                self_say("ℹ️ " + str(target_node) + ": only the key file is there, so the"
                         " wallet reads the chain again - the first balance may take"
                         " a minute.")

        # --- 3. CONFIGURE LAUNCH COMMANDS ---
        action = "--wallet-file" if selected_mode == "open" else "--generate-new-wallet"
        wallet_path = f"/data/{wallet_name}"
        daemon_addr = f"127.0.0.1:{rpc_port}"

        if not prepare_wallet_slot(transport, target_node, wallet_name,
                                   log=self_say,
                                   wipe_cache=bool(clear_cache.get())):
            w.config(cursor="")
            launch_btn.config(state="normal")
            return

        action = "--wallet-file" if selected_mode == "open" else "--generate-new-wallet"
        wallet_path = f"/data/{wallet_name}"
        daemon_addr = f"127.0.0.1:{rpc_port}"

        wallet_args = [
            "/usr/local/bin/xeqm-wallet",
            action, wallet_path,
            "--daemon-address", daemon_addr
        ]
        if selected_mode == "create":
            wallet_args.append("--use-english-language-names")

        exec_argv = transport.host_command(
            ["docker", "exec", "-it", target_node, *wallet_args], tty=True)
        if os.name == "nt":
            # Use a new console directly.  This keeps SSH/Docker as an argv list
            # instead of reparsing the command through a generated batch file.
            full_cmd = exec_argv
        else:
            full_cmd = _build_terminal_command(target_node + " Wallet CLI", exec_argv)
        if full_cmd is None:
            w.config(cursor="")
            launch_btn.config(state="normal")
            messagebox.showerror(
                "Terminal Not Found",
                "No terminal emulator was found. Install xterm, gnome-terminal, "
                "konsole, or xfce4-terminal, or run the wallet CLI from a terminal.",
                parent=w
            )
            return

        try:
            subprocess.Popen(full_cmd, creationflags=_terminal_flags())
            w.destroy()
        except Exception as e:
            w.config(cursor="")
            launch_btn.config(state="normal")
            messagebox.showerror("Error", f"Terminal execution failed: {str(e)}", parent=w)

    launch_btn = make_button(
        w,
        text="LAUNCH WALLET CLI",
        command=launch,
        kind="primary",
        width=22,
        pady=9,
    )
    launch_btn.pack(pady=15)

    warning_text = "WARNING: If creating a new wallet, do not forget to\nwrite down your 25-word Mnemonic Seed."
    tk.Label(w, text=warning_text, bg=BG_COLOR, fg="#e74c3c",
             font=FONT_SMALL, justify="center").pack(side="bottom", pady=20)
