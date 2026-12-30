import base64
import os
import struct
import sys
import tkinter as tk
import tkinter.font as tkfont
import zlib

# --- GLOBAL STYLE VARIABLES ---
BG_COLOR = "#0b161a"      
ACCENT_COLOR = "#00d1ff"  
TEXT_COLOR = "#ffffff"    
SECONDARY_BG = "#16262c"  

# --- THE XEQM ICON ---

_XEQM_ICON_PNG = (
    "iVBORw0KGgoAAAANSUhEUgAAACAAAAAgCAYAAABzenr0AAAAyUlEQVR42uXXwQ2AIAwF"
    "UCbwalzC3dzTixNhMMGI0EJLoRhNepP+F0FEY4a4Dmt9TfPStO4sCNASEeRgAGnEum9R"
    "/yA/0gkhXPC7QEALBAS4slIASUQq3BcKkEK4MVB4FlCL8PdXAbiI1JhnMAlARZDuLQWU"
    "NqY+LRIgF8CaKioACuIuVhagBFHchwvAEKQenwWoToHqIlR9DVU3ItWtWOpjxAJIfI7R"
    "KetxIMF6ND+SZd+cHodSrGeXYzm6gfX8MUkixvo1+/N1Ai1zthaev0DMAAAAAElFTkSu"
    "QmCC"
)


def find_icon_file(name="xeqm.ico"):
    """The icon file, wherever this is running from."""
    places = []
    if getattr(sys, "frozen", False):
        places.append(getattr(sys, "_MEIPASS", ""))
        places.append(os.path.dirname(sys.executable))
    places.append(os.path.dirname(os.path.abspath(__file__)))
    places.append(os.getcwd())
    for folder in places:
        if not folder:
            continue
        for file_name in (name, "xeqm.ico", "xeqm.png"):
            path = os.path.join(folder, file_name)
            if os.path.exists(path):
                return path
    return ""


def _photo_from_ico(path):
    """The biggest PNG hidden inside a .ico file, as a Tk image."""
    try:
        with open(path, "rb") as handle:
            blob = handle.read()
        if len(blob) < 6 or struct.unpack("<HH", blob[:4])[1] != 1:
            return None
        count = struct.unpack("<H", blob[4:6])[0]
        best = None
        for index in range(count):
            entry = blob[6 + index * 16: 6 + (index + 1) * 16]
            if len(entry) < 16:
                break
            size, offset = struct.unpack("<II", entry[8:16])
            payload = blob[offset:offset + size]
            if payload[:8] == b"\x89PNG\r\n\x1a\n" and (best is None
                                                        or len(payload) > len(best)):
                best = payload
        if best is None:
            return None
        return tk.PhotoImage(data=base64.b64encode(best).decode("ascii"))
    except (OSError, ValueError, struct.error, tk.TclError):
        return None


def apply_icon(window, default=False):
    """Give this window the XEQM icon, and make it stick."""
    try:
        path = find_icon_file()
        image = None
        if path and path.lower().endswith(".ico"):
            image = _photo_from_ico(path)
        elif path and path.lower().endswith(".png"):
            try:
                image = tk.PhotoImage(file=path)
            except tk.TclError:
                image = None
        if image is None:
            image = tk.PhotoImage(data=_XEQM_ICON_PNG)
        window._xeqm_icon_image = image
        window.iconphoto(bool(default), image)
        if path and os.name == "nt" and path.lower().endswith(".ico"):
            try:
                if default:
                    window.iconbitmap(default=path)
                window.iconbitmap(path)
            except tk.TclError:
                pass        # the photo above has already done the job
        return True
    except tk.TclError:
        return False


CARD_BG = "#101c22"
CARD_EDGE = "#233239"
FIELD_BG = "#0b1418"
FIELD_EDGE = "#2c4048"
MUTED = "#8ba0a8"
SOFT = "#cfe1e6"
BTN_BG = "#17272e"
BTN_EDGE = "#314853"
BTN_HOVER = "#1f343d"
ON_PRIMARY = "#04222b"
DANGER = "#d64541"
DANGER_HOVER = "#e25651"
OK_GREEN = "#2ecc71"

