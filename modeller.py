"""Tkinter UI for the sign modeller."""
import http.client
import json
import copy
import math
import os
import queue
import re
import threading
import time
import tkinter as tk
import uuid
from collections import deque
from io import BytesIO
from tkinter import filedialog, ttk
from tkinter import font as tkfont
from urllib.parse import urlparse

import numpy as np
from PIL import Image, ImageDraw, ImageOps, ImageTk

import fetch_images_on_site as fetcher
import modeldesk_export
import sign_model
import sign_composition

BG = "#000000"
FG = "#FFFFFF"
FONT = "AppFont"
FONT_BIG = "AppFontBig"
THUMB_SIZE = 128
CELL_PAD = 6
CELL_WIDTH = THUMB_SIZE + 2 * CELL_PAD + 4
PREVIEW_SIZE = 64
STAGING_PREVIEW_SIZE = 32
SCROLL_FADE_HEIGHT = 10
PREVIEW_CELL_WIDTH = PREVIEW_SIZE + 2 * CELL_PAD + 4
IMAGES_PER_PAGE = 100
GALLERY_BATCH_SIZE = 12
GALLERY_CLEANUP_BUDGET_S = 0.008
SEARCH_DELAY_MS = 120
MAX_ZOOM = 32.0
PAN_MARGIN = 120  # screen pixels the view may extend past the image edges
ZOOM_STEP = 1.2
WHEEL_PAN = 80
ORBIT_SENSITIVITY = 1.4
WHEEL_ZOOM_SENSITIVITY = 4.0
MODEL_PREVIEW_SIZE = 960
THUMB_WORKERS = 3
DEFAULT_SIGN_THICKNESS = 10.0
MIN_SIGN_THICKNESS = 0.1
MAX_SIGN_THICKNESS = 500.0
DEFAULT_SIGN_WIDTH = 450.0
MIN_SIGN_DIMENSION = 1.0
MAX_SIGN_DIMENSION = 100000.0
LEGACY_THICKNESS_DEFAULT = 0.04
IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".tif", ".tiff")
PIL_FORMAT_EXTS = {"JPEG": ".jpg", "PNG": ".png", "GIF": ".gif", "BMP": ".bmp", "WEBP": ".webp", "TIFF": ".tif"}
PROJECTS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "projects")
PROJECT_FILE = "project.json"
PROJECT_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _-]{0,63}$")
MAX_WEB_IMAGES = 300
MAX_WEB_IMAGES_LIMIT = 10000
DOWNLOAD_ERRORS = (OSError, ValueError, http.client.HTTPException, Image.DecompressionBombError)


# ---------------------------------------------------------------- helpers

def shorten(text, limit):
    return text if len(text) <= limit else text[: limit - 3] + "..."


def shorten_left(text, limit):
    return text if len(text) <= limit else "..." + text[-(limit - 3):]


def list_folder_images(folder):
    try:
        names = sorted(os.listdir(folder), key=str.lower)
    except OSError:
        return []
    paths = (os.path.join(folder, n) for n in names if n.lower().endswith(IMAGE_EXTS))
    return [p for p in paths if os.path.isfile(p)]


def load_control_icon(name, size, strokes):
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "icons", name + "-icon.png")
    try:
        with Image.open(path) as source:
            return source.convert("RGBA")
    except FileNotFoundError:
        icon = Image.new("RGBA", (size, size))
        draw = ImageDraw.Draw(icon)
        for stroke in strokes:
            draw.line(stroke, fill=FG, width=2)
        return icon


def setup_theme(root):
    families = set(tkfont.families(root))
    family = next((f for f in ("Consolas", "DejaVu Sans Mono", "Menlo", "Courier New") if f in families), "Courier")
    root._sign_modeller_fonts = (
        tkfont.Font(root, name=FONT, family=family, size=10),
        tkfont.Font(root, name=FONT_BIG, family=family, size=18, weight="bold"),
    )

    for option, value in (
        ("*Font", FONT), ("*Background", BG), ("*Foreground", FG),
        ("*activeBackground", FG), ("*activeForeground", BG),
        ("*selectBackground", FG), ("*selectForeground", BG),
        ("*highlightBackground", BG), ("*highlightColor", FG),
        ("*insertBackground", FG), ("*selectColor", BG),
        ("*troughColor", BG), ("*disabledForeground", FG),
    ):
        root.option_add(option, value)

    style = ttk.Style(root)
    style.theme_use("clam")
    for orient in ("Vertical", "Horizontal"):
        name = f"{orient}.TScrollbar"
        style.configure(name, background=BG, troughcolor=BG, bordercolor=FG, arrowcolor=FG,
                        lightcolor=BG, darkcolor=BG, gripcount=0)
        style.map(name, background=[("active", FG)], arrowcolor=[("active", BG)])


class FlatButton(tk.Frame):
    """Label-based button so the white outline renders identically on every platform."""

    def __init__(self, parent, text, command, width=0):
        # The 1px frame padding in FG is the outline.
        super().__init__(parent, bg=FG, padx=1, pady=1)
        self._command = command
        self.label = tk.Label(self, text=text, bg=BG, fg=FG, padx=12, pady=4, width=width, cursor="hand2")
        self.label.pack(fill="both", expand=True)
        self.label.bind("<Enter>", lambda e: self._set_colors(BG, FG))
        self.label.bind("<Leave>", lambda e: self._set_colors(FG, BG))
        self.label.bind("<ButtonRelease-1>", self._on_release)

    def _set_colors(self, fg, bg):
        self.label.configure(fg=fg, bg=bg)

    def _on_release(self, event):
        if self.label.winfo_containing(event.x_root, event.y_root) is self.label:
            self._command()


def make_button(parent, text, command, **kw):
    return FlatButton(parent, text, command, **kw)


def make_entry(parent, **kw):
    return tk.Entry(parent, bg=BG, fg=FG, insertbackground=FG, relief="flat", bd=0,
                    highlightthickness=1, highlightbackground=FG, highlightcolor=FG, **kw)


def make_separator(parent, visible=True):
    return tk.Frame(parent, bg=FG if visible else BG, height=1)


def on_mousewheel(event):
    """Route wheel events to the scrollable widget under the pointer."""
    try:
        widget = event.widget.winfo_containing(event.x_root, event.y_root)
    except (tk.TclError, AttributeError, KeyError):
        return
    while widget is not None:
        if isinstance(widget, tk.Listbox):
            return
        if isinstance(widget, (ScrollFrame, ImageCanvas, Open3DPreview)):
            widget.scroll(event)
            return
        widget = widget.master


def flatten(img):
    """Return an RGB copy with any transparency composited onto the background colour."""
    if img.mode in ("RGBA", "LA", "P", "PA"):
        rgba = img.convert("RGBA")
        out = Image.new("RGB", rgba.size, BG)
        out.paste(rgba, mask=rgba.getchannel("A"))
        return out
    return img.convert("RGB")


# ---------------------------------------------------------------- model

class Project:
    def __init__(self, path, data):
        self.path = path
        self.data = data
        self.data.setdefault("images", [])
        self.data.setdefault("folders", [])
        self.data.setdefault("shapes", {})
        self.data.setdefault("dimensions", {})
        self.data.setdefault("sign_settings", {})
        self.data.setdefault("show_bolts", True)
        self.data.setdefault("edited_images", [])
        self.data.setdefault("export_excluded", [])
        self.data.setdefault("compositions", {})
        if self.data.get("export_up_axis") not in sign_model.UP_AXIS_ROTATIONS:
            self.data["export_up_axis"] = "Z"
        if self.data.get("thickness_unit") != "mm":
            try:
                legacy_thickness = float(self.data.get("thickness", LEGACY_THICKNESS_DEFAULT))
            except (TypeError, ValueError):
                legacy_thickness = LEGACY_THICKNESS_DEFAULT
            if not math.isfinite(legacy_thickness):
                legacy_thickness = LEGACY_THICKNESS_DEFAULT
            self.data["thickness"] = legacy_thickness * sign_model.MODEL_WIDTH_MM
            self.data["thickness_unit"] = "mm"

    @property
    def name(self):
        return self.data.get("name") or os.path.basename(self.path)

    @property
    def images(self):
        return self.data["images"]

    @property
    def folders(self):
        return self.data["folders"]

    @property
    def edited_images(self):
        return self.data["edited_images"]

    @property
    def export_excluded(self):
        return self.data["export_excluded"]

    @property
    def last_opened(self):
        return self.data.get("last_opened", 0)

    @property
    def thickness(self):
        return self._validated_thickness(self.data.get("thickness", DEFAULT_SIGN_THICKNESS))

    @staticmethod
    def _validated_thickness(value):
        try:
            value = float(value)
        except (TypeError, ValueError):
            return DEFAULT_SIGN_THICKNESS
        if not math.isfinite(value):
            return DEFAULT_SIGN_THICKNESS
        return min(max(value, MIN_SIGN_THICKNESS), MAX_SIGN_THICKNESS)

    @property
    def show_bolts(self):
        return bool(self.data.get("show_bolts", True))

    def settings_for(self, path):
        settings = self.data["sign_settings"].setdefault(os.path.abspath(path), {
            "thickness_mm": self.thickness,
            "show_bolts": self.show_bolts,
        })
        return (self._validated_thickness(settings.get("thickness_mm", self.thickness)),
                bool(settings.get("show_bolts", self.show_bolts)))

    def set_thickness(self, path, thickness):
        self.settings_for(path)
        self.data["sign_settings"][os.path.abspath(path)]["thickness_mm"] = thickness

    def set_show_bolts(self, path, show_bolts):
        self.settings_for(path)
        self.data["sign_settings"][os.path.abspath(path)]["show_bolts"] = show_bolts

    def dimensions_for(self, path, outline, image_size=None):
        key = os.path.abspath(path)
        dimensions = self.data["dimensions"].get(key)
        aspect = 1.0
        if outline and len(outline) >= 3:
            points = np.asarray(outline, dtype=np.float64)
            width_fraction = float(np.ptp(points[:, 0]))
            height_fraction = float(np.ptp(points[:, 1]))
            image_width, image_height = image_size or (1, 1)
            outline_width = width_fraction * image_width
            outline_height = height_fraction * image_height
            if outline_width > 1e-9:
                aspect = outline_height / outline_width
        if dimensions is None:
            dimensions = {"width_mm": DEFAULT_SIGN_WIDTH,
                          "height_mm": DEFAULT_SIGN_WIDTH * aspect,
                          "linked": True}
            self.data["dimensions"][key] = dimensions
        try:
            width_mm = float(dimensions.get("width_mm", DEFAULT_SIGN_WIDTH))
            height_mm = float(dimensions.get("height_mm", width_mm))
        except (TypeError, ValueError):
            width_mm, height_mm = DEFAULT_SIGN_WIDTH, DEFAULT_SIGN_WIDTH
        if not math.isfinite(width_mm) or width_mm <= 0:
            width_mm = DEFAULT_SIGN_WIDTH
        if not math.isfinite(height_mm) or height_mm <= 0:
            height_mm = width_mm
        width_mm = min(max(width_mm, MIN_SIGN_DIMENSION), MAX_SIGN_DIMENSION)
        height_mm = min(max(height_mm, MIN_SIGN_DIMENSION), MAX_SIGN_DIMENSION)
        linked = bool(dimensions.get("linked", True))
        if linked:
            height_mm = min(max(width_mm * aspect, MIN_SIGN_DIMENSION), MAX_SIGN_DIMENSION)
            dimensions["height_mm"] = height_mm
        return width_mm, height_mm, linked

    def set_dimensions(self, path, width_mm, height_mm, linked):
        self.data["dimensions"][os.path.abspath(path)] = {
            "width_mm": width_mm,
            "height_mm": height_mm,
            "linked": linked,
        }

    @classmethod
    def create(cls, name):
        folder = os.path.join(PROJECTS_DIR, name)
        if os.path.exists(folder):
            raise ValueError(f"Project '{name}' already exists.")
        os.makedirs(folder)
        now = time.time()
        project = cls(folder, {"name": name, "created": now, "last_opened": now,
                       "thickness": DEFAULT_SIGN_THICKNESS, "thickness_unit": "mm"})
        project.save()
        return project

    @classmethod
    def load(cls, folder):
        with open(os.path.join(folder, PROJECT_FILE), encoding="utf-8") as f:
            return cls(folder, json.load(f))

    @classmethod
    def list_all(cls):
        if not os.path.isdir(PROJECTS_DIR):
            return []
        projects = []
        for entry in os.scandir(PROJECTS_DIR):
            if entry.is_dir() and os.path.isfile(os.path.join(entry.path, PROJECT_FILE)):
                try:
                    projects.append(cls.load(entry.path))
                except (OSError, ValueError):
                    continue
        return sorted(projects, key=lambda p: p.last_opened, reverse=True)

    def save(self):
        target = os.path.join(self.path, PROJECT_FILE)
        tmp = target + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.data, f, indent=2)
        os.replace(tmp, target)

    def touch(self):
        self.data["last_opened"] = time.time()
        self.save()

    def add_images(self, paths):
        for path in map(os.path.abspath, paths):
            if path not in self.images:
                self.images.append(path)
        self.save()

    def add_folder(self, folder):
        folder = os.path.abspath(folder)
        if folder not in self.folders:
            self.folders.append(folder)
        self.save()

    def shape_for(self, path):
        return self.data["shapes"].get(os.path.abspath(path))

    def set_shape(self, path, outline):
        self.data["shapes"][os.path.abspath(path)] = outline

    def composition_for(self, path):
        return self.data["compositions"].get(os.path.abspath(path))

    def sign_name(self, path):
        composition = self.composition_for(path)
        return composition["name"] if composition else os.path.basename(path)

    def load_sign(self, path):
        composition = self.composition_for(path)
        if composition:
            return sign_composition.render_composition(composition, self.shape_for(path))
        with Image.open(path) as source:
            return source.convert("RGBA")

    def create_composition(self, path, name):
        path = os.path.abspath(path)
        original = self.composition_for(path)
        if original:
            composition = copy.deepcopy(original)
            composition["name"] = name
        else:
            composition = {"name": name, "base": path, "layers": []}
        with Image.open(composition["base"]) as source:
            outline = copy.deepcopy(self.shape_for(path))
            if outline is None:
                outline = sign_model.extract_outline(source)
            if len(outline) < 3:
                raise ValueError("The background needs a visible sign outline.")
            dimensions = self.dimensions_for(path, outline, source.size)
        key = os.path.abspath(os.path.join(self.path, "compositions", f"{uuid.uuid4().hex}.png"))
        self.data["compositions"][key] = composition
        self.set_shape(key, outline)
        self.set_dimensions(key, *dimensions)
        thickness, bolts = self.settings_for(path)
        self.set_thickness(key, thickness)
        self.set_show_bolts(key, bolts)
        return key


# ---------------------------------------------------------------- generic widgets

