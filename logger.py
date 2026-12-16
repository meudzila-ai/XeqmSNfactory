import threading
import tkinter as tk
from datetime import datetime

class Logger:
    def __init__(self, widget=None, root=None, ui_queue=None, max_lines=500):
        self.widget = widget
        self.root = root
        self.ui_queue = ui_queue
        self.max_lines = max_lines

    def _append(self, msg):
        if not self.widget:
            return
        try:
            self.widget.insert("end", msg)
            lines = int(self.widget.index('end-1c').split('.')[0])
            if lines > self.max_lines:
                self.widget.delete("1.0", f"{lines - self.max_lines + 1}.0")
            self.widget.see("end")
        except (tk.TclError, AttributeError, RuntimeError) as e:
            print(f"Logger GUI write warning ({e}): {msg.strip()}")

    def log(self, message):
        ts = datetime.now().strftime("%H:%M:%S")
        msg = f"[{ts}] {message}\n"

        if not self.widget:
            print(msg.strip())
            return

        if threading.current_thread() is threading.main_thread():
            self._append(msg)
        elif self.ui_queue is not None:
            self.ui_queue.put((self._append, (msg,)))
        elif self.root is not None:
            self.root.after(0, self._append, msg)
        else:
            print(msg.strip())