FONT_TITLE = ("Segoe UI", 10, "bold")
FONT_HEAD = ("Segoe UI", 9, "bold")
FONT_BODY = ("Segoe UI", 9)
FONT_SMALL = ("Segoe UI", 8)
FONT_MONO = ("Consolas", 8)
FONT_LOG = ("Consolas", 9)


def tint(base, colour, weight=0.16):
    """A colour washed into a background: a machine's identity as a soft"""
    try:
        base_rgb = (int(base[1:3], 16), int(base[3:5], 16), int(base[5:7], 16))
        tint_rgb = (int(colour[1:3], 16), int(colour[3:5], 16), int(colour[5:7], 16))
    except (ValueError, IndexError):
        return base
    mixed = tuple(int(round(b + (t - b) * weight)) for b, t in zip(base_rgb, tint_rgb))
    return "#%02x%02x%02x" % mixed


_image_cache = {}
_ROUND_DEBUG = bool(os.environ.get("XEQM_ROUND_DEBUG"))


def _rgb(colour):
    """#rrggbb as a tuple; anything unreadable becomes black, never a crash."""
    try:
        return (int(colour[1:3], 16), int(colour[3:5], 16), int(colour[5:7], 16))
    except (TypeError, ValueError, IndexError):
        return (0, 0, 0)


def _blend(one, other, weight):
    return tuple(int(round(a + (b - a) * weight)) for a, b in zip(one, other))


def _rounded_pixels(width, height, radius, fill, outside, edge=None, edge_px=1):
    """Raw RGB bytes of a rounded rectangle whose corners fade into the colour"""
    fill_rgb = _rgb(fill)
    back_rgb = _rgb(outside)
    line_rgb = _rgb(edge) if edge else None
    half_w, half_h = width / 2.0, height / 2.0
    r = max(0.0, min(float(radius), half_w, half_h))
    pixels = bytearray(width * height * 3)
    index = 0
    for y in range(height):
        for x in range(width):
            if r <= 0:
                inside = 1.0
                depth = max(x, y, width - 1 - x, height - 1 - y)
                edge_dist = min(x, y, width - 1 - x, height - 1 - y)
                is_edge = line_rgb is not None and edge_dist < edge_px
            else:
                dx = max(abs(x + 0.5 - half_w) - (half_w - r), 0.0)
                dy = max(abs(y + 0.5 - half_h) - (half_h - r), 0.0)
                distance = (dx * dx + dy * dy) ** 0.5 - r
                inside = max(0.0, min(1.0, 0.5 - distance))
                depth = distance
                is_edge = False
            colour = fill_rgb
            if r <= 0:
                if is_edge:
                    colour = line_rgb
            elif line_rgb is not None and depth > -max(1.5, edge_px + 0.2):
                band = max(0.0, min(1.0, (depth + edge_px + 0.3)))
                colour = _blend(fill_rgb, line_rgb, band)
            if inside < 1.0:
                colour = _blend(back_rgb, colour, inside)
            pixels[index] = colour[0]
            pixels[index + 1] = colour[1]
            pixels[index + 2] = colour[2]
            index += 3
    return bytes(pixels)


def _png_bytes(width, height, pixels):
    """The smallest legal PNG: one colour, no filtering, compressed by zlib."""
    def chunk(kind, payload):
        body = kind + payload
        return (struct.pack(">I", len(payload)) + body
                + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF))

    stride = width * 3
    raw = b"".join(b"\x00" + pixels[y * stride:(y + 1) * stride]
                   for y in range(height))
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 6))
            + chunk(b"IEND", b""))


def rounded_photo(width, height, radius, fill, outside, edge=None, edge_px=1):
    """A rounded rectangle as a Tk image, kept in a cache so a window full of"""
    width, height = max(3, int(width)), max(3, int(height))
    key = (width, height, radius, fill, outside, edge, edge_px)
    image = _image_cache.get(key)
    if image is None:
        payload = _rounded_pixels(width, height, radius, fill, outside,
                                  edge, edge_px)
        image = tk.PhotoImage(
            name="_xeqm_r%d" % len(_image_cache),
            data=base64.b64encode(_png_bytes(width, height, payload)).decode("ascii"))
        _image_cache[key] = image
    return image