class ScrollFrame(tk.Frame):
    """Vertically scrollable frame. Put content in `.inner`."""

    def __init__(self, parent, on_width=None, fade_images=False):
        super().__init__(parent)
        self._on_width = on_width
        self._fade_images = fade_images
        self._thumbnails = {}
        self._fade_after_id = None
        self.canvas = tk.Canvas(self, bg=BG, bd=0, highlightthickness=0)
        scrollbar = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        def on_scroll(first, last):
            scrollbar.set(first, last)
            self._schedule_fade()
        self.canvas.configure(yscrollcommand=on_scroll)
        self.inner = tk.Frame(self.canvas)
        self._window = self.canvas.create_window(0, 0, window=self.inner, anchor="nw")
        scrollbar.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.inner.bind("<Configure>", lambda e: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>", self._on_canvas_configure)

    def destroy(self):
        if self._fade_after_id is not None:
            self.after_cancel(self._fade_after_id)
        self.clear_thumbnails()
        super().destroy()

    def clear_thumbnails(self):
        self._thumbnails.clear()

    def set_thumbnail(self, label, photo):
        label.configure(image=photo)
        label._photo = photo
        if self._fade_images:
            if label not in self._thumbnails:
                label.bind("<Map>", lambda event: self._schedule_fade(), add="+")
                label.bind("<Configure>", lambda event: self._schedule_fade(), add="+")
            self._thumbnails[label] = (photo, None, None)
            self._schedule_fade()

    def _schedule_fade(self):
        if self._fade_images and self._fade_after_id is None:
            self._fade_after_id = self.after_idle(self._update_fades)

    def _update_fades(self):
        self._fade_after_id = None
        height = self.canvas.winfo_height()
        viewport_y = self.canvas.winfo_rooty()
        edge = SCROLL_FADE_HEIGHT - 1
        for label, (photo, image, previous) in list(self._thumbnails.items()):
            if not label.winfo_exists():
                del self._thumbnails[label]
                continue
            image_height = photo.height()
            top = label.winfo_rooty() - viewport_y + (label.winfo_height() - image_height) // 2
            bottom = top + image_height
            intersects_edge = bottom > 0 and top < height and (top < edge or bottom > height - edge)
            signature = (top, height) if intersects_edge else None
            if signature == previous:
                continue
            if signature is None:
                label._photo = photo
            else:
                if image is None:
                    image = ImageTk.getimage(photo).convert("RGB")
                positions = top + np.arange(image_height)
                opacity = np.clip(np.minimum(positions, height - 1 - positions) / edge, 0, 1)
                pixels = np.asarray(image) * opacity[:, None, None]
                label._photo = ImageTk.PhotoImage(
                    Image.fromarray(np.rint(pixels).astype(np.uint8)), master=label)
            label.configure(image=label._photo)
            self._thumbnails[label] = (photo, image, signature)

    def _on_canvas_configure(self, event):
        self.canvas.itemconfigure(self._window, width=event.width)
        if self._on_width:
            self._on_width(event.width)
        self._schedule_fade()

    def scroll(self, event):
        if self.canvas.yview() == (0.0, 1.0):
            return
        up = event.num == 4 or getattr(event, "delta", 0) > 0
        self.canvas.yview_scroll(-1 if up else 1, "units")


class Modal(tk.Toplevel):
    def __init__(self, parent, title, size=None):
        super().__init__(parent)
        self.withdraw()
        self.title(title)
        self.configure(bg=BG)
        self.transient(parent)
        self.result = None
        self._size = size
        self.protocol("WM_DELETE_WINDOW", self.cancel)
        self.bind("<Escape>", lambda e: self.cancel())

    def cancel(self):
        self.result = None
        self.destroy()

    def show(self):
        self.update_idletasks()
        w, h = self._size or (self.winfo_reqwidth(), self.winfo_reqheight())
        parent = self.master.winfo_toplevel()
        x = parent.winfo_rootx() + (parent.winfo_width() - w) // 2
        y = parent.winfo_rooty() + (parent.winfo_height() - h) // 2
        self.geometry(f"{w}x{h}+{max(x, 0)}+{max(y, 0)}")
        self.deiconify()
        self.grab_set()
        self.focus_set()
        self.wait_window()
        return self.result


class MessageDialog(Modal):
    def __init__(self, parent, title, text, folder=None):
        super().__init__(parent, title)
        tk.Label(self, text=text, justify="left", wraplength=420).pack(padx=20, pady=(20, 12), anchor="w")
        buttons = tk.Frame(self)
        buttons.pack(pady=(0, 20))
        make_button(buttons, "OK", self.destroy).pack(side="left")
        if folder:
            make_button(buttons, "OPEN FOLDER IN EXPLORER",
                        lambda: self._open_folder(folder)).pack(side="left", padx=(8, 0))
        self.bind("<Return>", lambda e: self.destroy())

    def _open_folder(self, folder):
        os.startfile(folder)
        self.destroy()


class UnsavedChangesDialog(Modal):
    def __init__(self, parent):
        super().__init__(parent, "Unsaved sign changes")
        tk.Label(self, text="Save changes to this sign before continuing?", anchor="w").pack(
            fill="x", padx=20, pady=(20, 16))
        buttons = tk.Frame(self)
        buttons.pack(fill="x", padx=20, pady=(0, 20))
        make_button(buttons, "CANCEL", lambda: self.choose("cancel")).pack(side="right")
        make_button(buttons, "DISCARD UNSAVED CHANGES", lambda: self.choose("discard")).pack(side="right", padx=8)
        make_button(buttons, "SAVE", lambda: self.choose("save")).pack(side="right")

    def choose(self, choice):
        self.result = choice
        self.destroy()


class ExportConflictDialog(Modal):
    def __init__(self, parent, filename, kind="GLB file"):
        super().__init__(parent, f"{kind} already exists")
        tk.Label(self, text=f"{filename} already exists. Replace it?", anchor="w").pack(
            fill="x", padx=20, pady=(20, 16))
        buttons = tk.Frame(self)
        buttons.pack(fill="x", padx=20, pady=(0, 20))
        make_button(buttons, "CANCEL", lambda: self.choose("cancel")).pack(side="right")
        make_button(buttons, "SKIP", lambda: self.choose("skip")).pack(side="right", padx=6)
        make_button(buttons, "REPLACE ALL", lambda: self.choose("replace_all")).pack(side="right", padx=6)
        make_button(buttons, "REPLACE", lambda: self.choose("replace")).pack(side="right")

    def choose(self, choice):
        self.result = choice
        self.destroy()


def show_message(parent, title, text, folder=None):
    MessageDialog(parent, title, text, folder).show()


class PromptDialog(Modal):
    def __init__(self, parent, title, prompt, initial=""):
        super().__init__(parent, title)
        tk.Label(self, text=prompt).pack(padx=20, pady=(20, 6), anchor="w")
        self.entry = make_entry(self, width=40)
        self.entry.insert(0, initial)
        self.entry.pack(padx=20, ipady=4, fill="x")
        buttons = tk.Frame(self)
        buttons.pack(padx=20, pady=16, anchor="e")
        make_button(buttons, "CANCEL", self.cancel).pack(side="right")
        make_button(buttons, "OK", self.ok).pack(side="right", padx=(0, 8))
        self.entry.bind("<Return>", lambda e: self.ok())
        self.after_idle(self.entry.focus_set)

    def ok(self):
        self.result = self.entry.get().strip()
        self.destroy()


# ---------------------------------------------------------------- thumbnails

class ThumbnailLoader:
    """Decodes small in-memory thumbnails on worker threads; PhotoImages are created on the Tk thread."""

    def __init__(self, widget, size):
        self._widget = widget
        self._requests = queue.Queue()
        self._results = queue.Queue()
        self._cache = {}
        self._callbacks = {}
        self._closed = False
        for _ in range(THUMB_WORKERS):
            threading.Thread(target=self._work, args=(self._requests, self._results, size),
                             daemon=True).start()
        self._poll_id = self._widget.after(50, self._poll)
        self._widget.bind("<Destroy>", self._on_destroy, add="+")

    def _on_destroy(self, event):
        if event.widget is self._widget:
            self._closed = True
            if self._poll_id is not None:
                self._widget.after_cancel(self._poll_id)
            self.cancel_pending()
            for _ in range(THUMB_WORKERS):
                self._requests.put(None)

    def request(self, path, callback, composition=None, outline=None):
        if composition is not None:
            recipe = json.dumps((composition, outline), sort_keys=True)
            dependencies = [composition["base"], *(layer["path"] for layer in composition["layers"])]
            stamps = []
            for dependency in dependencies:
                try:
                    stamps.append(os.stat(dependency).st_mtime_ns)
                except OSError:
                    stamps.append(None)
            key = (path, recipe, tuple(stamps))
        else:
            try:
                key = (path, os.path.getmtime(path))
            except OSError:
                key = (path, None)
        if key in self._cache:
            callback(self._cache[key])
            return
        pending = key in self._callbacks
        self._callbacks.setdefault(key, []).append(callback)
        if not pending:
            self._requests.put(key)

    def cancel_pending(self):
        self._callbacks.clear()
        try:
            while True:
                self._requests.get_nowait()
        except queue.Empty:
            pass

    @staticmethod
    def _work(requests, results, size):
        size = (size, size)
        while True:
            key = requests.get()
            if key is None:
                return
            try:
                if len(key) == 3:
                    composition, outline = json.loads(key[1])
                    img = sign_composition.render_composition(composition, outline)
                    img.thumbnail(size)
                    thumb = flatten(img)
                else:
                    with Image.open(key[0]) as img:
                        img.draft("RGB", size)
                        img.thumbnail(size)
                        thumb = flatten(img)
            except (OSError, ValueError, Image.DecompressionBombError):
                thumb = None
            results.put((key, thumb))

    def _poll(self):
        self._poll_id = None
        # Bounded per tick so creating many PhotoImages never stalls the UI.
        deadline = time.perf_counter() + 0.012
        while time.perf_counter() < deadline:
            try:
                key, thumb = self._results.get_nowait()
            except queue.Empty:
                break
            photo = ImageTk.PhotoImage(thumb, master=self._widget) if thumb else None
            self._cache[key] = photo
            for callback in self._callbacks.pop(key, []):
                try:
                    callback(photo)
                except tk.TclError:
                    pass  # target widget was destroyed
        if not self._closed:
            self._poll_id = self._widget.after(10 if not self._results.empty() else 50, self._poll)


# ---------------------------------------------------------------- image canvas

class ImageCanvas(tk.Canvas):
    """Full-resolution image view with editable outline nodes and direct pan/zoom controls."""

    def __init__(self, parent, on_change=None):
        super().__init__(parent, bg=BG, bd=0, highlightthickness=0)
        self._image = None
        self._source = None
        self._outline = []
        self._outline_edit = True
        self._path = None
        self._on_change = on_change
        self._drag_node = None
        self._name = ""
        self._photo = None
        self._scale = 1.0
        self._ox = 0.0  # image coordinate at the canvas' left edge
        self._oy = 0.0
        self._needs_fit = False
        self._token = None
        self._results = queue.Queue()
        self._poll_id = None
        self._pan_start = None
        self._message = "SELECT AN IMAGE ON THE LEFT"
        self.bind("<Configure>", lambda e: self._redraw())
        self.bind("<ButtonPress-1>", self._start_node_edit)
        self.bind("<B1-Motion>", self._drag_node_edit)
        self.bind("<ButtonRelease-1>", self._end_left_drag)
        self.bind("<Button-3>", self._remove_node)
        self.bind("<ButtonPress-2>", self._start_pan)
        self.bind("<B2-Motion>", self._pan)
        self.bind("<ButtonRelease-2>", self._end_pan)

    def destroy(self):
        if self._poll_id:
            self.after_cancel(self._poll_id)
        super().destroy()

    # -- loading

    def load(self, path, outline=None):
        token = self._prepare_load(path)
        threading.Thread(target=self._load_worker, args=(path, outline, token), daemon=True).start()

    def _prepare_load(self, path):
        self._token = token = object()
        self._image = None
        self._source = None
        self._outline = []
        self._path = path
        self._name = os.path.basename(path)
        self._message = f"LOADING {self._name} ..."
        self._redraw()
        if self._poll_id is None:
            self._poll_id = self.after(30, self._poll)
        return token

    def _load_worker(self, path, saved_outline, token):
        try:
            with Image.open(path) as img:
                rgba = img.convert("RGBA")
                rgb = rgba.convert("RGB")
                outline = saved_outline if saved_outline is not None else sign_model.extract_outline(rgba)
                result = (rgb, rgba, outline)
        except (OSError, ValueError, Image.DecompressionBombError) as exc:
            result = exc
        self._results.put((token, result))

    def _poll(self):
        self._poll_id = None
        try:
            while True:
                token, result = self._results.get_nowait()
                if token is not self._token:
                    continue
                if isinstance(result, Exception):
                    self._message = f"CANNOT OPEN {self._name}\n{result}"
                else:
                    self._accept_result(result)
                    self._needs_fit = True
                self._redraw()
                if self._source is not None:
                    self._notify_change()
                return
        except queue.Empty:
            self._poll_id = self.after(30, self._poll)

    def _accept_result(self, result):
        self._image, self._source, self._outline = result

    # -- view math

    def _view_size(self):
        return max(1, self.winfo_width()), max(1, self.winfo_height())

    def _min_scale(self):
        w, h = self._view_size()
        iw, ih = self._image.size
        return min(w / iw, h / ih, 1.0)

    def _clamp(self):
        """Keep the scale in range and the image in view, allowing a margin past its edges."""
        w, h = self._view_size()
        iw, ih = self._image.size
        self._scale = min(max(self._scale, self._min_scale()), MAX_ZOOM)
        vw, vh = w / self._scale, h / self._scale
        margin = PAN_MARGIN / self._scale
        self._ox = min(max(self._ox, min(0.0, (iw - vw) / 2) - margin),
                       max(iw - vw, (iw - vw) / 2) + margin)
        self._oy = min(max(self._oy, min(0.0, (ih - vh) / 2) - margin),
                       max(ih - vh, (ih - vh) / 2) + margin)

    def _redraw(self):
        self.delete("all")
        w, h = self._view_size()
        if self._image is None:
            self.create_text(w // 2, h // 2, text=self._message, fill=FG, font=FONT,
                             justify="center", width=max(w - 20, 50))
            return
        if self._needs_fit and w > 1:
            self._needs_fit = False
            self._scale = self._min_scale()
            iw, ih = self._image.size
            self._ox = (iw - w / self._scale) / 2
            self._oy = (ih - h / self._scale) / 2
        self._clamp()

        s = self._scale
        iw, ih = self._image.size
        x0, y0 = max(0.0, self._ox), max(0.0, self._oy)
        x1, y1 = min(iw, self._ox + w / s), min(ih, self._oy + h / s)
        if x1 > x0 and y1 > y0:
            size = (max(1, round((x1 - x0) * s)), max(1, round((y1 - y0) * s)))
            if s >= 2:
                part = self._image.resize(size, Image.Resampling.NEAREST, box=(x0, y0, x1, y1))
            else:
                part = self._image.resize(size, Image.Resampling.BILINEAR, box=(x0, y0, x1, y1),
                                          reducing_gap=2.0)
            self._photo = ImageTk.PhotoImage(part, master=self)
            self.create_image(round((x0 - self._ox) * s), round((y0 - self._oy) * s),
                              image=self._photo, anchor="nw")

        if self._outline:
            coords = []
            for u, v in self._outline:
                coords.extend(((u * (iw - 1) - self._ox) * s, (v * (ih - 1) - self._oy) * s))
            self.create_line(*coords, coords[0], coords[1], fill=FG, width=2, joinstyle="round")
            if self._outline_edit:
                for x, y in zip(coords[::2], coords[1::2]):
                    self.create_oval(x - 5, y - 5, x + 5, y + 5, fill=BG, outline=FG, width=2)

        info = self.create_text(8, 8, anchor="nw", fill=FG, font=FONT,
                                text=f"{self._name}  {iw}x{ih}  {s * 100:.0f}%")
        bx0, by0, bx1, by1 = self.bbox(info)
        self.create_rectangle(bx0 - 4, by0 - 2, bx1 + 4, by1 + 2, fill=BG, outline=FG)
        self.tag_raise(info)

    def _image_position(self, event):
        width, height = self._image.size
        x = min(max(self._ox + event.x / self._scale, 0), width - 1)
        y = min(max(self._oy + event.y / self._scale, 0), height - 1)
        return x / max(width - 1, 1), y / max(height - 1, 1)

    def _node_screen_position(self, point):
        width, height = self._image.size
        return ((point[0] * (width - 1) - self._ox) * self._scale,
                (point[1] * (height - 1) - self._oy) * self._scale)

    def _nearest_node(self, event, radius=10):
        nearest = None
        nearest_distance = radius
        for index, point in enumerate(self._outline):
            x, y = self._node_screen_position(point)
            distance = ((event.x - x) ** 2 + (event.y - y) ** 2) ** 0.5
            if distance <= nearest_distance:
                nearest, nearest_distance = index, distance
        return nearest

    def _nearest_edge(self, event, radius=10):
        for index, start in enumerate(self._outline):
            end = self._outline[(index + 1) % len(self._outline)]
            ax, ay = self._node_screen_position(start)
            bx, by = self._node_screen_position(end)
            dx, dy = bx - ax, by - ay
            length_squared = dx * dx + dy * dy
            if not length_squared:
                continue
            t = min(max(((event.x - ax) * dx + (event.y - ay) * dy) / length_squared, 0), 1)
            x, y = ax + t * dx, ay + t * dy
            if ((event.x - x) ** 2 + (event.y - y) ** 2) ** 0.5 <= radius:
                return index, (x, y)
        return None

    def _start_node_edit(self, event):
        if self._image is None:
            return
        node = self._nearest_node(event)
        if node is not None:
            self._drag_node = node
            return
        edge = self._nearest_edge(event) if len(self._outline) >= 3 else None
        if edge is None:
            self._pan_start = (event.x, event.y)
            self.configure(cursor="fleur")
            return
        edge_index, (x, y) = edge
        fake_event = type("Point", (), {"x": x, "y": y})()
        self._outline.insert(edge_index + 1, self._image_position(fake_event))
        self._drag_node = edge_index + 1
        self._notify_change()
        self._redraw()

    def _drag_node_edit(self, event):
        if self._drag_node is not None:
            self._outline[self._drag_node] = self._image_position(event)
            self._notify_change()
            self._redraw()
        elif self._pan_start is not None:
            self._pan(event)

    def _end_left_drag(self, event):
        self._drag_node = None
        self._pan_start = None
        self.configure(cursor="")

    def _remove_node(self, event):
        if len(self._outline) <= 3:
            return
        node = self._nearest_node(event)
        if node is not None:
            del self._outline[node]
            self._notify_change()
            self._redraw()

    def _notify_change(self):
        if self._on_change and self._source is not None:
            self._on_change(self._path, self._source, [list(point) for point in self._outline])

    # -- input

    def scroll(self, event):
        if self._image is None:
            return
        steps = (1 if event.num == 4 else -1) if event.num in (4, 5) else event.delta / 120
        if event.state & 0x1:  # Shift
            self._ox -= steps * WHEEL_PAN / self._scale
        else:
            self._zoom(ZOOM_STEP ** steps, event.x_root - self.winfo_rootx(),
                       event.y_root - self.winfo_rooty())

    def _zoom(self, factor, x, y):
        ix, iy = self._ox + x / self._scale, self._oy + y / self._scale
        self._scale = min(max(self._scale * factor, self._min_scale()), MAX_ZOOM)
        self._ox, self._oy = ix - x / self._scale, iy - y / self._scale
        self._redraw()

    def _start_pan(self, event):
        self._pan_start = (event.x, event.y)
        self.configure(cursor="fleur")

    def _pan(self, event):
        if self._image is None or self._pan_start is None:
            return
        px, py = self._pan_start
        self._pan_start = (event.x, event.y)
        self._ox -= (event.x - px) / self._scale
        self._oy -= (event.y - py) / self._scale
        self._redraw()

    def _end_pan(self, event):
        self._pan_start = None
        self.configure(cursor="")


# ---------------------------------------------------------------- pages

class ProjectView(tk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent)
        self.app = app
        self.projects = Project.list_all()

        tk.Label(self, text="SIGN MODELLER", font=FONT_BIG).pack(anchor="w", padx=24, pady=(24, 4))
        tk.Label(self, text="Select a project or create a new one.").pack(anchor="w", padx=24)
        make_separator(self).pack(fill="x", padx=24, pady=12)

        buttons = tk.Frame(self)
        buttons.pack(fill="x", padx=24, pady=(0, 12))
        make_button(buttons, "NEW PROJECT", self.new_project).pack(side="left")
        make_button(buttons, "OPEN", self.open_selected).pack(side="left", padx=8)

        box = tk.Frame(self, highlightthickness=1, highlightbackground=FG)
        box.pack(fill="both", expand=True, padx=24, pady=(0, 24))
        tk.Label(box, text=f"{'NAME':<42}LAST OPENED", anchor="w").pack(fill="x", padx=6, pady=(6, 0))
        make_separator(box).pack(fill="x", padx=6, pady=4)
        scrollbar = ttk.Scrollbar(box, orient="vertical")
        self.listbox = tk.Listbox(box, relief="flat", bd=0, highlightthickness=0, activestyle="none",
                                  yscrollcommand=scrollbar.set)
        scrollbar.configure(command=self.listbox.yview)
        scrollbar.pack(side="right", fill="y")
        self.listbox.pack(side="left", fill="both", expand=True, padx=6, pady=(0, 6))
        self.listbox.bind("<Double-Button-1>", lambda e: self.open_selected())
        self.listbox.bind("<Return>", lambda e: self.open_selected())

        if self.projects:
            for p in self.projects:
                opened = time.strftime("%Y-%m-%d %H:%M", time.localtime(p.last_opened))
                self.listbox.insert("end", f"{shorten(p.name, 40):<42}{opened}")
            self.listbox.selection_set(0)
            self.listbox.focus_set()
        else:
            self.listbox.insert("end", "No projects yet. Click NEW PROJECT to start.")

    def new_project(self):
        name = PromptDialog(self, "New project", "Project name:").show()
        if not name:
            return
        if not PROJECT_NAME_RE.match(name):
            show_message(self, "Invalid name",
                         "Use letters, digits, spaces, '-' or '_' (max 64 characters).")
            return
        try:
            project = Project.create(name)
        except (OSError, ValueError) as exc:
            show_message(self, "Error", f"Could not create project:\n{exc}")
            return
        self.app.open_project(project)

    def open_selected(self):
        selection = self.listbox.curselection()
        if self.projects and selection:
            self.app.open_project(self.projects[selection[0]])


class ImageGroup(tk.Frame):
    """Titled section showing a slice of one collection's images in a grid."""

    def __init__(self, parent, title, paths, offset, total, loader, blank, width, collapsed, on_toggle,
                 empty_text, selected, on_select, edited_paths, stage_icons, on_stage_toggle,
                 stage_hover_icons, on_thumbnail=None, name_for=None):
        super().__init__(parent)
        self._loader = loader
        self._blank = blank
        self._width = width
        self._on_select = on_select
        self._edited_paths = set(edited_paths)
        self._stage_icons = stage_icons
        self._stage_hover_icons = stage_hover_icons
        self._on_stage_toggle = on_stage_toggle
        self._on_thumbnail = on_thumbnail
        self._name_for = name_for or os.path.basename
        self._stage_buttons = {}
        self._hovered_paths = set()
        self._hovered_buttons = set()
        self._names = {}
        self._thumbs = {}
        self._cells = []
        self._columns = 0
        self._paths = paths
        self._selected = selected
        self._build_after_id = None
        self._retired = False

        mark = "[+]" if collapsed else "[-]"
        count = str(total) if len(paths) in (0, total) else f"{offset + 1}-{offset + len(paths)} OF {total}"
        header = tk.Label(self, text=f"{mark} {title} ({count})", anchor="w", cursor="hand2", padx=6, pady=6)
        header.pack(fill="x")
        header.bind("<Button-1>", lambda e: on_toggle())
        if collapsed:
            return

        self.body = tk.Frame(self)
        self.body.pack(fill="x", padx=6, pady=(0, 6))
        if not paths:
            self._cells = [tk.Label(self.body, text=empty_text)]
        self.layout(width)
        if paths:
            self._build_batch()

    def _build_batch(self):
        self._build_after_id = None
        start = len(self._cells)
        for i in range(start, min(start + GALLERY_BATCH_SIZE, len(self._paths))):
            self._cells.append(self._make_cell(self._paths[i]))
            self._grid(i)
        if len(self._cells) < len(self._paths):
            self._build_after_id = self.after(1, self._build_batch)

    def _cancel_build(self):
        if self._build_after_id is not None:
            self.after_cancel(self._build_after_id)
            self._build_after_id = None

    def retire(self):
        self._cancel_build()
        self._retired = True
        self.pack_forget()

    def dispose_until(self, deadline):
        while self._cells and time.perf_counter() < deadline:
            self._cells.pop().destroy()
        if not self._cells:
            self.destroy()
            return True
        return False

    def destroy(self):
        self._cancel_build()
        super().destroy()

    def set_selected(self, selected):
        self._selected = selected
        for path, label in self._names.items():
            label.configure(fg=BG if path == selected else FG, bg=FG if path == selected else BG)

    def set_edited_paths(self, edited_paths):
        self._edited_paths = set(edited_paths)
        for path, thumb in self._thumbs.items():
            thumb.configure(highlightbackground=FG if path in self._edited_paths else BG)
            self._update_stage_button(path)

    def _update_stage_button(self, path):
        overlay, button = self._stage_buttons[path]
        staged = path in self._edited_paths
        hovered = path in self._hovered_buttons
        icons = self._stage_hover_icons if hovered else self._stage_icons
        button.configure(image=icons[int(staged)], bg=FG if hovered else BG,
                         fg=BG if hovered else FG)
        if staged or path in self._hovered_paths:
            overlay.place(relx=1.0, x=-2, y=2, anchor="ne", width=20, height=20)
            overlay.lift()
        else:
            overlay.place_forget()

    def _image_hover(self, path, event):
        thumb = self._thumbs[path]
        x = event.x_root - thumb.winfo_rootx()
        y = event.y_root - thumb.winfo_rooty()
        if 0 <= x < thumb.winfo_width() and 0 <= y < thumb.winfo_height():
            self._hovered_paths.add(path)
        else:
            self._hovered_paths.discard(path)
        overlay, _ = self._stage_buttons[path]
        button_x = event.x_root - overlay.winfo_rootx()
        button_y = event.y_root - overlay.winfo_rooty()
        if (overlay.winfo_ismapped() and 0 <= button_x < overlay.winfo_width()
                and 0 <= button_y < overlay.winfo_height()):
            self._hovered_buttons.add(path)
        else:
            self._hovered_buttons.discard(path)
        self._update_stage_button(path)

    def _make_cell(self, path):
        cell = tk.Frame(self.body, cursor="arrow")
        thumb = tk.Label(cell, image=self._blank, width=PREVIEW_SIZE, height=PREVIEW_SIZE, compound="center",
                 bd=0, highlightthickness=2,
                 highlightbackground=FG if path in self._edited_paths else BG)
        thumb.pack()
        selected = path == self._selected
        name = tk.Label(cell, text=shorten(self._name_for(path), 9),
                        fg=BG if selected else FG, bg=FG if selected else BG)
        name.pack(pady=(2, 0), fill="x")
        self._names[path] = name
        self._thumbs[path] = thumb
        overlay = tk.Frame(thumb, bg=FG, width=20, height=20, padx=1, pady=1, cursor="hand2")
        overlay.pack_propagate(False)
        button = tk.Button(overlay, image=self._stage_icons[int(path in self._edited_paths)],
                           command=lambda: self._on_stage_toggle(path), bg=BG, fg=FG,
                   activebackground=FG, activeforeground=BG, relief="flat", bd=0,
                           highlightthickness=0, padx=0, pady=0, cursor="hand2")
        button.pack(fill="both", expand=True)
        self._stage_buttons[path] = (overlay, button)
        for widget in (thumb, overlay, button):
            widget.bind("<Enter>", lambda e: self._image_hover(path, e))
            widget.bind("<Leave>", lambda e: self._image_hover(path, e))
        thumb.bind("<Map>", lambda e: self._update_stage_button(path))
        self._update_stage_button(path)
        for widget in (cell, thumb, name):
            widget.bind("<Button-1>", lambda e: self._on_select(path))

        def set_thumb(photo):
            if self._retired or not thumb.winfo_exists():
                return
            if photo is None:
                thumb.configure(text="ERR")
            elif self._on_thumbnail:
                self._on_thumbnail(thumb, photo)
            else:
                thumb.configure(image=photo)

        self._loader.request(path, set_thumb)
        return cell

    def _grid(self, i):
        self._cells[i].grid(row=i // self._columns, column=i % self._columns,
                            padx=CELL_PAD, pady=CELL_PAD, sticky="nw")

    def layout(self, width):
        self._width = width
        columns = max(1, (width - 12) // PREVIEW_CELL_WIDTH)
        if columns == self._columns:
            return
        self._columns = columns
        for i in range(len(self._cells)):
            self._grid(i)


class SignGridPreview(tk.Toplevel):
    """Compare sign dimensions using one physical scale across square grid cells."""

    def __init__(self, parent, signs, on_options_save=None):
        super().__init__(parent)
        self.title("Staged signs preview")
        self.configure(bg=BG)
        self.geometry("900x700")
        self.minsize(280, 300)
        self._signs = signs
        self._project = parent.project
        self._on_options_save = on_options_save
        self._selected_index = None
        self._photos = []
        self._cell_mm = max(max(width, height) for _, _, width, height in signs)
        self._grid_label = tk.Label(self, bg=BG, fg=FG)
        self._grid_label.pack(fill="x", padx=8, pady=8)
        self._options = tk.Frame(self, bg=BG)
        self._options.pack(side="bottom", fill="x", padx=8, pady=8)
        self._entries = {}
        for column, (key, title) in enumerate(
                (("width", "WIDTH (MM)"), ("height", "HEIGHT (MM)"), ("thickness", "THICKNESS (MM)"))):
            tk.Label(self._options, text=title, bg=BG, fg=FG).grid(row=0, column=column, padx=4)
            entry = make_entry(self._options, width=10)
            entry.grid(row=1, column=column, padx=4, pady=4)
            entry.bind("<Return>", lambda event, field=key: self._commit_options(field))
            entry.bind("<FocusOut>", lambda event, field=key: self._commit_options(field))
            self._entries[key] = entry
        self._linked_var = tk.BooleanVar(self)
        self._bolts_var = tk.BooleanVar(self)
        for column, (title, variable, key) in enumerate(
                (("LINK DIMENSIONS", self._linked_var, "linked"),
                 ("POLE BOLTS", self._bolts_var, "bolts")), start=3):
            tk.Checkbutton(self._options, text=title, variable=variable,
                           command=lambda field=key: self._commit_options(field),
                           bg=BG, fg=FG, selectcolor=BG, activebackground=BG,
                           activeforeground=FG).grid(row=1, column=column, padx=4)
        self._options.pack_forget()
        self._details = tk.Label(self, text="Click a sign to edit its options. Changes save automatically.",
                                 bg=BG, fg=FG, anchor="w")
        self._details.pack(side="bottom", fill="x", padx=8, pady=8)
        self._scroll = ScrollFrame(self, on_width=self._draw_grid)
        self._scroll.pack(fill="both", expand=True)
        self._canvas = tk.Canvas(self._scroll.inner, bg=BG, bd=0, highlightthickness=0)
        self._canvas.pack(fill="x")
        self.bind("<Escape>", lambda event: self.destroy())

    def _draw_grid(self, width):
        self._cell_mm = max(max(w, h) for _, _, w, h in self._signs)
        self._grid_label.configure(text=f"GRID CELL: {self._cell_mm:g} x {self._cell_mm:g} MM")
        cell = min(200, max(width, 1))
        columns = max(1, width // cell)
        rows = math.ceil(len(self._signs) / columns)
        scale = cell / self._cell_mm
        self._canvas.delete("all")
        self._photos.clear()
        self._canvas.configure(height=rows * cell)
        for index, (path, image, width_mm, height_mm) in enumerate(self._signs):
            x, y = (index % columns) * cell, (index // columns) * cell
            size = max(1, round(width_mm * scale)), max(1, round(height_mm * scale))
            photo = ImageTk.PhotoImage(image.resize(size, Image.Resampling.LANCZOS), master=self)
            self._photos.append(photo)
            item = self._canvas.create_image(x + cell / 2, y + cell / 2, image=photo)
            details = f"{self._project.sign_name(path)}  |  {width_mm:g} x {height_mm:g} MM"
            self._canvas.tag_bind(item, "<Enter>",
                                  lambda event, text=details: self._details.configure(text=text))
            self._canvas.tag_bind(item, "<Button-1>",
                                  lambda event, selected=index: self._select_sign(selected))
        for column in range(columns + 1):
            self._canvas.create_line(column * cell, 0, column * cell, rows * cell, fill=FG)
        for row in range(rows + 1):
            self._canvas.create_line(0, row * cell, columns * cell, row * cell, fill=FG)

    def _select_sign(self, index):
        focused = self.focus_get()
        for field, entry in self._entries.items():
            if focused == entry and self._selected_index is not None:
                self._commit_options(field)
                break
        self._selected_index = index
        self._options.pack(side="bottom", fill="x", padx=8, pady=8, before=self._scroll)
        self._reset_options()

    def _reset_options(self):
        path, _, width, height = self._signs[self._selected_index]
        thickness, bolts = self._project.settings_for(path)
        linked = self._project.data["dimensions"][path]["linked"]
        for key, value in (("width", width), ("height", height), ("thickness", thickness)):
            self._entries[key].delete(0, "end")
            self._entries[key].insert(0, f"{value:g}")
        self._linked_var.set(linked)
        self._bolts_var.set(bolts)
        self._details.configure(text=f"{self._project.sign_name(path)}  |  Changes save automatically")

    def _commit_options(self, field):
        if self._selected_index is None:
            return
        path, image, old_width, old_height = self._signs[self._selected_index]
        try:
            width, height, thickness = (float(self._entries[key].get())
                                        for key in ("width", "height", "thickness"))
            if not all(math.isfinite(value) for value in (width, height, thickness)):
                raise ValueError("Dimensions and thickness must be finite numbers.")
            if self._linked_var.get() and field in ("width", "height"):
                if field == "width":
                    height = width * old_height / old_width
                else:
                    width = height * old_width / old_height
            elif self._linked_var.get() and field == "linked":
                height = width * image.height / image.width
            if not (MIN_SIGN_DIMENSION <= width <= MAX_SIGN_DIMENSION
                    and MIN_SIGN_DIMENSION <= height <= MAX_SIGN_DIMENSION
                    and MIN_SIGN_THICKNESS <= thickness <= MAX_SIGN_THICKNESS):
                raise ValueError("Dimensions or thickness are outside the allowed range.")
        except ValueError as exc:
            self._reset_options()
            show_message(self, "Invalid sign options", str(exc))
            return
        linked, bolts = self._linked_var.get(), self._bolts_var.get()
        previous_dimensions = copy.deepcopy(self._project.data["dimensions"][path])
        previous_settings = copy.deepcopy(self._project.data["sign_settings"].get(path))
        if ((width, height, linked) == (old_width, old_height, previous_dimensions["linked"])
                and (thickness, bolts) == self._project.settings_for(path)):
            return
        self._project.set_dimensions(path, width, height, linked)
        self._project.set_thickness(path, thickness)
        self._project.set_show_bolts(path, bolts)
        try:
            if self._on_options_save:
                saved = self._on_options_save(path)
            else:
                self._project.save()
                saved = True
        except OSError as exc:
            show_message(self, "Save failed", f"Could not save project:\n{exc}")
            saved = False
        if not saved:
            self._project.data["dimensions"][path] = previous_dimensions
            if previous_settings is None:
                self._project.data["sign_settings"].pop(path, None)
            else:
                self._project.data["sign_settings"][path] = previous_settings
            self._reset_options()
            return
        self._signs[self._selected_index] = (path, image, width, height)
        self._reset_options()
        self._draw_grid(self._scroll.canvas.winfo_width())


class ImagePanel(tk.Frame):
    def __init__(self, parent, project, loader, on_select, before_project_write=None,
                 on_stage_change=None, on_stage_add=None, on_options_save=None, before_render=None):
        super().__init__(parent)
        self.project = project
        self.loader = loader
        self._on_select = on_select
        self._before_project_write = before_project_write
        self._on_stage_change = on_stage_change
        self._on_stage_add = on_stage_add
        self._on_options_save = on_options_save
        self._before_render = before_render
        self._selected = None
        self._collapsed = set()
        self._groups = []
        self._retired_groups = deque()
        self._cleanup_after_id = None
        self._all_sections = []
        self._search_names = {}
        self._search_after_id = None
        self._applied_query = None
        self._sections = []
        self._pages = [[]]
        self._page = 0
        self._width = 0
        self._blank = tk.PhotoImage(master=self, width=PREVIEW_SIZE, height=PREVIEW_SIZE)
        self._staging_blank = tk.PhotoImage(master=self, width=STAGING_PREVIEW_SIZE, height=STAGING_PREVIEW_SIZE)
        self._stage_icons = []
        self._stage_hover_icons = []
        minus = ((4, 9), (13, 9))
        plus = ((9, 4), (9, 13))
        for name, strokes in (("add", (minus, plus)), ("remove", (minus,))):
            icon = load_control_icon(name, 18, strokes)
            inverted = ImageOps.invert(icon.convert("RGB")).convert("RGBA")
            inverted.putalpha(icon.getchannel("A"))
            self._stage_icons.append(ImageTk.PhotoImage(icon, master=self))
            self._stage_hover_icons.append(ImageTk.PhotoImage(inverted, master=self))

        actions = (("ADD IMAGES", self.add_images), ("ADD FOLDER", self.add_folder),
                   ("FETCH FROM WEB", self.fetch_from_web))

        self.toolbar = tk.Frame(self)
        row = tk.Frame(self.toolbar)
        row.pack(fill="x", padx=8, pady=8)
        for text, command in actions:
            make_button(row, text, command).pack(side="left", padx=(0, 6))
        row = tk.Frame(self.toolbar)
        row.pack(fill="x", padx=8, pady=(0, 8))
        tk.Label(row, text="SEARCH").pack(side="left", padx=(0, 6))
        self._search_var = tk.StringVar(self)
        self.search_entry = make_entry(row, textvariable=self._search_var)
        self.search_entry.pack(side="left", fill="x", expand=True, ipady=3)
        self.search_entry.bind("<Escape>", lambda e: self._clear_search())
        make_button(row, "CLEAR", self._clear_search).pack(side="left", padx=(6, 0))
        make_separator(self.toolbar, visible=False).pack(fill="x")

        self.empty = tk.Frame(self)
        tk.Label(self.empty, text="NO IMAGES IN PROJECT").pack(pady=(0, 16))
        for text, command in actions:
            make_button(self.empty, text, command, width=20).pack(pady=4)

        self.footer = tk.Frame(self)
        make_separator(self.footer, visible=False).pack(fill="x")
        row = tk.Frame(self.footer)
        row.pack(fill="x", padx=8, pady=8)
        make_button(row, "< PREV", lambda: self._go_to(self._page - 1)).pack(side="left")
        make_button(row, "NEXT >", lambda: self._go_to(self._page + 1)).pack(side="right")
        self.page_label = tk.Label(row)
        self.page_label.pack(side="left", expand=True)

        make_separator(self.footer).pack(fill="x")
        tk.Label(self.footer, text="STAGING AREA", anchor="w").pack(fill="x", padx=8, pady=(6, 2))
        self._staged_rows = {}
        self.staging_scroll = ScrollFrame(self.footer, on_width=self._on_staging_width, fade_images=True)
        self.staging_scroll.canvas.configure(height=3 * (PREVIEW_SIZE + 8))
        self.staging_scroll.pack(fill="x", padx=8)
        make_separator(self.footer, visible=False).pack(fill="x")
        export_row = tk.Frame(self.footer)
        export_row.pack(fill="x", padx=8, pady=6)
        axis_row = tk.Frame(export_row)
        axis_row.pack(fill="x")
        tk.Label(axis_row, text="UP-AXIS").pack(side="left", padx=(0, 6))
        self._up_axis_var = tk.StringVar(self, value=self.project.data["export_up_axis"])
        self._up_axis_buttons = []
        for axis in ("X", "Y", "Z", "-X", "-Y", "-Z"):
            button = tk.Radiobutton(axis_row, text=axis, value=axis, variable=self._up_axis_var,
                                    command=self._up_axis_changed, indicatoron=False, width=3,
                                    bg=BG, fg=FG, selectcolor=FG, activebackground=FG,
                                    activeforeground=BG, relief="flat", bd=1, highlightthickness=1,
                                    highlightbackground=FG, cursor="hand2")
            button.pack(side="left", padx=(0, 2))
            self._up_axis_buttons.append(button)
        export_actions = tk.Frame(export_row)
        export_actions.pack(fill="x", pady=(6, 0))
        make_button(export_actions, "EXPORT GLB", self.export_edited).pack(side="right")
        make_button(export_actions, "PREVIEW", self.preview_edited).pack(side="right", padx=(0, 6))
        modeldesk_actions = tk.Frame(export_row)
        modeldesk_actions.pack(fill="x", pady=(6, 0))
        make_button(modeldesk_actions, "EXPORT MODELDESK", self.export_modeldesk).pack(side="right")
        self._style_up_axis()
        self._edited_paths = []

        self.scroll = ScrollFrame(self, on_width=self._on_width, fade_images=True)
        self._search_trace = self._search_var.trace_add("write", self._schedule_search)
        self.refresh()

    def destroy(self):
        self._cancel_search()
        if self._cleanup_after_id is not None:
            self.after_cancel(self._cleanup_after_id)
        self._search_var.trace_remove("write", self._search_trace)
        super().destroy()

    def _on_width(self, width):
        self._width = width
        for group in self._groups:
            group.layout(width)

    def request(self, path, callback):
        composition = self.project.composition_for(path)
        if composition:
            self.loader.request(path, callback, composition, self.project.shape_for(path))
        else:
            self.loader.request(path, callback)

    def _style_up_axis(self):
        current = self._up_axis_var.get()
        for button in self._up_axis_buttons:
            button.configure(fg=BG if button.cget("value") == current else FG)

    def _up_axis_changed(self):
        self.project.data["export_up_axis"] = self._up_axis_var.get()
        self._style_up_axis()
        if self._on_stage_change:
            self._on_stage_change()

    def _toggle_export(self, path, var):
        if var.get():
            if path in self.project.export_excluded:
                self.project.export_excluded.remove(path)
        elif path not in self.project.export_excluded:
            self.project.export_excluded.append(path)
        if self._on_stage_change:
            self._on_stage_change()

    def refresh_edited_state(self):
        self._up_axis_var.set(self.project.data["export_up_axis"])
        self._style_up_axis()
        edited = set(self.project.edited_images)
        for group in self._groups:
            group.set_edited_paths(edited)
        self._edited_paths = sorted(edited, key=str.lower)
        for child in self.staging_scroll.inner.winfo_children():
            child.destroy()
        self._staged_rows = {}
        for path in self._edited_paths:
            self._make_staged_row(path)
        self._on_staging_width(self.staging_scroll.canvas.winfo_width())

    def _make_staged_row(self, path):
        row = tk.Frame(self.staging_scroll.inner, bg=BG, cursor="arrow")
        row.pack(fill="x", pady=2)
        row.columnconfigure(2, weight=1)
        export_var = tk.BooleanVar(row, value=path not in self.project.export_excluded)
        check = tk.Checkbutton(row, variable=export_var,
                               command=lambda: self._toggle_export(path, export_var),
                               bg=BG, fg=FG, activebackground=BG, activeforeground=FG,
                               selectcolor=BG, relief="flat", bd=0, highlightthickness=0,
                               cursor="hand2")
        check._var = export_var
        check.grid(row=0, column=0, sticky="w", padx=(0, 4))
        thumb = tk.Label(row, image=self._staging_blank, width=STAGING_PREVIEW_SIZE, height=STAGING_PREVIEW_SIZE,
                         bg=BG, bd=0)
        thumb.grid(row=0, column=1, sticky="w")
        name = tk.Label(row, text=self.project.sign_name(path), bg=BG, fg=FG,
                        width=1, anchor="w", justify="left")
        name.grid(row=0, column=2, sticky="ew", padx=8)
        outline = tk.Frame(row, bg=FG, width=20, height=20, padx=1, pady=1, cursor="hand2")
        outline.pack_propagate(False)
        outline.grid(row=0, column=3, sticky="e")
        button = tk.Button(outline, image=self._stage_icons[1], command=lambda: self.toggle_staged(path),
                           bg=BG, fg=FG, activebackground=FG, activeforeground=BG,
                           relief="flat", bd=0, highlightthickness=0, padx=0, pady=0, cursor="hand2")
        button.pack(fill="both", expand=True)
        for widget in (outline, button):
            widget.bind("<Enter>", lambda e: self._style_staging_remove(button, True))
            widget.bind("<Leave>", lambda e: self._style_staging_remove(button, False))
        for widget in (row, thumb, name):
            widget.bind("<Button-1>", lambda e: self._open_staged(path))
        self._staged_rows[path] = (row, thumb, name, outline, button)

        def set_thumb(photo):
            if not thumb.winfo_exists():
                return
            if photo is not None:
                image = ImageTk.getimage(photo)
                image.thumbnail((STAGING_PREVIEW_SIZE, STAGING_PREVIEW_SIZE), Image.Resampling.LANCZOS)
                photo = ImageTk.PhotoImage(image, master=thumb)
            thumb._photo = photo
            thumb.configure(image=photo if photo is not None else self._staging_blank,
                            text="ERR" if photo is None else "", compound="center")
            if photo is not None:
                self.staging_scroll.set_thumbnail(thumb, photo)

        self.request(path, set_thumb)

    def _on_staging_width(self, width):
        for _, _, name, _, _ in self._staged_rows.values():
            name.configure(wraplength=max(40, width - STAGING_PREVIEW_SIZE - 80))

    def _style_staging_remove(self, button, hovered):
        icons = self._stage_hover_icons if hovered else self._stage_icons
        button.configure(image=icons[1], bg=FG if hovered else BG, fg=BG if hovered else FG)

    def toggle_staged(self, path):
        path = os.path.abspath(path)
        adding = path not in self.project.edited_images
        if not adding:
            self.project.edited_images.remove(path)
            if path in self.project.export_excluded:
                self.project.export_excluded.remove(path)
        else:
            self.project.edited_images.append(path)
            if self._on_stage_add and not self._on_stage_add():
                self.project.edited_images.remove(path)
                return
        self.refresh_edited_state()
        if self._on_stage_change and not (adding and self._on_stage_add):
            self._on_stage_change()

    def _open_staged(self, path):
        if self._search_after_id is not None:
            self._apply_search()
        if self._applied_query and not any(path in section[2] for section in self._sections):
            self._clear_search()
        for page, chunks in enumerate(self._pages):
            if any(path in section[2][start:end] for section, start, end in chunks):
                self._go_to(page)
                self.select(path)
                return
        self.select(path)

    def _export_paths(self):
        excluded = set(self.project.export_excluded)
        return [path for path in self.project.edited_images if path not in excluded]

    def preview_edited(self):
        if self._before_render and not self._before_render():
            return
        paths = self._export_paths()
        if not paths:
            show_message(self, "Nothing to preview", "No staged signs are selected for export.")
            return
        signs = []
        for path in paths:
            try:
                image = self.project.load_sign(path)
                outline = self.project.shape_for(path)
                if not outline or len(outline) < 3:
                    outline = sign_model.extract_outline(image)
                if len(outline) < 3:
                    raise ValueError("The sign outline needs at least three nodes.")
                points = np.asarray(outline, dtype=np.float64)
                if not np.all(np.isfinite(points)) or np.any(np.ptp(points, axis=0) <= 0):
                    raise ValueError("The sign outline must have finite coordinates and nonzero dimensions.")
                width_mm, height_mm, _ = self.project.dimensions_for(path, outline, image.size)
                pixels = [(u * image.width, v * image.height) for u, v in outline]
                mask = Image.new("L", image.size)
                ImageDraw.Draw(mask).polygon(pixels, fill=255)
                image = Image.composite(image, Image.new("RGBA", image.size), mask)
                bounds = (min(x for x, _ in pixels), min(y for _, y in pixels),
                          max(x for x, _ in pixels), max(y for _, y in pixels))
                cropped = image.transform(
                    (max(1, math.ceil(bounds[2] - bounds[0])),
                     max(1, math.ceil(bounds[3] - bounds[1]))),
                    Image.Transform.EXTENT, bounds, Image.Resampling.BICUBIC)
                signs.append((path, cropped, width_mm, height_mm))
            except (OSError, ValueError, RuntimeError, Image.DecompressionBombError) as exc:
                show_message(self, "Preview failed", f"Could not preview {self.project.sign_name(path)}:\n{exc}")
                return
        SignGridPreview(self, signs, on_options_save=self._on_options_save)

    def export_edited(self):
        self._export_staged(modeldesk=False)

    def export_modeldesk(self):
        self._export_staged(modeldesk=True)

    def _export_staged(self, modeldesk):
        if self._before_render and not self._before_render():
            return
        paths = self._export_paths()
        if not paths:
            show_message(self, "Nothing to export", "No staged signs are selected for export.")
            return
        if modeldesk:
            destination = os.path.join(self.project.path, "models_model_desk")
        else:
            destination = filedialog.askdirectory(parent=self, title="Export staged GLB signs to",
                                                  mustexist=True)
            if not destination:
                return

        used_names = set()
        replace_all = False
        exported = 0
        skipped = 0
        for path in paths:
            stem = self.project.sign_name(path)
            if modeldesk:
                stem = stem.partition(".")[0]
            elif not self.project.composition_for(path):
                stem = os.path.splitext(stem)[0]
            stem = re.sub(r"[^A-Za-z0-9._-]+", "_", stem).strip("._") or "sign"
            unique_stem = stem
            suffix = 2
            while unique_stem.lower() in used_names:
                unique_stem = f"{stem}_{suffix}"
                suffix += 1
            used_names.add(unique_stem.lower())
            target_name = f"${unique_stem}" if modeldesk else f"{unique_stem}.glb"
            target = os.path.join(destination, target_name)

            if os.path.exists(target) and not replace_all:
                kind = "Modeldesk folder" if modeldesk else "GLB file"
                choice = ExportConflictDialog(self, target_name, kind).show()
                if choice == "cancel":
                    break
                if choice == "skip":
                    skipped += 1
                    continue
                replace_all = choice == "replace_all"

            try:
                image = self.project.load_sign(path)
                outline = self.project.shape_for(path)
                if not outline or len(outline) < 3:
                    outline = sign_model.extract_outline(image)
                width_mm, height_mm, _ = self.project.dimensions_for(path, outline, image.size)
                thickness, show_bolts = self.project.settings_for(path)
                if modeldesk:
                    modeldesk_export.export_sign_package(
                        target, image, outline, thickness, width_mm, height_mm, show_bolts)
                else:
                    sign_model.export_sign_glb(
                        target, image, outline, thickness, width_mm, height_mm, show_bolts,
                        self.project.data["export_up_axis"])
                exported += 1
            except (OSError, ValueError, RuntimeError, Image.DecompressionBombError) as exc:
                show_message(self, "Export failed", f"Could not export {self.project.sign_name(path)}:\n{exc}")
                return

        kind = "Modeldesk package(s)" if modeldesk else "GLB model(s)"
        show_message(self, "Export complete", f"Exported {exported} {kind}; skipped {skipped}.",
                     destination)

    def select(self, path):
        if path == self._selected:
            return
        if self._on_select(path) is False:
            return
        self._selected = path
        for group in self._groups:
            group.set_selected(path)

    def _toggle(self, key):
        if key in self._collapsed:
            self._collapsed.discard(key)
        else:
            self._collapsed.add(key)
        self._paginate()
        page = next(i for i, chunks in enumerate(self._pages) if any(s[0] == key for s, _, _ in chunks))
        self._go_to(page)

    def _paginate(self):
        """Split sections into pages of IMAGES_PER_PAGE as (section, start, end) chunks."""
        pages = [[]]
        count = 0
        for section in self._sections:
            key, _, paths, _ = section
            if key in self._collapsed or not paths:
                pages[-1].append((section, 0, 0))
                continue
            start = 0
            while start < len(paths):
                if count == IMAGES_PER_PAGE:
                    pages.append([])
                    count = 0
                end = min(len(paths), start + IMAGES_PER_PAGE - count)
                pages[-1].append((section, start, end))
                count += end - start
                start = end
        self._pages = pages

    def _go_to(self, page):
        if not 0 <= page < len(self._pages):
            return
        self._page = page
        self._render_page()

    def _clear_gallery(self):
        for child in self.scroll.inner.pack_slaves():
            if isinstance(child, ImageGroup):
                child.retire()
                self._retired_groups.append(child)
            else:
                child.destroy()
        self.scroll.clear_thumbnails()
        self._groups = []
        if self._retired_groups and self._cleanup_after_id is None:
            self._cleanup_after_id = self.after(1, self._clean_gallery)

    def _clean_gallery(self):
        self._cleanup_after_id = None
        deadline = time.perf_counter() + GALLERY_CLEANUP_BUDGET_S
        while self._retired_groups and time.perf_counter() < deadline:
            if not self._retired_groups[0].dispose_until(deadline):
                break
            self._retired_groups.popleft()
        if self._retired_groups:
            self._cleanup_after_id = self.after(1, self._clean_gallery)

    def _render_page(self):
        self._clear_gallery()
        if not self._sections:
            tk.Label(self.scroll.inner, text="NO MATCHING IMAGES").pack(padx=8, pady=16)
        for i, ((key, title, paths, empty_text), start, end) in enumerate(self._pages[self._page]):
            if i:
                make_separator(self.scroll.inner).pack(fill="x")
            group = ImageGroup(self.scroll.inner, title, paths[start:end], start, len(paths), self,
                               self._blank, self._width, key in self._collapsed,
                               lambda k=key: self._toggle(k), empty_text, self._selected, self.select,
                               self.project.edited_images, self._stage_icons, self.toggle_staged,
                               self._stage_hover_icons, self.scroll.set_thumbnail, self.project.sign_name)
            group.pack(fill="x")
            self._groups.append(group)
        self.scroll.canvas.yview_moveto(0)
        self.page_label.configure(text=f"PAGE {self._page + 1} / {len(self._pages)}")

    def refresh(self):
        self.toolbar.pack_forget()
        self.footer.pack_forget()
        self.scroll.pack_forget()
        self.empty.place_forget()

        self._cancel_search()
        self._applied_query = None
        self._all_sections = []
        self._search_names = {}
        if not (self.project.images or self.project.folders or self.project.data["compositions"]):
            self._clear_gallery()
            self._sections = []
            self._pages = [[]]
            self._page = 0
            self.empty.place(relx=0.5, rely=0.5, anchor="center")
            return

        self.toolbar.pack(fill="x")
        self.footer.pack(side="bottom", fill="x")
        self.scroll.pack(fill="both", expand=True)

        if self.project.data["compositions"]:
            self._all_sections.append(("compositions", "LAYERED SIGNS",
                                       list(self.project.data["compositions"]), "(none)"))
        if self.project.images:
            self._all_sections.append(("", "IMAGES", list(self.project.images), "(none)"))
        for folder in self.project.folders:
            self._all_sections.append((folder, f"FOLDER {shorten_left(folder, 60)}", list_folder_images(folder),
                                   "(folder is empty or missing)"))
        self._search_names = {path: self.project.sign_name(path).casefold()
                              for _, _, paths, _ in self._all_sections for path in paths}
        self._apply_search(reset_page=False)
        self.refresh_edited_state()

    def _cancel_search(self):
        if self._search_after_id is not None:
            self.after_cancel(self._search_after_id)
            self._search_after_id = None

    def _schedule_search(self, *args):
        self._cancel_search()
        self._search_after_id = self.after(SEARCH_DELAY_MS, self._apply_search)

    def _clear_search(self):
        self._search_var.set("")
        self._apply_search()

    def _apply_search(self, *, reset_page=True):
        self._cancel_search()
        query = self._search_var.get().strip().casefold()
        if not self._all_sections or query == self._applied_query:
            return
        self._applied_query = query
        self._sections = []
        for key, title, paths, empty_text in self._all_sections:
            matches = [path for path in paths if query in self._search_names[path]] if query else paths
            if matches or not query:
                self._sections.append((key, title, matches, empty_text))
        self._paginate()
        self._page = 0 if reset_page else min(self._page, len(self._pages) - 1)
        self._render_page()

    def _save_and_refresh(self, change):
        if self._before_project_write and not self._before_project_write():
            return
        try:
            change()
        except OSError as exc:
            show_message(self, "Error", f"Could not save project:\n{exc}")
        self.refresh()

    def add_images(self):
        patterns = " ".join(f"*{ext}" for ext in IMAGE_EXTS)
        paths = filedialog.askopenfilenames(parent=self, title="Add images",
                                            filetypes=[("Images", patterns), ("All files", "*.*")])
        if paths:
            self._save_and_refresh(lambda: self.project.add_images(paths))

    def add_folder(self):
        folder = filedialog.askdirectory(parent=self, title="Add folder", mustexist=True)
        if folder:
            self._save_and_refresh(lambda: self.project.add_folder(folder))

    def fetch_from_web(self):
        dest = WebFetchDialog(self, self.project).show()
        if dest:
            self._save_and_refresh(lambda: self.project.add_folder(dest))


class Open3DPreview(tk.Frame):
    """Render a UV-textured Open3D scene into the Tk preview at a reduced update rate."""

    def __init__(self, parent, thickness=DEFAULT_SIGN_THICKNESS, on_thickness_change=None,
                 on_dimensions_change=None, show_bolts=True, on_bolts_change=None):
        super().__init__(parent, bg=BG)
        self._thickness = min(max(float(thickness), MIN_SIGN_THICKNESS), MAX_SIGN_THICKNESS)
        self._on_thickness_change = on_thickness_change
        self._on_dimensions_change = on_dimensions_change
        self._show_bolts = bool(show_bolts)
        self._on_bolts_change = on_bolts_change
        self._width_mm = DEFAULT_SIGN_WIDTH
        self._height_mm = DEFAULT_SIGN_WIDTH
        self._linked = True
        self._aspect_ratio = 1.0
        controls = tk.Frame(self, bg=BG)
        controls.pack(fill="x", padx=8, pady=6)
        tk.Label(controls, text="WIDTH (MM)", bg=BG, fg=FG).grid(row=0, column=0, sticky="w", pady=(0, 4))
        self._width_entry = make_entry(controls, width=8, justify="right")
        self._width_entry.grid(row=1, column=0, sticky="ew", ipady=3)
        self._width_entry.bind("<Return>", lambda e: self._commit_dimension("width"))
        self._width_entry.bind("<FocusOut>", lambda e: self._commit_dimension("width"))
        self._link_icons = []
        left = ((11, 8), (6, 8), (4, 10), (4, 14), (6, 16), (11, 16))
        right = ((13, 8), (18, 8), (20, 10), (20, 14), (18, 16), (13, 16))
        connector = ((8, 12), (16, 12))
        for name, strokes in (("unlink", (left, right)), ("link", (left, right, connector))):
            icon = load_control_icon(name, 24, strokes)
            icon = Image.alpha_composite(Image.new("RGBA", icon.size, BG), icon)
            self._link_icons.append(ImageTk.PhotoImage(icon, master=self))
        self._link_tooltip = None
        self._link_button = tk.Button(
            controls, image=self._link_icons[1], command=self._toggle_link,
            width=28, height=28, padx=0, pady=0, bg=BG, fg=FG,
            activebackground=BG, activeforeground=FG, relief="flat", bd=0,
            highlightthickness=1, highlightbackground=FG, highlightcolor=FG,
            cursor="hand2")
        self._link_button.bind("<Enter>", self._show_link_tooltip)
        self._link_button.bind("<Leave>", self._hide_link_tooltip)
        self._link_button.bind("<ButtonPress-1>", self._hide_link_tooltip)
        self._link_button.grid(row=1, column=1, padx=6)
        tk.Label(controls, text="HEIGHT (MM)", bg=BG, fg=FG).grid(row=0, column=2, sticky="w", pady=(0, 4))
        self._height_entry = make_entry(controls, width=8, justify="right")
        self._height_entry.grid(row=1, column=2, sticky="ew", ipady=3)
        self._height_entry.bind("<Return>", lambda e: self._commit_dimension("height"))
        self._height_entry.bind("<FocusOut>", lambda e: self._commit_dimension("height"))
        tk.Label(controls, text="THICKNESS (MM)", bg=BG, fg=FG).grid(
            row=0, column=3, sticky="w", padx=(8, 0), pady=(0, 4))
        self._thickness_entry = make_entry(controls, width=8, justify="right")
        self._thickness_entry.grid(row=1, column=3, sticky="ew", padx=(8, 0), ipady=3)
        self._set_thickness_text()
        self._set_dimension_text()
        self._thickness_entry.bind("<Return>", self._commit_thickness)
        self._thickness_entry.bind("<FocusOut>", self._commit_thickness)
        self._bolts_var = tk.BooleanVar(self, value=self._show_bolts)
        tk.Checkbutton(controls, text="POLE BOLTS", variable=self._bolts_var,
                   command=self._toggle_bolts, bg=BG, fg=FG, activebackground=BG,
                   activeforeground=FG, selectcolor=BG, relief="flat", bd=0,
                   highlightthickness=0).grid(row=1, column=4, padx=(10, 0))
        self._canvas = tk.Canvas(self, bg=BG, bd=0, highlightthickness=0)
        self._canvas.pack(fill="both", expand=True)
        self._canvas.bind("<Configure>", self._resize_preview)
        self._image = None
        self._outline = None
        self._frame = None
        self._photo = None
        self._after_id = None
        self._camera_after_id = None
        self._error = None
        self._o3d = None
        self._renderer = None
        self._scene = None
        self._reset_camera = True
        self._drag_origin = None
        self._orbit_yaw = math.atan2(0.6, 2.8)
        self._orbit_pitch = math.atan2(0.8, math.hypot(0.6, 2.8))
        self._camera_distance = 1500.0 / sign_model.MM_PER_3D_UNIT
        self._max_camera_distance = 50000.0 / sign_model.MM_PER_3D_UNIT
        self._canvas.create_text(20, 20, anchor="nw", fill=FG, font=FONT, text="SELECT AN IMAGE TO PREVIEW")
        self._canvas.bind("<ButtonPress-1>", self._start_orbit)
        self._canvas.bind("<B1-Motion>", self._orbit)
        self._canvas.bind("<ButtonRelease-1>", lambda e: setattr(self, "_drag_origin", None))

    def _set_thickness_text(self):
        self._thickness_entry.delete(0, "end")
        self._thickness_entry.insert(0, f"{self._thickness:.3f}")

    def _commit_thickness(self, event=None):
        try:
            value = float(self._thickness_entry.get().strip())
        except ValueError:
            self._set_thickness_text()
            return
        if not math.isfinite(value) or not MIN_SIGN_THICKNESS <= value <= MAX_SIGN_THICKNESS:
            self._set_thickness_text()
            return
        changed = not math.isclose(value, self._thickness)
        self._thickness = value
        self._set_thickness_text()
        if not changed:
            return
        if self._on_thickness_change:
            self._on_thickness_change(value)
        if self._image is not None:
            self.request(self._image, self._outline)

    def _toggle_bolts(self):
        self._show_bolts = bool(self._bolts_var.get())
        if self._on_bolts_change:
            self._on_bolts_change(self._show_bolts)
        if self._image is not None:
            self.request(self._image, self._outline)

    def _set_dimension_text(self):
        self._width_entry.delete(0, "end")
        self._width_entry.insert(0, f"{self._width_mm:.1f}")
        self._height_entry.delete(0, "end")
        self._height_entry.insert(0, f"{self._height_mm:.1f}")
        self._link_button.configure(image=self._link_icons[int(self._linked)])
        self._hide_link_tooltip()

    def _show_link_tooltip(self, event=None):
        self._hide_link_tooltip()
        self._link_tooltip = tk.Toplevel(self._link_button)
        self._link_tooltip.overrideredirect(True)
        self._link_tooltip.configure(bg=FG, padx=1, pady=1)
        text = "Dimensions linked" if self._linked else "Dimensions unlinked"
        tk.Label(self._link_tooltip, text=text, bg=BG, fg=FG, padx=6, pady=4).pack()
        x = self._link_button.winfo_rootx()
        y = self._link_button.winfo_rooty() + self._link_button.winfo_height() + 4
        self._link_tooltip.geometry(f"+{x}+{y}")

    def _hide_link_tooltip(self, event=None):
        if self._link_tooltip is not None:
            self._link_tooltip.destroy()
            self._link_tooltip = None

    def _commit_dimension(self, axis):
        entry = self._width_entry if axis == "width" else self._height_entry
        try:
            value = float(entry.get().strip())
        except ValueError:
            self._set_dimension_text()
            return
        if not math.isfinite(value) or not MIN_SIGN_DIMENSION <= value <= MAX_SIGN_DIMENSION:
            self._set_dimension_text()
            return
        if axis == "width":
            self._width_mm = value
            if self._linked:
                self._height_mm = value * self._aspect_ratio
        else:
            self._height_mm = value
            if self._linked:
                self._width_mm = value / self._aspect_ratio
        self._aspect_ratio = self._height_mm / self._width_mm
        self._set_dimension_text()
        self._dimensions_changed()

    def _toggle_link(self):
        self._linked = not self._linked
        self._aspect_ratio = self._height_mm / self._width_mm
        self._set_dimension_text()
        self._dimensions_changed()

    def _dimensions_changed(self):
        if self._on_dimensions_change:
            self._on_dimensions_change(self._width_mm, self._height_mm, self._linked)
        if self._image is not None:
            self._reset_camera = True
            self.request(self._image, self._outline)

    def _initialize(self):
        try:
            import open3d as o3d

            renderer = o3d.visualization.rendering.OffscreenRenderer(MODEL_PREVIEW_SIZE, MODEL_PREVIEW_SIZE)
            scene = renderer.scene
            scene.set_background(np.asarray([0.0, 0.0, 0.0, 1.0], dtype=np.float32))
            self._o3d = o3d
            self._renderer, self._scene = renderer, scene
        except (ImportError, OSError, RuntimeError, AttributeError) as exc:
            self._error = str(exc)
            self._show_message(f"3D PREVIEW UNAVAILABLE\n{self._error}")

    def request(self, image, outline, width_mm=None, height_mm=None, linked=None,
                thickness=None, show_bolts=None, preserve_camera=False):
        image_changed = image is not self._image
        if image is not self._image and not preserve_camera:
            self._reset_camera = True
        self._image = image
        self._outline = [list(point) for point in outline]
        if width_mm is not None and height_mm is not None:
            if not image_changed and (width_mm != self._width_mm or height_mm != self._height_mm):
                self._reset_camera = True
            self._width_mm = width_mm
            self._height_mm = height_mm
            self._linked = bool(linked)
            self._aspect_ratio = height_mm / width_mm
            self._set_dimension_text()
        if thickness is not None:
            self._thickness = thickness
            self._set_thickness_text()
        if show_bolts is not None:
            self._show_bolts = bool(show_bolts)
            self._bolts_var.set(self._show_bolts)
        if self._after_id is None:
            self._after_id = self.after(350, self._render)

    def _render(self):
        self._after_id = None
        if self._image is None or len(self._outline or []) < 3:
            self._show_message("NO VALID SIGN OUTLINE")
            return
        if self._scene is None and not self._error:
            self._initialize()
        if self._error or self._scene is None:
            return
        try:
            o3d = self._o3d
            front, back, sides, texture = sign_model.create_extruded_meshes(
                self._image, self._outline, depth=self._thickness,
                width_mm=self._width_mm, height_mm=self._height_mm)
            scene = self._scene
            reset_camera = self._reset_camera
            scene.clear_geometry()
            front_material = o3d.visualization.rendering.MaterialRecord()
            front_material.shader = "defaultLit"
            front_material.albedo_img = texture
            front_material.base_color = (1.0, 1.0, 1.0, 1.0)
            front_material.base_metallic = 0.05
            front_material.base_roughness = 0.28
            front_material.base_reflectance = 0.55
            front_material.base_clearcoat = 0.3
            front_material.base_clearcoat_roughness = 0.2
            side_material = o3d.visualization.rendering.MaterialRecord()
            side_material.shader = "defaultLit"
            side_material.base_color = (1.0, 1.0, 1.0, 1.0)
            side_material.base_metallic = 0.18
            side_material.base_roughness = 0.48
            side_material.base_reflectance = 0.5
            scene.add_geometry("sign-back", back, side_material)
            scene.add_geometry("sign-sides", sides, side_material)
            scene.add_geometry("sign-front", front, front_material)
            if self._show_bolts:
                bolt_mesh, bolt_texture = sign_model.create_pole_bolts(
                    self._width_mm, self._height_mm, self._thickness)
                bolt_material = o3d.visualization.rendering.MaterialRecord()
                bolt_material.shader = "defaultLitTransparency"
                bolt_material.albedo_img = bolt_texture
                bolt_material.base_color = (1.0, 1.0, 1.0, 1.0)
                bolt_material.base_metallic = 0.35
                bolt_material.base_roughness = 0.3
                bolt_material.base_reflectance = 0.55
                bolt_material.has_alpha = True
                scene.add_geometry("pole-bolts", bolt_mesh, bolt_material)
            scene.set_lighting(
                o3d.visualization.rendering.Open3DScene.LightingProfile.MED_SHADOWS,
                np.asarray([0.0, 1.0, -0.3], dtype=np.float32))
            bounds = front.get_axis_aligned_bounding_box()
            bounds += back.get_axis_aligned_bounding_box()
            bounds += sides.get_axis_aligned_bounding_box()
            center = bounds.get_center()
            if reset_camera:
                self._orbit_yaw = math.atan2(0.6, 2.8)
                self._orbit_pitch = math.atan2(0.8, math.hypot(0.6, 2.8))
                aspect = max(self._canvas.winfo_width(), 1) / max(self._canvas.winfo_height(), 1)
                fit_extent = max(bounds.get_extent()[2], bounds.get_extent()[0] / aspect)
                self._camera_distance = max(fit_extent / (2 * math.tan(math.radians(22.5)) * 0.82),
                                            0.2 / sign_model.MM_PER_3D_UNIT)
                self._max_camera_distance = max(fit_extent * 100.0, self._camera_distance * 2)
                self._reset_camera = False
            self._apply_orbit(center)
            self._capture_frame()
        except (ValueError, RuntimeError, tk.TclError, AttributeError) as exc:
            self._show_message(f"CANNOT RENDER SIGN\n{exc}")

    def _resize_preview(self, event):
        self._show_frame()
        if self._frame is not None and event.width > 1 and event.height > 1:
            self._schedule_camera_capture()

    def _start_orbit(self, event):
        if self._scene is not None:
            self._drag_origin = (event.x, event.y)

    def _orbit(self, event):
        if self._scene is None or self._drag_origin is None:
            return
        previous_x, previous_y = self._drag_origin
        delta_x, delta_y = event.x - previous_x, event.y - previous_y
        self._drag_origin = (event.x, event.y)
        self._orbit_yaw -= delta_x * ORBIT_SENSITIVITY * (2 * math.pi / 640)
        self._orbit_pitch = min(max(
            self._orbit_pitch + delta_y * ORBIT_SENSITIVITY * (2 * math.pi / 360),
            math.radians(-89)), math.radians(89))
        self._apply_orbit()
        self._schedule_camera_capture()

    def _apply_orbit(self, center=None):
        if self._scene is None or self._image is None:
            return
        center = np.asarray(center if center is not None else [0.0, 0.0, 0.0], dtype=np.float32)
        cos_pitch = math.cos(self._orbit_pitch)
        sin_pitch = math.sin(self._orbit_pitch)
        sin_yaw = math.sin(self._orbit_yaw)
        cos_yaw = math.cos(self._orbit_yaw)
        front = np.array([cos_pitch * sin_yaw, -cos_pitch * cos_yaw, sin_pitch])
        up = np.array([-sin_pitch * sin_yaw, sin_pitch * cos_yaw, cos_pitch])
        eye = center + front.astype(np.float32) * self._camera_distance
        self._scene.camera.look_at(center, eye, up.astype(np.float32))

    def scroll(self, event):
        if self._scene is None:
            return
        steps = (1 if event.num == 4 else -1) if event.num in (4, 5) else event.delta / 120
        self._camera_distance = min(max(self._camera_distance * (1.12 ** -steps),
                           0.2 / sign_model.MM_PER_3D_UNIT),
                        self._max_camera_distance)
        self._apply_orbit()
        self._schedule_camera_capture()

    def _schedule_camera_capture(self):
        if self._camera_after_id is None:
            self._camera_after_id = self.after(50, self._capture_frame)

    def _capture_frame(self):
        if self._camera_after_id:
            self.after_cancel(self._camera_after_id)
            self._camera_after_id = None
        if self._renderer is None or self._scene is None:
            return
        size = MODEL_PREVIEW_SIZE
        aspect = max(self._canvas.winfo_width(), 2) / max(self._canvas.winfo_height(), 2)
        width = max(1, round(size * min(1.0, aspect)))
        height = max(1, round(size * min(1.0, 1.0 / aspect)))
        left, top = (size - width) // 2, (size - height) // 2
        # Keep the render target fixed while preserving the visible vertical field of view.
        fov = math.degrees(2 * math.atan(math.tan(math.radians(22.5)) * size / height))
        extent = self._scene.bounding_box.get_extent()
        near = max(0.01 / sign_model.MM_PER_3D_UNIT, self._camera_distance * 0.001)
        far = max(near + 1.0 / sign_model.MM_PER_3D_UNIT,
              self._camera_distance + float(np.max(extent)) * 10.0)
        try:
            self._scene.camera.set_projection(
                fov, 1.0, near, far, self._o3d.visualization.rendering.Camera.FovType.Vertical)
            pixels = np.asarray(self._renderer.render_to_image())[top:top + height, left:left + width]
            if pixels.size == 0:
                raise ValueError("The renderer returned an empty image.")
            if pixels.dtype != np.uint8:
                if np.issubdtype(pixels.dtype, np.floating) and pixels.max() <= 1:
                    pixels = pixels * 255
                pixels = np.uint8(np.clip(pixels, 0, 255))
            self._frame = Image.fromarray(pixels)
        except (RuntimeError, ValueError) as exc:
            self._frame = None
            self._show_message(f"CANNOT RENDER SIGN\n{exc}")
            return
        self._show_frame()

    def _show_message(self, message):
        self._canvas.delete("all")
        self._canvas.create_text(max(self._canvas.winfo_width() // 2, 1),
                                 max(self._canvas.winfo_height() // 2, 1),
                                 text=message, fill=FG, font=FONT, justify="center",
                                 width=max(self._canvas.winfo_width() - 24, 80))

    def _show_frame(self):
        if self._frame is None:
            return
        width, height = max(self._canvas.winfo_width(), 1), max(self._canvas.winfo_height(), 1)
        frame = self._frame.copy()
        frame.thumbnail((width, height), Image.Resampling.LANCZOS)
        self._photo = ImageTk.PhotoImage(frame, master=self._canvas)
        self._canvas.delete("all")
        self._canvas.create_image(width // 2, height // 2, image=self._photo, anchor="center")

    def destroy(self):
        if self._after_id:
            self.after_cancel(self._after_id)
        if self._camera_after_id:
            self.after_cancel(self._camera_after_id)
        self._scene = None
        self._renderer = None
        super().destroy()


class CompositionCanvas(ImageCanvas):
    """Keep artwork gestures separate from the existing outline editor."""

    def __init__(self, parent, on_change, on_layer_select):
        self.composition = None
        self.sources = {}
        self.selected_layer = None
        self._layer_drag = None
        self._on_layer_select = on_layer_select
        self.before_layer_select = None
        super().__init__(parent, on_change)
        for key, dx, dy in (("Left", -1, 0), ("Right", 1, 0), ("Up", 0, -1), ("Down", 0, 1)):
            self.bind(f"<{key}>", lambda event, x=dx, y=dy: self._nudge(event, x, y))

    def load(self, path, outline=None):
        self.composition = None
        self.sources = {}
        self.selected_layer = None
        self._layer_drag = None
        self._outline_edit = True
        super().load(path, outline)

    def load_composition(self, path, composition, outline):
        self.sources = {}
        self.selected_layer = None
        self._layer_drag = None
        token = self._prepare_load(path)
        self.composition = composition
        self._outline_edit = False
        self._name = composition["name"]
        threading.Thread(target=self._composition_worker,
                         args=(copy.deepcopy(composition), outline, token), daemon=True).start()

    def _composition_worker(self, composition, outline, token):
        try:
            sources = sign_composition.load_sources(composition)
            if outline is None:
                outline = sign_model.extract_outline(sources[composition["base"]])
            rgba = sign_composition.render_composition(composition, outline, sources)
            result = (flatten(rgba), rgba, outline, sources)
        except (OSError, ValueError, Image.DecompressionBombError) as exc:
            result = exc
        self._results.put((token, result))

    def _accept_result(self, result):
        if self.composition is None:
            super()._accept_result(result)
        else:
            self._image, self._source, self._outline, self.sources = result

    def recompose(self):
        if not self.composition or not self.sources:
            return
        self._notify_change()
        self._redraw()

    def _notify_change(self):
        if self.composition and self.sources:
            self._source = sign_composition.render_composition(self.composition, self._outline, self.sources)
            self._image = flatten(self._source)
        super()._notify_change()

    def select_layer(self, index):
        if (index != self.selected_layer and self.before_layer_select
                and not self.before_layer_select()):
            return False
        self.selected_layer = index
        self._on_layer_select(index)
        self._redraw()
        return True

    def _screen_corners(self, layer):
        points = sign_composition.layer_corners(
            layer, self.sources[layer["path"]].size, self._source.size)
        return [((x - self._ox) * self._scale, (y - self._oy) * self._scale) for x, y in points]

    def _redraw(self):
        super()._redraw()
        if (not self.composition or self._outline_edit or self._source is None
                or self.selected_layer is None):
            return
        layer = self.composition["layers"][self.selected_layer]
        if not layer["visible"]:
            return
        corners = self._screen_corners(layer)
        coords = [value for point in corners for value in point]
        self.create_line(*coords, *corners[0], fill="#66C2FF", width=2, dash=(5, 3))
        for x, y in corners:
            self.create_rectangle(x - 5, y - 5, x + 5, y + 5, fill=BG, outline="#66C2FF", width=2)

    def _start_node_edit(self, event):
        if not self.composition or self._outline_edit:
            super()._start_node_edit(event)
            return
        if self._source is None:
            return
        if self.before_layer_select and not self.before_layer_select():
            return
        self.focus_set()
        layers = self.composition["layers"]
        if self.selected_layer is not None:
            layer = layers[self.selected_layer]
            if layer["visible"] and any(math.hypot(event.x - x, event.y - y) <= 10
                                        for x, y in self._screen_corners(layer)):
                cx = (layer["x"] * self._source.width - self._ox) * self._scale
                cy = (layer["y"] * self._source.height - self._oy) * self._scale
                self._layer_drag = ("resize", event.x, event.y, copy.copy(layer),
                                    max(1, math.hypot(event.x - cx, event.y - cy)))
                return
        px, py = self._ox + event.x / self._scale, self._oy + event.y / self._scale
        for index in reversed(range(len(layers))):
            layer = layers[index]
            if not layer["visible"] or layer["opacity"] == 0:
                continue
            image = self.sources[layer["path"]]
            theta = math.radians(layer["angle"])
            dx = px - layer["x"] * self._source.width
            dy = py - layer["y"] * self._source.height
            scale = layer["width"] * self._source.width / image.width
            sx = (math.cos(theta) * dx + math.sin(theta) * dy) / scale + image.width / 2
            sy = (-math.sin(theta) * dx + math.cos(theta) * dy) / scale + image.height / 2
            if (0 <= sx < image.width and 0 <= sy < image.height
                    and image.getpixel((int(sx), int(sy)))[3] > 24):
                if not self.select_layer(index):
                    return
                self._layer_drag = ("move", event.x, event.y, copy.copy(layer), 0)
                return
        if self.select_layer(None):
            self._start_pan(event)

    def _drag_node_edit(self, event):
        if not self.composition or self._outline_edit:
            super()._drag_node_edit(event)
            return
        if self._layer_drag is None:
            self._pan(event)
            return
        mode, x, y, original, radius = self._layer_drag
        layer = self.composition["layers"][self.selected_layer]
        if mode == "move":
            layer["x"] = min(10, max(-10, original["x"] + (event.x - x) / self._scale / self._source.width))
            layer["y"] = min(10, max(-10, original["y"] + (event.y - y) / self._scale / self._source.height))
        else:
            cx = (original["x"] * self._source.width - self._ox) * self._scale
            cy = (original["y"] * self._source.height - self._oy) * self._scale
            layer["width"] = min(10, max(0.001, original["width"] * math.hypot(event.x - cx, event.y - cy) / radius))
        self.recompose()
        self._on_layer_select(self.selected_layer)

    def _end_left_drag(self, event):
        self._layer_drag = None
        super()._end_left_drag(event)

    def _remove_node(self, event):
        if self._outline_edit:
            super()._remove_node(event)

    def _nudge(self, event, dx, dy):
        if (not self.composition or self._outline_edit or self.selected_layer is None
                or self._source is None):
            return
        layer = self.composition["layers"][self.selected_layer]
        step = 10 if event.state & 0x1 else 1
        layer["x"] = min(10, max(-10, layer["x"] + dx * step / self._source.width))
        layer["y"] = min(10, max(-10, layer["y"] + dy * step / self._source.height))
        self.recompose()
        self._on_layer_select(self.selected_layer)
        return "break"


class LibraryLayerDialog(Modal):
    def __init__(self, parent, project):
        super().__init__(parent, "Add images as layers", (700, 480))
        paths = list(project.images)
        for folder in project.folders:
            paths.extend(list_folder_images(folder))
        self._paths = list(dict.fromkeys(paths))
        self._matches = []
        self._photo = None
        tk.Label(self, text="Choose artwork. Ctrl / Shift selects multiple images.", anchor="w").pack(
            fill="x", padx=12, pady=10)
        self._search = tk.StringVar(self)
        entry = make_entry(self, textvariable=self._search)
        entry.pack(fill="x", padx=12, ipady=5)
        body = tk.Frame(self)
        body.pack(fill="both", expand=True, padx=12, pady=10)
        self._list = tk.Listbox(body, selectmode="extended", exportselection=False,
                               bg=BG, fg=FG, selectbackground=FG, selectforeground=BG,
                               relief="flat", highlightthickness=1, highlightbackground=FG)
        scrollbar = ttk.Scrollbar(body, orient="vertical", command=self._list.yview)
        self._list.configure(yscrollcommand=scrollbar.set)
        self._list.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="left", fill="y")
        self._blank = tk.PhotoImage(master=self, width=180, height=180)
        self._preview = tk.Label(body, width=180, image=self._blank,
                                 compound="center", wraplength=180)
        self._preview.pack(side="left", padx=12)
        self._list.bind("<<ListboxSelect>>", self._show_preview)
        self._list.bind("<Double-Button-1>", lambda event: self._add())
        actions = tk.Frame(self)
        actions.pack(fill="x", padx=12, pady=(0, 12))
        make_button(actions, "CANCEL", self.cancel).pack(side="left")
        make_button(actions, "ADD LAYERS", self._add).pack(side="right")
        self._search.trace_add("write", self._filter)
        self._filter()
        entry.focus_set()

    def _filter(self, *args):
        query = self._search.get().casefold().strip()
        self._matches = [path for path in self._paths if query in os.path.basename(path).casefold()]
        self._list.delete(0, "end")
        for path in self._matches:
            self._list.insert("end", os.path.basename(path))

    def _show_preview(self, event=None):
        selected = self._list.curselection()
        if not selected:
            return
        path = self._matches[selected[-1]]
        try:
            with Image.open(path) as source:
                image = flatten(source)
                image.thumbnail((180, 180))
            self._photo = ImageTk.PhotoImage(image, master=self)
            self._preview.configure(image=self._photo, text="")
        except (OSError, ValueError, Image.DecompressionBombError) as exc:
            self._preview.configure(image="", text=f"Cannot open image:\n{exc}")

    def _add(self):
        paths = [self._matches[index] for index in self._list.curselection()]
        if paths:
            self.result = paths
            self.destroy()


class LayerPanel(tk.Frame):
    """Persistent inspector: topmost artwork first; background is never movable."""

    def __init__(self, parent, editor):
        super().__init__(parent, width=244)
        self.editor = editor
        self._updating = False
        self._index = None
        self._composition = None
        self.pack_propagate(False)
        self._scroll = ScrollFrame(self)
        self._scroll.pack(fill="both", expand=True)
        self._empty = tk.Frame(self._scroll.inner)
        self._empty.pack(fill="both", expand=True, padx=10, pady=10)
        tk.Label(self._empty, text="BUILD A LAYERED SIGN", anchor="w").pack(fill="x")
        tk.Label(self._empty, text="1. Select a background image.\n2. Create a layered sign.\n"
                 "3. Add symbols or other images.\n\nYour original images stay unchanged.",
                 justify="left", wraplength=220, anchor="w").pack(fill="x", pady=12)
        make_button(self._empty, "CREATE LAYERED SIGN", editor.create_composition).pack(fill="x")

        self._body = tk.Frame(self._scroll.inner)
        heading = tk.Frame(self._body)
        heading.pack(fill="x", pady=(0, 8))
        tk.Label(heading, text="LAYERED SIGN", anchor="w").pack(side="left")
        make_button(heading, "COPY", editor.create_composition).pack(side="right")
        self._sign_name_var = tk.StringVar(self)
        self._name_entry = make_entry(self._body, textvariable=self._sign_name_var)
        self._name_entry.pack(fill="x", ipady=4)
        self._name_entry.bind("<Return>", self._rename)
        self._name_entry.bind("<FocusOut>", self._rename)
        self._mode = tk.StringVar(self, value="artwork")
        modes = tk.Frame(self._body)
        modes.pack(fill="x", pady=6)
        self._mode_buttons = []
        for title, value in (("ARTWORK", "artwork"), ("OUTLINE", "outline")):
            button = tk.Radiobutton(modes, text=title, value=value, variable=self._mode,
                                    command=self._set_mode, indicatoron=False, selectcolor=FG,
                                    bg=BG, fg=FG, activebackground=FG, activeforeground=BG)
            button.pack(side="left", fill="x", expand=True)
            self._mode_buttons.append(button)
        self._hint = tk.Label(self._body, justify="left", wraplength=198, anchor="w")
        self._hint.pack(fill="x", pady=(2, 8))
        tk.Label(self._body, text="LAYERS  (TOP = FRONT)", anchor="w").pack(fill="x")
        self._list = tk.Listbox(self._body, height=4, exportselection=False,
                               bg=BG, fg=FG, selectbackground=FG, selectforeground=BG,
                               relief="flat", highlightthickness=1, highlightbackground=FG)
        self._list.pack(fill="x", pady=4)
        self._list.bind("<<ListboxSelect>>", self._selected)
        self._background = tk.Label(self._body, anchor="w", wraplength=198, justify="left")
        self._background.pack(fill="x", pady=(0, 6))
        additions = tk.Frame(self._body)
        additions.pack(fill="x", pady=2)
        for title, command in (("+ LIBRARY", self._add_library), ("+ FILES", self._add_files)):
            make_button(additions, title, command).pack(side="left", fill="x", expand=True)
        row = tk.Frame(self._body)
        row.pack(fill="x", pady=6)
        for title, command in (("UP", lambda: self._reorder(1)),
                               ("DOWN", lambda: self._reorder(-1)), ("CENTER", self._center),
                               ("REMOVE", self._remove)):
            button = tk.Button(row, text=title, command=command, bg=BG, fg=FG,
                               activebackground=FG, activeforeground=BG, relief="flat",
                               highlightthickness=1, highlightbackground=FG)
            button.pack(side="left", fill="x", expand=True)
        self._fields = {}
        self._field_values = {}
        form = tk.Frame(self._body)
        form.pack(fill="x")
        for field_index, (key, title) in enumerate(
                (("x", "X %"), ("y", "Y %"), ("width", "SIZE %"),
                 ("angle", "DEG"), ("opacity", "OPACITY %"))):
            row_index, column = divmod(field_index, 2)
            column *= 2
            tk.Label(form, text=title, anchor="w").grid(row=row_index, column=column, sticky="w", pady=3)
            variable = tk.StringVar(self)
            entry = make_entry(form, textvariable=variable, width=6)
            entry.grid(row=row_index, column=column + 1, sticky="ew", padx=(3, 5), pady=3)
            entry.bind("<Return>", self._commit)
            entry.bind("<FocusOut>", self._commit)
            self._fields[key] = (variable, entry)
        form.columnconfigure(1, weight=1)
        form.columnconfigure(3, weight=1)
        self._visible = tk.BooleanVar(self, value=True)
        self._visible_button = tk.Checkbutton(form, text="SHOW", variable=self._visible,
                                              command=self._visibility, bg=BG, fg=FG, selectcolor=BG)
        self._visible_button.grid(row=2, column=2, columnspan=2, sticky="w")
        tk.Label(self._body, text="X / Y: center on background\nSIZE: % of background width\nDEG: clockwise rotation",
                 anchor="w", justify="left", wraplength=198).pack(fill="x", pady=(4, 0))
        self.refresh()

    @property
    def canvas(self):
        return self.editor.canvas_view

    def refresh(self):
        self._composition = self.editor.project.composition_for(self.editor._active_path) if self.editor._active_path else None
        self._index = None
        self._empty.pack_forget()
        self._body.pack_forget()
        if self._composition is None:
            self._empty.pack(fill="both", expand=True, padx=10, pady=10)
            return
        self._body.pack(fill="x", padx=10, pady=10)
        self._sign_name_var.set(self._composition["name"])
        self._mode.set("artwork")
        self._set_mode()
        self._background.configure(text=f"LOCKED BASE: {shorten(os.path.basename(self._composition['base']), 22)}")
        self._refresh_list()
        self.select(None)

    def _set_mode(self):
        outline = self._mode.get() == "outline"
        self.canvas._outline_edit = outline
        self.canvas._layer_drag = None
        self.canvas._drag_node = None
        for button in self._mode_buttons:
            button.configure(fg=BG if button.cget("value") == self._mode.get() else FG)
        self._hint.configure(text=("Drag nodes; click edges to add.\nRight-click a node to remove.\n"
                                   "Wheel zooms; middle-drag pans."
                                   if outline else "Drag artwork; corners resize.\n"
                                   "Arrows nudge; Shift = 10 px.\nWheel zooms; middle-drag pans."))
        self.canvas._redraw()

    def _refresh_list(self):
        self._updating = True
        self._list.delete(0, "end")
        for layer in reversed(self._composition["layers"]):
            prefix = "" if layer["visible"] else "[HIDDEN] "
            self._list.insert("end", prefix + os.path.basename(layer["path"]))
        if self._index is not None:
            row = len(self._composition["layers"]) - 1 - self._index
            self._list.selection_set(row)
            self._list.see(row)
        self._updating = False

    def _selected(self, event=None):
        if self._updating:
            return
        rows = self._list.curselection()
        index = len(self._composition["layers"]) - 1 - rows[0] if rows else None
        if not self.canvas.select_layer(index):
            self.select(self.canvas.selected_layer)

    def select(self, index):
        self._index = index
        self._updating = True
        self._list.selection_clear(0, "end")
        if index is not None:
            row = len(self._composition["layers"]) - 1 - index
            self._list.selection_set(row)
            self._list.see(row)
        layer = self._composition["layers"][index] if self._composition and index is not None else None
        for key, (variable, entry) in self._fields.items():
            entry.configure(state="normal" if layer else "disabled")
            value = layer[key] * (1 if key == "angle" else 100) if layer else None
            variable.set(f"{value:.4f}".rstrip("0").rstrip(".") if value is not None else "")
            self._field_values[key] = variable.get()
        self._visible.set(layer["visible"] if layer else True)
        self._visible_button.configure(state="normal" if layer else "disabled")
        self._updating = False

    def _rename(self, event=None):
        if not self._composition:
            return True
        name = self._sign_name_var.get().strip()
        if not name or len(name) > 80:
            self._sign_name_var.set(self._composition["name"])
            show_message(self, "Invalid name", "Use a sign name between 1 and 80 characters.")
            return False
        elif name != self._composition["name"]:
            self._composition["name"] = name
            self.canvas._name = name
            self.canvas._redraw()
            self.editor._mark_unsaved()
            self.editor.image_panel.refresh()
        return True

    def _commit(self, event=None):
        if self._updating or self._index is None:
            return True
        layer = self._composition["layers"][self._index]
        updated = copy.copy(layer)
        try:
            for key, (variable, _) in self._fields.items():
                if variable.get() != self._field_values[key]:
                    updated[key] = float(variable.get()) / (1 if key == "angle" else 100)
            sign_composition.validate_layer(updated)
        except ValueError as exc:
            self.select(self._index)
            show_message(self, "Invalid layer transform", str(exc))
            return False
        if layer != updated:
            layer.update(updated)
            self.canvas.recompose()
        self.select(self._index)
        return True

    def commit_pending(self):
        return self._commit() and self._rename()

    def _visibility(self):
        if self._index is not None:
            visible = self._visible.get()
            if not self._commit():
                return
            self._composition["layers"][self._index]["visible"] = visible
            self._visible.set(visible)
            self._refresh_list()
            self.canvas.recompose()

    def _center(self):
        if self._index is not None and self._commit():
            outline = self.canvas._outline
            layer = self._composition["layers"][self._index]
            layer["x"] = (min(p[0] for p in outline) + max(p[0] for p in outline)) / 2
            layer["y"] = (min(p[1] for p in outline) + max(p[1] for p in outline)) / 2
            self.canvas.recompose()
            self.select(self._index)

    def _reorder(self, step):
        if self._index is None or not self._commit():
            return
        layers = self._composition["layers"]
        target = self._index + step
        if 0 <= target < len(layers):
            layers[self._index], layers[target] = layers[target], layers[self._index]
            self._index = target
            self.canvas.selected_layer = target
            self._refresh_list()
            self.canvas.recompose()

    def _remove(self):
        if self._index is not None:
            del self._composition["layers"][self._index]
            self.canvas.selected_layer = None
            self._index = None
            self._refresh_list()
            self.select(None)
            self.canvas.recompose()

    def _add_library(self):
        if self._composition and self.canvas.sources:
            paths = LibraryLayerDialog(self, self.editor.project).show()
            if paths:
                self.add_layers(paths)

    def _add_files(self):
        if self._composition and self.canvas.sources:
            patterns = " ".join(f"*{ext}" for ext in IMAGE_EXTS)
            paths = filedialog.askopenfilenames(parent=self, title="Add artwork layers",
                                               filetypes=[("Images", patterns), ("All files", "*.*")])
            if paths:
                self.add_layers(paths)

    def add_layers(self, paths):
        if not self.commit_pending():
            return
        sources = {}
        layers = []
        try:
            for path in paths:
                path = os.path.abspath(path)
                with Image.open(path) as source:
                    image = source.convert("RGBA")
                sources[path] = image
                layers.append(sign_composition.new_layer(path, image.size, self.canvas._source.size,
                                                          self.canvas._outline))
        except (OSError, ValueError, Image.DecompressionBombError) as exc:
            show_message(self, "Cannot add layers", str(exc))
            return
        self.canvas.sources.update(sources)
        self._composition["layers"].extend(layers)
        self._index = len(self._composition["layers"]) - 1
        self.canvas.selected_layer = self._index
        self._mode.set("artwork")
        self._set_mode()
        self._refresh_list()
        self.select(self._index)
        self.canvas.recompose()


class SignEditor(tk.Frame):
    SIGN_DATA_KEYS = ("shapes", "dimensions", "sign_settings",
                      "edited_images", "export_excluded", "export_up_axis", "compositions")

    def __init__(self, parent, app, project):
        super().__init__(parent)
        self.loader = app.thumbnails
        self.project = project
        self._active_path = None
        self._loading_image = False
        self._dirty = False
        self._saved_sign_state = self._capture_sign_state()

        top = tk.Frame(self)
        top.pack(fill="x", padx=8, pady=8)
        make_button(top, "< PROJECTS", self.return_to_projects).pack(side="left")
        tk.Label(top, text=f"PROJECT: {project.name}").pack(side="left", padx=12)
        self._save_status = tk.Label(top, text="SAVED", anchor="e")
        self._save_status.pack(side="right", padx=(10, 0))
        make_button(top, "SAVE", self.save_sign).pack(side="right")
        make_separator(self).pack(fill="x")

        paned = tk.PanedWindow(self, orient="horizontal", bg=FG, bd=0, sashwidth=3,
                               sashrelief="flat", showhandle=False)
        paned.pack(fill="both", expand=True)

        modelling = tk.PanedWindow(paned, orient="vertical", bg=FG, bd=0, sashwidth=3,
                                   sashrelief="flat", showhandle=False)
        workspace = tk.PanedWindow(modelling, orient="horizontal", bg=FG, bd=0, sashwidth=1)
        self.canvas_view = CompositionCanvas(workspace, self._shape_changed,
                                              lambda index: self.layer_panel.select(index))
        workspace.add(self.canvas_view, minsize=160, stretch="always")
        self.layer_panel = LayerPanel(workspace, self)
        self.canvas_view.before_layer_select = self.layer_panel._commit
        workspace.add(self.layer_panel, minsize=244, width=244, stretch="never")
        self.model_preview = Open3DPreview(modelling, project.thickness, self._thickness_changed,
                                           self._dimensions_changed, project.show_bolts,
                                           self._bolts_changed)
        modelling.add(workspace, minsize=240, height=520, stretch="always")
        modelling.add(self.model_preview, minsize=160, stretch="always")

        self.image_panel = ImagePanel(paned, project, self.loader, self._load_image,
                          self._resolve_unsaved, self._mark_unsaved, self.save_sign,
                          self._save_preview_options, self.layer_panel.commit_pending)
        paned.add(self.image_panel, minsize=260, width=400, stretch="never")
        paned.add(modelling, minsize=420, stretch="always")

    def create_composition(self):
        if self._active_path is None:
            show_message(self, "Choose a background", "Select an image in the library first.")
            return
        if not self._resolve_unsaved():
            return
        original = self.project.composition_for(self._active_path)
        default = (original["name"] + " copy" if original else
                   os.path.splitext(os.path.basename(self._active_path))[0] + " layered")
        name = PromptDialog(self, "Create layered sign", "Sign name:", default[:80]).show()
        if name is None:
            return
        if not name.strip() or len(name.strip()) > 80:
            show_message(self, "Invalid name", "Use a sign name between 1 and 80 characters.")
            return
        try:
            path = self.project.create_composition(self._active_path, name.strip())
        except (OSError, ValueError, Image.DecompressionBombError) as exc:
            show_message(self, "Cannot create layered sign", str(exc))
            return
        self.image_panel._search_var.set("")
        self.image_panel.refresh()
        self.image_panel.select(path)
        self._mark_unsaved()

    def _load_image(self, path):
        path = os.path.abspath(path)
        if path == self._active_path:
            return True
        if not self._resolve_unsaved(reload_current=False):
            return False
        if (self._active_path is not None and path not in self.project.edited_images
                and not self.project.composition_for(path)):
            dimensions = self.project.data["dimensions"].get(self._active_path)
            if dimensions is not None:
                self.project.data["dimensions"][path] = copy.deepcopy(dimensions)
            thickness, show_bolts = self.project.settings_for(self._active_path)
            self.project.set_thickness(path, thickness)
            self.project.set_show_bolts(path, show_bolts)
        self._active_path = path
        self._loading_image = True
        composition = self.project.composition_for(path)
        if composition:
            self.canvas_view.load_composition(path, composition, self.project.shape_for(path))
        else:
            self.canvas_view.load(path, self.project.shape_for(path))
        if hasattr(self, "layer_panel"):
            self.layer_panel.refresh()
        return True

    def _shape_changed(self, path, image, outline):
        self.project.set_shape(path, outline)
        width_mm, height_mm, linked = self.project.dimensions_for(path, outline, image.size)
        thickness, show_bolts = self.project.settings_for(path)
        if self.project.composition_for(path):
            self.model_preview.request(image, outline, width_mm, height_mm, linked,
                                       thickness, show_bolts, preserve_camera=not self._loading_image)
        else:
            self.model_preview.request(image, outline, width_mm, height_mm, linked,
                                       thickness, show_bolts)
        if self._loading_image:
            self._loading_image = False
            self.layer_panel.refresh()
        else:
            self._mark_unsaved()

    def _thickness_changed(self, thickness):
        if self._active_path is None:
            return
        self.project.set_thickness(self._active_path, thickness)
        self._mark_unsaved()

    def _dimensions_changed(self, width_mm, height_mm, linked):
        if self._active_path is None:
            return
        self.project.set_dimensions(self._active_path, width_mm, height_mm, linked)
        self._mark_unsaved()

    def _bolts_changed(self, show_bolts):
        if self._active_path is None:
            return
        self.project.set_show_bolts(self._active_path, show_bolts)
        self._mark_unsaved()

    def _capture_sign_state(self):
        return {key: copy.deepcopy(self.project.data.get(key)) for key in self.SIGN_DATA_KEYS}

    def _mark_unsaved(self):
        self._dirty = True
        self._save_status.configure(text="UNSAVED")

    def save_sign(self):
        if hasattr(self, "layer_panel") and not self.layer_panel.commit_pending():
            return False
        try:
            self.project.save()
        except OSError as exc:
            show_message(self, "Save failed", f"Could not save project:\n{exc}")
            return False
        self._saved_sign_state = self._capture_sign_state()
        self._dirty = False
        self._save_status.configure(text="SAVED")
        if hasattr(self, "image_panel"):
            self.image_panel.refresh()
        return True

    def _save_preview_options(self, path):
        if not self.save_sign():
            return False
        if path == self._active_path and self.model_preview._image is not None:
            width, height, linked = self.project.dimensions_for(
                path, self.model_preview._outline, self.model_preview._image.size)
            thickness, bolts = self.project.settings_for(path)
            self.model_preview.request(self.model_preview._image, self.model_preview._outline,
                                       width, height, linked, thickness, bolts)
        return True

    def _restore_saved_sign_state(self):
        active_composition = self.project.composition_for(self._active_path) if self._active_path else None
        for key, value in self._saved_sign_state.items():
            self.project.data[key] = copy.deepcopy(value)
        self._dirty = False
        self._save_status.configure(text="SAVED")
        if active_composition and not self.project.composition_for(self._active_path):
            self._active_path = active_composition["base"]
        self.image_panel.refresh()
        self.layer_panel.refresh()

    def _resolve_unsaved(self, reload_current=True):
        if not self.layer_panel.commit_pending():
            return False
        if not self._dirty:
            return True
        choice = UnsavedChangesDialog(self).show()
        if choice == "save":
            return self.save_sign()
        if choice != "discard":
            return False
        self._restore_saved_sign_state()
        if reload_current and self._active_path:
            self._loading_image = True
            composition = self.project.composition_for(self._active_path)
            if composition:
                self.canvas_view.load_composition(self._active_path, composition,
                                                   self.project.shape_for(self._active_path))
            else:
                self.canvas_view.load(self._active_path, self.project.shape_for(self._active_path))
        return True

    def return_to_projects(self):
        if self._resolve_unsaved(reload_current=False):
            self.master.winfo_toplevel().show_projects()

    def destroy(self):
        self.loader.cancel_pending()
        super().destroy()


# ---------------------------------------------------------------- web fetch

class WebFetchDialog(Modal):
    def __init__(self, parent, project):
        super().__init__(parent, "Fetch images from web", size=(900, 650))
        self.minsize(600, 400)
        self.project = project
        self._items = []
        self._queue = queue.Queue()
        self._token = threading.Event()
        self._total = 0
        self._columns = 1
        self._auto_dest = None

        row = tk.Frame(self)
        row.pack(fill="x", padx=12, pady=(12, 6))
        tk.Label(row, text="URL     ").pack(side="left")
        self.url_entry = make_entry(row)
        self.url_entry.pack(side="left", fill="x", expand=True, ipady=4, padx=(0, 8))
        self.url_entry.bind("<Return>", lambda e: self.start_fetch())
        tk.Label(row, text="MAX").pack(side="left", padx=(0, 4))
        self.max_entry = make_entry(row, width=6, justify="right")
        self.max_entry.insert(0, str(MAX_WEB_IMAGES))
        self.max_entry.pack(side="left", ipady=4, padx=(0, 8))
        self.max_entry.bind("<Return>", lambda e: self.start_fetch())
        make_button(row, "FETCH", self.start_fetch).pack(side="left")

        self.skip_duplicates = True
        self.dup_toggle = tk.Label(self, anchor="w", cursor="hand2")
        self.dup_toggle.pack(fill="x", padx=12, pady=(0, 6))
        self.dup_toggle.bind("<Button-1>", lambda e: self._toggle_duplicates())
        self._refresh_dup_toggle()

        self.status = tk.Label(self, anchor="w", text="Enter a webpage URL and press FETCH.")
        self.status.pack(fill="x", padx=12)

        row = tk.Frame(self)
        row.pack(fill="x", padx=12, pady=6)
        make_button(row, "SELECT ALL", lambda: self._select_all(True)).pack(side="left")
        make_button(row, "SELECT NONE", lambda: self._select_all(False)).pack(side="left", padx=8)
        self.count_label = tk.Label(row)
        self.count_label.pack(side="right")

        make_separator(self).pack(fill="x", padx=12)
        bottom = tk.Frame(self)
        bottom.pack(side="bottom", fill="x", padx=12, pady=12)
        make_button(bottom, "CANCEL", self.cancel).pack(side="right")
        make_button(bottom, "SAVE SELECTED", self.save).pack(side="right", padx=(0, 8))

        row = tk.Frame(self)
        row.pack(side="bottom", fill="x", padx=12, pady=(6, 0))
        tk.Label(row, text="SAVE TO ").pack(side="left")
        self.dest_entry = make_entry(row)
        self.dest_entry.pack(side="left", fill="x", expand=True, ipady=4, padx=(0, 8))
        make_button(row, "BROWSE", self.browse).pack(side="left")
        make_separator(self).pack(side="bottom", fill="x", padx=12)

        self.grid_area = ScrollFrame(self, on_width=self._layout)
        self.grid_area.pack(fill="both", expand=True, padx=12, pady=6)

        self._update_count()
        self.after_idle(self.url_entry.focus_set)
        self._poll_id = self.after(100, self._poll)

    def destroy(self):
        self._token.set()
        self.after_cancel(self._poll_id)
        super().destroy()

    # -- fetching

    def _toggle_duplicates(self):
        self.skip_duplicates = not self.skip_duplicates
        self._refresh_dup_toggle()

    def _refresh_dup_toggle(self):
        mark = "x" if self.skip_duplicates else " "
        self.dup_toggle.configure(text=f"[{mark}] SKIP DUPLICATES OF DIFFERENT RESOLUTIONS (KEEP LARGEST)")

    def start_fetch(self):
        url = self.url_entry.get().strip()
        if not url:
            return
        if "://" not in url:
            url = "https://" + url
        if not fetcher.is_http_url(url):
            self.status.configure(text="Only http(s) URLs are supported.")
            return
        limit_text = self.max_entry.get().strip()
        if not limit_text.isdigit() or not 1 <= int(limit_text) <= MAX_WEB_IMAGES_LIMIT:
            self.status.configure(text=f"MAX must be a whole number from 1 to {MAX_WEB_IMAGES_LIMIT}.")
            return
        limit = int(limit_text)

        self._token.set()
        self._token = threading.Event()
        for item in self._items:
            item["cell"].destroy()
        self._items = []
        self._total = 0
        self._update_count()

        host = re.sub(r"[^A-Za-z0-9._-]", "_", urlparse(url).netloc) or "web"
        default_dest = os.path.join(self.project.path, "images", host)
        current = self.dest_entry.get().strip()
        if not current or current == self._auto_dest:
            self.dest_entry.delete(0, "end")
            self.dest_entry.insert(0, default_dest)
            self._auto_dest = default_dest

        self.status.configure(text=f"Loading {url} ...")
        threading.Thread(target=self._fetch_worker,
                         args=(url, limit, self.skip_duplicates, self._token, self._queue),
                         daemon=True).start()

    @staticmethod
    def _fetch_worker(url, limit, skip_duplicates, token, out):
        try:
            found = fetcher.find_image_urls(url, skip_resolution_duplicates=skip_duplicates)
        except DOWNLOAD_ERRORS as exc:
            out.put((token, "error", f"Could not load page: {exc}"))
            return
        urls = found[:limit]
        out.put((token, "found", (len(urls), len(found))))
        for i, image_url in enumerate(urls, 1):
            if token.is_set():
                return
            try:
                data = fetcher.download_image(image_url)
                with Image.open(BytesIO(data)) as img:
                    ext = PIL_FORMAT_EXTS.get(img.format)
                    size = img.size
                    img.thumbnail((THUMB_SIZE, THUMB_SIZE))
                    thumb = img.convert("RGBA")
            except DOWNLOAD_ERRORS:
                ext = None
            if ext:
                out.put((token, "image", {"url": image_url, "data": data, "ext": ext,
                                          "size": size, "thumb": thumb}))
            out.put((token, "progress", i))
        out.put((token, "done", None))

    def _poll(self):
        try:
            while True:
                token, kind, payload = self._queue.get_nowait()
                if token is not self._token:
                    continue
                if kind == "error":
                    self.status.configure(text=payload)
                elif kind == "found":
                    self._total, available = payload
                    note = f" (limited to {self._total} by MAX)" if available > self._total else ""
                    self.status.configure(text=f"Found {available} candidate images{note}. Downloading ...")
                elif kind == "image":
                    self._add_item(payload)
                elif kind == "progress":
                    self.status.configure(text=f"Downloading {payload}/{self._total} ...")
                elif kind == "done":
                    self.status.configure(
                        text=f"Done. {len(self._items)} images available. Click an image to toggle it.")
        except queue.Empty:
            pass
        self._poll_id = self.after(100, self._poll)

    # -- selection grid

    def _add_item(self, payload):
        item = dict(payload, selected=True)
        item["photo"] = ImageTk.PhotoImage(item.pop("thumb"), master=self)
        cell = tk.Frame(self.grid_area.inner, bd=0, highlightthickness=2, cursor="hand2")
        thumb = tk.Label(cell, image=item["photo"], width=THUMB_SIZE, height=THUMB_SIZE)
        thumb.pack(padx=2, pady=2)
        name = os.path.basename(urlparse(item["url"]).path) or "image"
        label = tk.Label(cell, justify="left", anchor="w")
        label.pack(fill="x", padx=2, pady=(0, 2))
        item.update(cell=cell, label=label, name=shorten(name, 16))
        for widget in (cell, thumb, label):
            widget.bind("<Button-1>", lambda e, it=item: self._toggle(it))
        self._items.append(item)
        self._refresh_item(item)
        self._place(len(self._items) - 1)
        self._update_count()

    def _refresh_item(self, item):
        mark = "x" if item["selected"] else " "
        w, h = item["size"]
        item["cell"].configure(highlightbackground=FG if item["selected"] else BG,
                               highlightcolor=FG if item["selected"] else BG)
        item["label"].configure(text=f"[{mark}] {w}x{h}\n{item['name']}")

    def _toggle(self, item):
        item["selected"] = not item["selected"]
        self._refresh_item(item)
        self._update_count()

    def _select_all(self, selected):
        for item in self._items:
            item["selected"] = selected
            self._refresh_item(item)
        self._update_count()

    def _update_count(self):
        selected = sum(1 for it in self._items if it["selected"])
        self.count_label.configure(text=f"{selected}/{len(self._items)} SELECTED")

    def _place(self, index):
        self._items[index]["cell"].grid(row=index // self._columns, column=index % self._columns,
                                        padx=CELL_PAD, pady=CELL_PAD, sticky="nw")

    def _layout(self, width):
        columns = max(1, width // CELL_WIDTH)
        if columns == self._columns:
            return
        self._columns = columns
        for i in range(len(self._items)):
            self._place(i)

    # -- saving

    def browse(self):
        initial = self.dest_entry.get().strip() or self.project.path
        while initial and not os.path.isdir(initial):
            parent = os.path.dirname(initial)
            initial = parent if parent != initial else ""
        folder = filedialog.askdirectory(parent=self, title="Save images to", initialdir=initial or None)
        if folder:
            self.dest_entry.delete(0, "end")
            self.dest_entry.insert(0, folder)

    def save(self):
        selected = [it for it in self._items if it["selected"]]
        if not selected:
            show_message(self, "Nothing selected", "Select at least one image to save.")
            return
        dest = self.dest_entry.get().strip()
        if not dest:
            show_message(self, "No folder", "Choose a folder to save the images in.")
            return
        dest = os.path.abspath(dest)
        try:
            fetcher.save_images([(it["url"], it["data"], it["ext"]) for it in selected], dest)
        except OSError as exc:
            show_message(self, "Error", f"Could not save images:\n{exc}")
            return
        self.result = dest
        self.destroy()


# ---------------------------------------------------------------- app

class App(tk.Tk):
    def __init__(self):
        print("Setting up window...")
        super().__init__()
        self.title("Sign Modeller")
        self.geometry("1200x800")
        self.minsize(800, 500)
        self.configure(bg=BG)
        setup_theme(self)
        self.protocol("WM_DELETE_WINDOW", self._close_app)
        for sequence in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            self.bind_all(sequence, on_mousewheel)
        os.makedirs(PROJECTS_DIR, exist_ok=True)
        # App-wide so reopening a project reuses already decoded thumbnails.
        print("Loading thumbnails...")
        self.thumbnails = ThumbnailLoader(self, PREVIEW_SIZE)
        print("Loaded thumbnails")
        self._page = None
        self.show_projects()

    def _show(self, page):
        if self._page is not None:
            self._page.destroy()
        self._page = page
        page.pack(fill="both", expand=True)

    def show_projects(self):
        self._show(ProjectView(self, self))

    def open_project(self, project):
        try:
            project.touch()
        except OSError as exc:
            show_message(self, "Error", f"Could not open project:\n{exc}")
            return
        self._show(SignEditor(self, self, project))

    def _close_app(self):
        if isinstance(self._page, SignEditor) and not self._page._resolve_unsaved(reload_current=False):
            return
        self.destroy()