def rounded(widget, parent_bg=None, radius=7, edge=None, edge_px=1,
            pad_x=0, pad_y=0, min_width=0):
    """Give a button or label its rounded skin and keep it right from then on."""
    try:
        edge = edge if edge is not None else widget.cget("highlightbackground")
        widget.configure(compound="center", padx=0, pady=0, highlightthickness=0,
                         bd=0, relief="flat")
    except tk.TclError:
        return widget                      # Entry and friends carry no picture
    explicit_parent_bg = parent_bg is not None
    if not explicit_parent_bg:
        try:
            parent_bg = widget.master.cget("bg")
        except tk.TclError:
            parent_bg = BG_COLOR
    state = {"key": None, "busy": False, "font": None,
             "fills": False, "padx": 0}

    def type_metrics():
        name = str(widget.cget("font"))
        if state["font"] is None or state["font"][0] != name:
            state["font"] = (name, tkfont.Font(font=name))
        return state["font"][1]

    def fit():
        """The room the words need, in pixels, padding included."""
        face = type_metrics()
        try:
            text = str(widget.cget("text"))
        except tk.TclError:
            return
        wanted = max(min_width, face.measure(text) + 2 * pad_x)
        tall = face.metrics("linespace") + 2 * pad_y
        try:
            if int(widget.cget("width")) != wanted:
                widget.configure(width=int(wanted))
            if int(widget.cget("height")) != tall:
                widget.configure(height=int(tall))
        except (tk.TclError, ValueError):
            pass

    def paint(event=None):
        if state["busy"]:
            return
        state["busy"] = True
        try:
            fit()
            fill = widget.cget("bg")
            width = int(widget.cget("width"))
            height = int(widget.cget("height"))
            try:
                actual_w = widget.winfo_width()
                if actual_w > width and actual_w > 20:
                    width = actual_w
            except tk.TclError:
                pass
            if state["fills"]:
                try:
                    master = widget.master
                    inside = int(master.cget("borderwidth") or 0)
                    ring = int(master.cget("highlightthickness") or 0)
                    offered = (master.winfo_width() - 2 * inside - ring
                               - 2 * state["padx"])
                    if offered > 20:
                        width = max(width, offered)
                except (tk.TclError, TypeError, ValueError):
                    pass
            current_parent_bg = parent_bg
            if not explicit_parent_bg:
                try:
                    current_parent_bg = widget.master.cget("bg")
                except tk.TclError:
                    pass
            key = (width, height, radius, fill, current_parent_bg, edge)
            if key == state["key"] and str(widget.cget("image")):
                return
            widget.configure(image=rounded_photo(width, height, radius, fill,
                                                 current_parent_bg, edge, edge_px))
            state["key"] = key
            if _ROUND_DEBUG:
                print("round %s -> %s" % (widget, key), flush=True)
        except tk.TclError as exc:
            if _ROUND_DEBUG:
                print("round FAILED %s: %s (key was %s)"
                      % (widget, exc, state["key"]), flush=True)
        finally:
            state["busy"] = False

    real_configure = widget.configure

    def configure(*args, **kwargs):
        result = real_configure(*args, **kwargs)
        if not state["busy"]:
            try:
                widget.after_idle(paint)
            except tk.TclError:
                pass
        return result

    widget.configure = configure
    widget.config = configure
    real_pack = widget.pack
    real_grid = widget.grid

    def pack(*args, **kwargs):
        state["fills"] = str(kwargs.get("fill", "none")) in ("x", "both")
        try:
            state["padx"] = int(kwargs.get("padx", 0) or 0)
        except (TypeError, ValueError):
            state["padx"] = 0
        result = real_pack(*args, **kwargs)
        try:
            widget.after_idle(paint)
        except tk.TclError:
            pass
        return result

    def grid(*args, **kwargs):
        sticky = str(kwargs.get("sticky", ""))
        state["fills"] = "x" in sticky or "e" in sticky or "w" in sticky
        try:
            state["padx"] = int(kwargs.get("padx", 0) or 0)
        except (TypeError, ValueError):
            state["padx"] = 0
        result = real_grid(*args, **kwargs)
        try:
            widget.after_idle(paint)
        except tk.TclError:
            pass
        return result

    widget.pack = pack
    widget.grid = grid
    widget.bind("<Configure>", paint, add="+")
    try:
        widget.master.bind("<Configure>", paint, add="+")
    except tk.TclError:
        pass
    fit()
    widget.after_idle(paint)
    return widget


TOGGLE_ON = OK_GREEN
TOGGLE_OFF = "#2b3b43"
TOGGLE_KNOB_ON = "#eafff2"
TOGGLE_KNOB_OFF = "#8298a1"


def toggle(parent, variable=None, command=None, width=46, height=22,
           parent_bg=None, on_colour=None, off_colour=None):
    """A real switch: a pill with a knob that slides."""
    if variable is None:
        variable = tk.BooleanVar(master=parent, value=False)
    try:
        background = parent_bg or parent.cget("bg")
    except tk.TclError:
        background = BG_COLOR
    lit = on_colour or TOGGLE_ON
    dead = off_colour or TOGGLE_OFF
    pad = 4                                    # breathing room around the pill
    box = tk.Canvas(parent, width=width + pad * 2, height=height + pad * 2,
                    bg=background, highlightthickness=0, bd=0, cursor="hand2",
                    takefocus=True)
    box.variable = variable
    x0, x1 = pad, width + pad
    y0, y1 = pad, height + pad
    radius = height / 2.0

    track = [box.create_rectangle(x0 + radius, y0, x1 - radius, y1,
                                  outline="", fill=dead),
             box.create_oval(x0, y0, x0 + height, y1, outline="", fill=dead),
             box.create_oval(x1 - height, y0, x1, y1, outline="", fill=dead)]
    knob_room = height - 8
    knob = box.create_oval(x0 + 4, y0 + 4, x0 + 4 + knob_room, y1 - 4,
                           outline="", fill=TOGGLE_KNOB_OFF)
    box.track = track[0]            # what a test reads to see the colour

    def redraw(*_ignored):
        lit_now = bool(variable.get())
        colour = lit if lit_now else dead
        for item in track:
            box.itemconfigure(item, fill=colour, outline=colour)
        knob_colour = TOGGLE_KNOB_ON if lit_now else TOGGLE_KNOB_OFF
        box.itemconfigure(knob, fill=knob_colour, outline=knob_colour)
        left = (x1 - 4 - knob_room) if lit_now else (x0 + 4)
        box.coords(knob, left, y0 + 4, left + knob_room, y1 - 4)
        box.track_colour = colour

    def flip(event=None):
        variable.set(not bool(variable.get()))
        if command is not None:
            command()
        return "break"

    box.flip = flip
    box.invoke = flip
    box.set_state = lambda value: (variable.set(bool(value)), redraw())
    variable.trace_add("write", redraw)
    box.bind("<Button-1>", flip)
    box.bind("<space>", flip)
    box.bind("<Return>", flip)
    redraw()
    return box


def card(parent, title="", bg=CARD_BG, edge=CARD_EDGE):
    """A panel: one pixel of edge, a slightly lighter inside, title in it."""
    box = tk.Frame(parent, bg=bg, highlightthickness=1,
                   highlightbackground=edge, highlightcolor=edge)
    if title:
        tk.Label(box, text=title, bg=bg, fg=ACCENT_COLOR, font=FONT_TITLE,
                 anchor="w").pack(fill="x", padx=12, pady=(9, 0))
    box.card_bg = bg
    return box


def inner(box, **pack):
    """The content frame of a card, with the padding already right."""
    frame = tk.Frame(box, bg=box.card_bg)
    frame.pack(fill="x", padx=12, pady=8, **pack)
    return frame


def field(parent, **kw):
    """An input box: flat, one pixel edge, roomy enough to click."""
    options = dict(bg=FIELD_BG, fg=TEXT_COLOR, insertbackground=TEXT_COLOR,
                   relief="flat", highlightthickness=1,
                   highlightbackground=FIELD_EDGE, highlightcolor=ACCENT_COLOR,
                   disabledbackground=FIELD_BG, readonlybackground=FIELD_BG,
                   font=FONT_BODY)
    options.update(kw)
    return tk.Entry(parent, **options)


def spin_field(parent, from_=0, to=512, increment=1, **kw):
    """A number you can type OR click: the same box as field(), with arrows"""
    options = dict(bg=FIELD_BG, fg=TEXT_COLOR, insertbackground=TEXT_COLOR,
                   relief="flat", highlightthickness=1,
                   highlightbackground=FIELD_EDGE, highlightcolor=ACCENT_COLOR,
                   disabledbackground=FIELD_BG, readonlybackground=FIELD_BG,
                   buttonbackground=BTN_BG,
                   font=FONT_BODY, justify="center", bd=0,
                   from_=from_, to=to, increment=increment, wrap=False)
    options.update(kw)
    return tk.Spinbox(parent, **options)


def button(parent, text, command=None, kind="ghost", font=None, **kw):
    """Every button in this program: clean flat rectangle without PNG corner glitches."""
    shapes = {
        "ghost": (BTN_BG, TEXT_COLOR, BTN_EDGE, BTN_HOVER),
        "primary": (ACCENT_COLOR, ON_PRIMARY, ACCENT_COLOR, "#33dbff"),
        "danger": (DANGER, "#ffffff", DANGER, DANGER_HOVER),
        "link": (BTN_BG, MUTED, BTN_EDGE, BTN_HOVER),
    }
    bg, fg, edge, hover = shapes.get(kind, shapes["ghost"])
    options = dict(text=text, command=command, bg=bg, fg=fg,
                   activebackground=hover, activeforeground=fg,
                   relief="flat", bd=0, cursor="hand2", font=font or FONT_HEAD,
                   highlightthickness=1, highlightbackground=edge,
                   highlightcolor=edge, padx=10, pady=5)
    if kind == "link":
        options.update(padx=8, pady=2, font=FONT_SMALL)
    options.update(kw)
    # Force clean flat borders by ignoring custom PNG rounding
    options.pop("radius", None)
    bg = options.get("bg", bg)
    hover = options.get("activebackground", hover)

    widget = tk.Button(parent, **options)

    def _on(event):
        try:
            if str(widget.cget("state")) == "normal":
                widget.configure(bg=hover, activebackground=hover)
        except tk.TclError:
            pass

    def _off(event):
        try:
            widget.configure(bg=bg, activebackground=hover)
        except tk.TclError:
            pass

    widget.bind("<Enter>", _on)
    widget.bind("<Leave>", _off)
    return widget


def pill(parent, text, fg=OK_GREEN, bg=None, pad_x=11, pad_y=3):
    """A status word in a real chip: a rounded, lightly tinted capsule."""
    base = bg if bg is not None else CARD_BG
    widget = tk.Label(parent, text=text, bg=tint(base, fg, 0.13), fg=fg,
                      font=FONT_SMALL, highlightthickness=0)
    rounded(widget, parent_bg=base, radius=999, edge=tint(base, fg, 0.45),
            pad_x=pad_x, pad_y=pad_y)
    return widget


# --- GLOBAL RIGHT-CLICK MENU ---

def add_right_click(widget):
    """Standard context menu (Cut/Copy/Paste) for all input fields."""
    def generate(event_name):
        try:
            widget.event_generate(event_name)
        except tk.TclError:
            pass

    menu = tk.Menu(widget, tearoff=0, bg=SECONDARY_BG, fg=TEXT_COLOR, activebackground=ACCENT_COLOR)
    menu.add_command(label="Cut", command=lambda: generate("<<Cut>>"))
    menu.add_command(label="Copy", command=lambda: generate("<<Copy>>"))
    menu.add_command(label="Paste", command=lambda: generate("<<Paste>>"))
    widget.bind("<Button-3>", lambda event: menu.tk_popup(event.x_root, event.y_root))
    
# --- TOOLTIP ---
    
class ToolTip:
    def __init__(self, widget, text):
        self.widget = widget
        self.text = text
        self.tip_window = None
        self.widget.bind("<Enter>", self.show_tip, add="+")
        self.widget.bind("<Leave>", self.hide_tip, add="+")

    def show_tip(self, event=None):
        if self.tip_window or not self.text:
            return
        
        x = self.widget.winfo_rootx() + 20
        y = self.widget.winfo_rooty() + self.widget.winfo_height() + 5
        
        self.tip_window = tw = tk.Toplevel(self.widget)
        tw.wm_overrideredirect(1)
        tw.wm_geometry(f"+{x}+{y}")
        label = tk.Label(tw, text=self.text, justify="left",
                         bg="#16262c", fg="#00d1ff", relief="solid", bd=1,
                         font=("Segoe UI", 9, "normal"), padx=5, pady=5)
        label.pack()

    def hide_tip(self, event=None):
        tw = self.tip_window
        self.tip_window = None
        if tw:
            tw.destroy()
            
# --- SCROLLABLE FRAME Y ---
            
class ScrollableFrameY(tk.Frame):
    """Universal vertically scrollable container."""
    def __init__(self, container, bg_color, *args, **kwargs):
        super().__init__(container, *args, **kwargs)
        self.configure(bg=bg_color)

        self.canvas = tk.Canvas(self, bg=bg_color, bd=0, highlightthickness=0, height=120)
        self.scrollbar = tk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        
        # Inner Frame
        self.scrollable_frame = tk.Frame(self.canvas, bg=bg_color)

        self.scrollable_frame.bind(
            "<Configure>",
            lambda e: self.canvas.configure(scrollregion=self.canvas.bbox("all"))
        )

        self.canvas.create_window((0, 0), window=self.scrollable_frame, anchor="nw")
        self.canvas.configure(yscrollcommand=self.scrollbar.set)

        # Pack layouts
        self.canvas.pack(side="left", fill="both", expand=True)
        self.scrollbar.pack(side="right", fill="y")
        

    def _on_mousewheel(self, event):
        if not self.canvas.winfo_exists():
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
            units = int(-1 * (delta / 120))

        self.canvas.yview_scroll(units, "units")

# --- SCROLLABLE FRAME X ---

class ScrollableFrameX(tk.Frame):
    """Universal horizontally scrollable container."""
    def __init__(self, container, bg_color, *args, **kwargs):
        super().__init__(container, *args, **kwargs)
        self.configure(bg=bg_color)

        self.canvas = tk.Canvas(self, bg=bg_color, bd=0, highlightthickness=0, height=40)
        self.scrollbar = tk.Scrollbar(self, orient="horizontal", command=self.canvas.xview)
        
        self.scrollable_frame = tk.Frame(self.canvas, bg=bg_color)

        self.scrollable_frame.bind(
            "<Configure>",
            lambda e: self.canvas.configure(scrollregion=self.canvas.bbox("all"))
        )

        self.canvas.create_window((0, 0), window=self.scrollable_frame, anchor="nw")
        self.canvas.configure(xscrollcommand=self.scrollbar.set)

        self.canvas.pack(side="top", fill="x", expand=True)
        self.scrollbar.pack(side="bottom", fill="x")
        

# --- SCROLLABLE FRAME XY ---

class ScrollableFrameXY(tk.Frame):
    """A box that scrolls BOTH ways and never stretches the window."""

    def __init__(self, container, bg_color, height=190, min_height=64,
                 *args, **kwargs):
        super().__init__(container, *args, **kwargs)
        self.configure(bg=bg_color)
        self.max_height = int(height)
        self.min_height = int(min_height)

        self.canvas = tk.Canvas(self, bg=bg_color, bd=0, highlightthickness=0,
                                height=self.max_height)
        self.vbar = tk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.hbar = tk.Scrollbar(self, orient="horizontal", command=self.canvas.xview)
        self.scrollable_frame = tk.Frame(self.canvas, bg=bg_color)

        self._window = self.canvas.create_window((0, 0), window=self.scrollable_frame,
                                                 anchor="nw")
        self._window_size = None
        self._region = None
        self._resize_job = None
        self.canvas.configure(xscrollcommand=self.hbar.set,
                              yscrollcommand=self.vbar.set)

        self.scrollable_frame.bind("<Configure>", lambda e: self._resize(), add="+")
        self.canvas.bind("<Configure>", lambda e: self._resize(), add="+")

        self.hbar.pack(side="bottom", fill="x")
        self.vbar.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)

    def _resize(self):
        """Fold a storm of Configure events into ONE pass."""
        if self._resize_job is not None:
            return
        try:
            self._resize_job = self.after(25, self._apply_resize)
        except tk.TclError:
            self._resize_job = None

    def _flush_resize(self):
        """Apply a pending resize now (before scrolling or a geometry check)."""
        if self._resize_job is None:
            return
        job, self._resize_job = self._resize_job, None
        try:
            self.after_cancel(job)
        except Exception:
            pass
        self._apply_resize()

    def _apply_resize(self):
        """Content is never smaller than the view, so both bars only appear"""
        self._resize_job = None
        try:
            content = self.scrollable_frame
            width = max(self.canvas.winfo_width(), content.winfo_reqwidth())
            height = max(self.canvas.winfo_height(), content.winfo_reqheight())
            if (width, height) != self._window_size:
                self._window_size = (width, height)
                self.canvas.itemconfig(self._window, width=width, height=height)
            region = self.canvas.bbox("all")
            if region and tuple(region) != self._region:
                self._region = tuple(region)
                self.canvas.configure(scrollregion=region)
            try:
                fits = (not region
                        or (region[2] - region[0]) <= self.canvas.winfo_width())
                managed = bool(self.hbar.winfo_manager())
                if fits and managed:
                    self.hbar.forget()
                elif not fits and not managed:
                    self.hbar.pack(side="bottom", fill="x", before=self.canvas)
            except tk.TclError:
                pass
        except tk.TclError:
            pass

    def fit(self):
        """Shrink or grow the box itself, up to max_height (then it scrolls)."""
        try:
            self._flush_resize()
            self.scrollable_frame.update_idletasks()
            wanted = self.scrollable_frame.winfo_reqheight() + 2
            height = max(self.min_height, min(self.max_height, int(wanted)))
            if int(self.canvas.cget("height")) != height:
                self.canvas.configure(height=height)
            self._apply_resize()
        except (tk.TclError, ValueError):
            pass

    def scroll(self, units):
        """Wheel steps land here (the app dispatcher forwards them)."""
        try:
            if self.canvas.winfo_exists():
                self._flush_resize()
                self.canvas.yview_scroll(int(units), "units")
        except tk.TclError:
            pass

    def at_top(self):
        try:
            self._flush_resize()
            return float(self.canvas.yview()[0]) <= 0.001
        except (tk.TclError, ValueError, IndexError):
            return True

    def at_bottom(self):
        try:
            self._flush_resize()
            return float(self.canvas.yview()[1]) >= 0.999
        except (tk.TclError, ValueError, IndexError):
            return True
            
# --- HOVER EFFECT ---

def add_hover_effect(button, original_font=("Arial", 9), hover_font=("Arial", 9, "bold"), original_bg=None, hover_bg=None):
    
    def on_enter(e):
        if button.cget("state") != "disabled":
            button.current_actual_bg = button.cget("bg")
            
            button.configure(font=hover_font)
            if hover_bg:
                button.configure(bg=hover_bg)

    def on_leave(e):
        button.configure(font=original_font)
        if hasattr(button, "current_actual_bg"):
            button.configure(bg=button.current_actual_bg)
        else:
            init_bg = original_bg if original_bg else button.cget("bg")
            button.configure(bg=init_bg)

    # Safely attach events using add="+"
    button.bind("<Enter>", on_enter, add="+")
    button.bind("<Leave>", on_leave, add="+")
