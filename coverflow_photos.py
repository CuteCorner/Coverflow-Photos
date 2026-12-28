#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
CoverFlow Photos - a photo viewer with a coverflow effect (PyQt5)

Installing the dependencies on Debian:
    sudo apt install python3-pyqt5 qt5-image-formats-plugins

Running:
    python3 coverflow_photos.py [folder | photo_file]

Controls: Left/Right arrow keys, mouse wheel, dragging, slider at the bottom.
Enter or double-click - photo preview (zoom, pan, rotate), Esc - go back.
Full list of shortcuts: F1.
"""

import math
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime

from PyQt5.QtCore import (QElapsedTimer, QObject, QPointF, QRectF, QRunnable,
                          QSettings, QStandardPaths, Qt, QThread, QThreadPool,
                          QTimer, QUrl, pyqtSignal)
from PyQt5.QtGui import (QBrush, QColor, QDesktopServices, QFont,
                         QFontMetrics, QIcon, QImage, QImageIOHandler,
                         QImageReader, QKeySequence, QLinearGradient,
                         QPainter, QPixmap, QPolygonF, QTransform)
from PyQt5.QtWidgets import (QAction, QActionGroup, QApplication,
                             QColorDialog, QFileDialog, QInputDialog, QLabel,
                             QMainWindow, QMenu, QMessageBox, QSlider,
                             QWidget)

APP_NAME = "CoverFlow Photos"

# Sizes of the thumbnails loaded for the covers (chosen to match the window size).
BUCKETS = (320, 480, 640, 960, 1280)
LOAD_RADIUS = 3        # how many photos to preload in each direction
KEEP_RADIUS = 30       # thumbnails further away are released from memory
VISIBLE_RADIUS = 3     # how many covers to draw in each direction
COVER_ANGLE = -62.0     # rotation angle of the side covers (degrees)
COVER_SIGN = 0.50       # tilt multiplier: 1.0 / -1.0 flips the tilt direction (0.5 = half tilt)
COVER_SIZE = 2.35      # size of the center photo (1.0 = default size)
EDGE_FADE_START = 1.00  # from what fraction of the half window width the covers start to fade (1.0 = never)
SIDE_SCALE = 0.55    # size of the side covers relative to the center one (1.0 = the same)
SIDE_GAP = 0.72        # gap between the center cover and the first side one (in cover-size units)
SIDE_STEP = 0.17       # gap between consecutive side covers

BG_PRESETS = [
    ("Black", "solid", "#000000", None),
    ("Dark gray", "solid", "#1e1e22", None),
    ("Graphite", "solid", "#3a3a40", None),
    ("Gray", "solid", "#8a8a8f", None),
    ("White", "solid", "#ffffff", None),
    ("Gradient: black → graphite", "gradient", "#000000", "#3b3b42"),
    ("Gradient: navy", "gradient", "#0b132b", "#3a506b"),
    ("Gradient: ocean", "gradient", "#02111b", "#1f6f8b"),
    ("Gradient: forest", "gradient", "#06140c", "#2f6f4e"),
    ("Gradient: sunset", "gradient", "#1b1035", "#e4572e"),
]

SLIDESHOW_INTERVALS = (1, 2, 3, 5, 8, 10, 15, 30)


# --------------------------------------------------------------------------
# Helper functions
# --------------------------------------------------------------------------

def supported_exts():
    return {bytes(f).decode("ascii", "ignore").lower()
            for f in QImageReader.supportedImageFormats()}


def natural_key(text):
    return [int(t) if t.isdigit() else t
            for t in re.split(r"(\d+)", text.lower())]


def human_size(n):
    n = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return "%d B" % n if unit == "B" else "%.1f %s" % (n, unit)
        n /= 1024.0
    return ""


def image_dims(path):
    """Photo dimensions from the header (taking the EXIF orientation into account)."""
    try:
        reader = QImageReader(path)
        reader.setAutoTransform(True)
        size = reader.size()
        if not size.isValid():
            return None
        trans = reader.transformation()
        try:
            rotated = bool(int(trans) & 4)         # rotated by 90/270 degrees
        except (TypeError, ValueError):
            rotated = bool(trans & QImageIOHandler.TransformationRotate90)
        if rotated:
            return size.height(), size.width()
        return size.width(), size.height()
    except Exception:
        return None


def scan_images(folder, recursive, exts):
    found = []

    def ok(name):
        if name.startswith("."):
            return False
        return os.path.splitext(name)[1][1:].lower() in exts

    try:
        if recursive:
            for root, dirs, files in os.walk(folder):
                dirs[:] = sorted(d for d in dirs if not d.startswith("."))
                found.extend(os.path.join(root, f) for f in files if ok(f))
        else:
            with os.scandir(folder) as it:
                for entry in it:
                    if entry.is_file() and ok(entry.name):
                        found.append(entry.path)
    except OSError:
        pass
    return found


def sort_paths(paths, key, descending):
    try:
        if key == "date":
            paths.sort(key=lambda p: (os.path.getmtime(p), natural_key(p)))
        elif key == "size":
            paths.sort(key=lambda p: (os.path.getsize(p), natural_key(p)))
        else:
            paths.sort(key=natural_key)
    except OSError:
        paths.sort(key=natural_key)
    if descending:
        paths.reverse()
    return paths


def rotate_pixmap(pm, degrees):
    t = QTransform()
    t.rotate(degrees)
    return pm.transformed(t, Qt.SmoothTransformation)


def make_reflection(pm):
    """Reflection of the bottom part of the cover, fading downwards."""
    w, h = pm.width(), pm.height()
    rh = max(1, int(h * 0.42))
    img = pm.toImage().mirrored(False, True).copy(0, 0, w, rh)
    img = img.convertToFormat(QImage.Format_ARGB32_Premultiplied)
    p = QPainter(img)
    p.setCompositionMode(QPainter.CompositionMode_DestinationIn)
    grad = QLinearGradient(0, 0, 0, rh)
    grad.setColorAt(0.0, QColor(0, 0, 0, 120))
    grad.setColorAt(1.0, QColor(0, 0, 0, 0))
    p.fillRect(img.rect(), QBrush(grad))
    p.end()
    return QPixmap.fromImage(img)


# --------------------------------------------------------------------------
# Background loading
# --------------------------------------------------------------------------

class LoaderSignals(QObject):
    thumb = pyqtSignal(int, str, int, QImage)   # generation, path, size, image
    full = pyqtSignal(int, str, QImage)


class ThumbJob(QRunnable):
    def __init__(self, gen, path, bucket, signals):
        super().__init__()
        self.gen, self.path, self.bucket, self.signals = gen, path, bucket, signals

    def run(self):
        img = QImage()
        try:
            reader = QImageReader(self.path)
            reader.setAutoTransform(True)
            size = reader.size()
            if size.isValid() and max(size.width(), size.height()) > self.bucket:
                size.scale(self.bucket, self.bucket, Qt.KeepAspectRatio)
                reader.setScaledSize(size)
            img = reader.read()
            if not img.isNull() and max(img.width(), img.height()) > self.bucket:
                img = img.scaled(self.bucket, self.bucket, Qt.KeepAspectRatio,
                                 Qt.SmoothTransformation)
        except Exception:
            img = QImage()
        self.signals.thumb.emit(self.gen, self.path, self.bucket, img)


class FullJob(QRunnable):
    def __init__(self, gen, path, signals):
        super().__init__()
        self.gen, self.path, self.signals = gen, path, signals

    def run(self):
        img = QImage()
        try:
            reader = QImageReader(self.path)
            reader.setAutoTransform(True)
            img = reader.read()
        except Exception:
            img = QImage()
        self.signals.full.emit(self.gen, self.path, img)


class Item:
    __slots__ = ("path", "name", "cover", "refl", "bucket", "loading",
                 "failed", "rot")

    def __init__(self, path):
        self.path = path
        self.name = os.path.basename(path)
        self.cover = None      # QPixmap of the thumbnail
        self.refl = None       # QPixmap of the reflection
        self.bucket = 0        # size of the loaded thumbnail
        self.loading = 0       # size that has already been requested
        self.failed = False
        self.rot = 0           # rotation (view only), 0/90/180/270


# --------------------------------------------------------------------------
# Main widget: coverflow + preview
# --------------------------------------------------------------------------

class PhotoView(QWidget):
    currentChanged = pyqtSignal(int)
    viewChanged = pyqtSignal()
    modeChanged = pyqtSignal(str)
    openRequested = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(480, 320)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setContextMenuPolicy(Qt.CustomContextMenu)

        self.items = []
        self.index = {}
        self.loaded = set()
        self.cur = 0
        self.pos = 0.0
        self.mode = "flow"          # "flow" or "view"
        self.gen = 0

        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(max(2, min(4, QThread.idealThreadCount())))
        self.signals = LoaderSignals(self)
        self.signals.thumb.connect(self._on_thumb)
        self.signals.full.connect(self._on_full)

        self.anim = QTimer(self)
        self.anim.setInterval(15)
        self.anim.timeout.connect(self._tick)
        self.clock = QElapsedTimer()

        # background
        self.bg = {"mode": "solid", "c1": QColor("#000000"),
                   "c2": QColor("#000000"), "image": ""}
        self._bg_img = None
        self._bg_pm = None
        self._bg_key = None

        # photo border
        self.border_on = True
        self.border_w = 3
        self.border_color = QColor("#ffffff")

        # preview
        self.full_path = None
        self.full_pm = None
        self._full_wanted = None
        self.zoom = 1.0             # relative to "fit to window"
        self.pan = QPointF(0, 0)

        # interaction
        self._hits = []
        self._press_pos = None
        self._press_cur = 0
        self._pan_start = QPointF()
        self._dragging = False
        self._click_idx = None
        self._wheel_acc = 0

        # navigation slider
        self.slider_pref = True
        self.slider = QSlider(Qt.Horizontal, self)
        self.slider.setFocusPolicy(Qt.NoFocus)
        self.slider.setStyleSheet(
            "QSlider::groove:horizontal{height:4px;background:rgba(128,128,128,110);"
            "border-radius:2px;}"
            "QSlider::sub-page:horizontal{background:rgba(190,190,190,170);"
            "border-radius:2px;}"
            "QSlider::handle:horizontal{background:#f0f0f0;width:14px;height:14px;"
            "margin:-5px 0;border-radius:7px;border:1px solid rgba(0,0,0,120);}")
        self.slider.valueChanged.connect(lambda v: self.go(v))

    # ---- geometry -------------------------------------------------------

    def box(self):
        base = min(self.height() * 0.46, self.width() * 0.30) * COVER_SIZE
        fit = (self.height() - 150) / 1.00      # so that the photo with its reflection fits in the window
        return max(140.0, min(base, fit))

    def desired_bucket(self):
        need = self.box() * self.devicePixelRatioF()
        for b in BUCKETS:
            if b >= need:
                return b
        return BUCKETS[-1]

    def resizeEvent(self, ev):
        w = int(self.width() * 0.5)
        self.slider.setGeometry((self.width() - w) // 2, self.height() - 34, w, 22)
        self._clamp_pan()
        self.ensure_loaded()
        super().resizeEvent(ev)

    # ---- data ------------------------------------------------------------

    def set_items(self, paths, select=None):
        self.gen += 1
        self.pool.clear()
        self.items = [Item(p) for p in paths]
        self._reindex()
        self.loaded = set()
        idx = self.index.get(select, 0) if select else 0
        self.cur = idx
        self.pos = float(idx)
        self.full_path = None
        self.full_pm = None
        self._full_wanted = None
        self.zoom = 1.0
        self.pan = QPointF(0, 0)
        self.anim.stop()
        self._sync_slider()
        self.ensure_loaded()
        if self.mode == "view":
            self._request_full()
        self.currentChanged.emit(self.cur)
        self.update()

    def _reindex(self):
        self.index = {it.path: i for i, it in enumerate(self.items)}

    def current_item(self):
        if 0 <= self.cur < len(self.items):
            return self.items[self.cur]
        return None

    def remove_index(self, i):
        if not (0 <= i < len(self.items)):
            return
        del self.items[i]
        self._reindex()
        self.loaded = {j for j, it in enumerate(self.items) if it.cover is not None}
        self.cur = max(0, min(self.cur, len(self.items) - 1))
        self.pos = float(self.cur)
        self.full_path = None
        self.full_pm = None
        self.anim.stop()
        self._sync_slider()
        self.ensure_loaded()
        if self.mode == "view":
            self.zoom, self.pan = 1.0, QPointF(0, 0)
            self._request_full()
        self.currentChanged.emit(self.cur)
        self.update()

    def ensure_loaded(self):
        n = len(self.items)
        if not n:
            return
        want = self.desired_bucket()
        lo = max(0, self.cur - LOAD_RADIUS)
        hi = min(n - 1, self.cur + LOAD_RADIUS)
        for i in range(lo, hi + 1):
            it = self.items[i]
            if it.failed or it.bucket >= want or it.loading >= want:
                continue
            it.loading = want
            self.pool.start(ThumbJob(self.gen, it.path, want, self.signals),
                            1000 - abs(i - self.cur))
        for i in [j for j in self.loaded if abs(j - self.cur) > KEEP_RADIUS]:
            it = self.items[i]
            it.cover = it.refl = None
            it.bucket = it.loading = 0
            self.loaded.discard(i)

    def _on_thumb(self, gen, path, bucket, img):
        if gen != self.gen:
            return
        i = self.index.get(path)
        if i is None:
            return
        it = self.items[i]
        if img.isNull():
            it.failed = True
            it.loading = 0
            self.update()
            return
        if abs(i - self.cur) > KEEP_RADIUS or bucket < it.bucket:
            it.loading = 0
            return
        pm = QPixmap.fromImage(img)
        if it.rot:
            pm = rotate_pixmap(pm, it.rot)
        it.cover = pm
        it.refl = None
        it.bucket = bucket
        it.loading = 0
        self.loaded.add(i)
        self.update()

    def _request_full(self):
        it = self.current_item()
        if it is None:
            return
        if self.full_path == it.path and self.full_pm is not None:
            return
        self.full_pm = None
        self.full_path = None
        self._full_wanted = it.path
        self.pool.start(FullJob(self.gen, it.path, self.signals), 2000)

    def _on_full(self, gen, path, img):
        if gen != self.gen or path != self._full_wanted:
            return
        i = self.index.get(path)
        if i is None:
            return
        if img.isNull():
            self.items[i].failed = True
            self.update()
            return
        pm = QPixmap.fromImage(img)
        if self.items[i].rot:
            pm = rotate_pixmap(pm, self.items[i].rot)
        self.full_pm = pm
        self.full_path = path
        self._clamp_pan()
        self.viewChanged.emit()
        self.update()

    def shutdown(self):
        self.pool.clear()
        self.pool.waitForDone(3000)

    # ---- navigation -------------------------------------------------------

    def go(self, idx, animate=True):
        if not self.items:
            return
        idx = max(0, min(len(self.items) - 1, int(idx)))
        if idx == self.cur:
            return
        self.cur = idx
        self._sync_slider()
        self.ensure_loaded()
        if self.mode == "view":
            self.pos = float(idx)
            self.zoom, self.pan = 1.0, QPointF(0, 0)
            self._request_full()
        elif animate:
            self._start_anim()
        else:
            self.pos = float(idx)
        self.currentChanged.emit(self.cur)
        self.update()

    def next(self):
        self.go(self.cur + 1)

    def prev(self):
        self.go(self.cur - 1)

    def _sync_slider(self):
        n = len(self.items)
        self.slider.blockSignals(True)
        self.slider.setRange(0, max(0, n - 1))
        self.slider.setValue(self.cur)
        self.slider.blockSignals(False)
        self.slider.setEnabled(n > 1)

    def set_slider_visible(self, on):
        self.slider_pref = on
        self.slider.setVisible(on and self.mode == "flow")

    def _start_anim(self):
        if not self.anim.isActive():
            self.clock.restart()
            self.anim.start()

    def _tick(self):
        dt = min(self.clock.restart() / 1000.0, 0.05)
        diff = self.cur - self.pos
        if abs(diff) < 0.003:
            self.pos = float(self.cur)
            self.anim.stop()
        else:
            self.pos += diff * (1.0 - math.exp(-dt * 12.0))
        self.update()

    def set_mode(self, mode):
        if mode == self.mode:
            return
        if mode == "view" and not self.items:
            return
        self.mode = mode
        self.slider.setVisible(self.slider_pref and mode == "flow")
        if mode == "view":
            self.anim.stop()
            self.pos = float(self.cur)
            self.zoom, self.pan = 1.0, QPointF(0, 0)
            self._request_full()
        else:
            self.pos = float(self.cur)
        self.modeChanged.emit(mode)
        self.update()

    # ---- rotation -----------------------------------------------------------

    def rotate_current(self, delta):
        it = self.current_item()
        if it is None:
            return
        it.rot = (it.rot + delta) % 360
        if it.cover is not None:
            it.cover = rotate_pixmap(it.cover, delta)
            it.refl = None
        if self.full_pm is not None and self.full_path == it.path:
            self.full_pm = rotate_pixmap(self.full_pm, delta)
        self.zoom, self.pan = 1.0, QPointF(0, 0)
        self.viewChanged.emit()
        self.update()

    # ---- zoom and panning (preview) -------------------------------------

    def _view_pixmap(self):
        it = self.current_item()
        if it is None:
            return None
        if self.full_pm is not None and self.full_path == it.path:
            return self.full_pm
        return it.cover

    def _fit(self, pm):
        m = 2 * self.border_w if self.border_on else 0
        return min(max(1, self.width() - m) / float(pm.width()),
                   max(1, self.height() - m) / float(pm.height()))

    def zoom_percent(self):
        it = self.current_item()
        if it is None or self.full_pm is None or self.full_path != it.path:
            return None
        return int(round(self._fit(self.full_pm) * self.zoom * 100))

    def _clamp_pan(self):
        pm = self._view_pixmap()
        if pm is None or self.mode != "view":
            return
        s = self._fit(pm) * self.zoom
        dw, dh = pm.width() * s, pm.height() * s
        lim_x = max(0.0, (dw - self.width()) / 2.0)
        lim_y = max(0.0, (dh - self.height()) / 2.0)
        self.pan = QPointF(max(-lim_x, min(lim_x, self.pan.x())),
                           max(-lim_y, min(lim_y, self.pan.y())))

    def zoom_by(self, factor, anchor=None):
        if self.mode != "view" or self._view_pixmap() is None:
            return
        new = max(0.05, min(40.0, self.zoom * factor))
        ratio = new / self.zoom
        center = QPointF(self.width() / 2.0, self.height() / 2.0)
        m = (anchor if anchor is not None else center) - center
        self.pan = m - (m - self.pan) * ratio
        self.zoom = new
        self._clamp_pan()
        self.viewChanged.emit()
        self.update()

    def zoom_fit(self):
        self.zoom, self.pan = 1.0, QPointF(0, 0)
        self.viewChanged.emit()
        self.update()

    def zoom_actual(self):
        it = self.current_item()
        if (self.mode != "view" or it is None or self.full_pm is None
                or self.full_path != it.path):
            return
        self.zoom = 1.0 / self._fit(self.full_pm)
        self.pan = QPointF(0, 0)
        self.viewChanged.emit()
        self.update()

    def toggle_actual(self):
        pct = self.zoom_percent()
        if pct is not None and abs(pct - 100) <= 1:
            self.zoom_fit()
        else:
            self.zoom_actual()

    def set_border(self, on=None, width=None, color=None):
        if on is not None:
            self.border_on = bool(on)
        if width is not None:
            self.border_w = int(width)
        if color is not None:
            self.border_color = QColor(color)
        self._clamp_pan()
        self.viewChanged.emit()
        self.update()

    # ---- background -------------------------------------------------------------

    def set_background(self, mode, c1=None, c2=None, image=None):
        self.bg["mode"] = mode
        if c1 is not None:
            self.bg["c1"] = QColor(c1)
        if c2 is not None:
            self.bg["c2"] = QColor(c2)
        if image is not None:
            self.bg["image"] = image
            self._bg_img = QPixmap(image) if image else None
        self._bg_pm = None
        self.update()

    def _background(self):
        w, h = max(1, self.width()), max(1, self.height())
        key = (w, h, self.bg["mode"], self.bg["c1"].rgba(),
               self.bg["c2"].rgba(), self.bg["image"])
        if self._bg_pm is not None and self._bg_key == key:
            return self._bg_pm
        pm = QPixmap(w, h)
        pm.fill(self.bg["c1"])
        q = QPainter(pm)
        mode = self.bg["mode"]
        if mode == "image" and self._bg_img is not None and not self._bg_img.isNull():
            s = self._bg_img.scaled(w, h, Qt.KeepAspectRatioByExpanding,
                                    Qt.SmoothTransformation)
            q.drawPixmap((w - s.width()) // 2, (h - s.height()) // 2, s)
            q.fillRect(0, 0, w, h, QColor(0, 0, 0, 110))
        elif mode == "gradient":
            g = QLinearGradient(0, 0, 0, h)
            g.setColorAt(0.0, self.bg["c1"])
            g.setColorAt(1.0, self.bg["c2"])
            q.fillRect(0, 0, w, h, QBrush(g))
        q.end()
        self._bg_pm, self._bg_key = pm, key
        return pm

    def foreground(self):
        mode = self.bg["mode"]
        if mode == "image":
            return QColor(240, 240, 240)
        cols = [self.bg["c1"]] + ([self.bg["c2"]] if mode == "gradient" else [])
        lum = sum(0.299 * c.red() + 0.587 * c.green() + 0.114 * c.blue()
                  for c in cols) / len(cols)
        return QColor(245, 245, 245) if lum < 150 else QColor(30, 30, 30)

    # ---- painting -------------------------------------------------------

    def paintEvent(self, ev):
        p = QPainter(self)
        p.drawPixmap(0, 0, self._background())
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.SmoothPixmapTransform, True)
        if not self.items:
            self._paint_message(p, "No photos\nOpen a folder (Ctrl+O) "
                                   "or drop a photo or a folder here")
        elif self.mode == "view":
            self._paint_view(p)
        else:
            self._paint_flow(p)
        p.end()

    def _paint_message(self, p, text):
        p.setPen(self.foreground())
        f = QFont(self.font())
        f.setPointSizeF(max(9.0, f.pointSizeF()) + 3)
        p.setFont(f)
        p.drawText(QRectF(self.rect()), Qt.AlignCenter, text)

    def _paint_view(self, p):
        pm = self._view_pixmap()
        it = self.current_item()
        if pm is None:
            self._paint_message(p, "Cannot load the image" if it.failed
                                else "Loading…")
            return
        s = self._fit(pm) * self.zoom
        dw, dh = pm.width() * s, pm.height() * s
        cx = self.width() / 2.0 + self.pan.x()
        cy = self.height() / 2.0 + self.pan.y()
        target = QRectF(cx - dw / 2.0, cy - dh / 2.0, dw, dh)
        if self.border_on and self.border_w > 0:
            b = float(self.border_w)
            p.fillRect(target.adjusted(-b, -b, b, b), self.border_color)
        p.drawPixmap(target, pm, QRectF(pm.rect()))

    def _paint_flow(self, p):
        W, H = self.width(), self.height()
        box = self.box()
        avail = H - 96
        top = max(8.0, (avail - 1.42 * box) / 2.0)
        base_y = top + box
        cx0 = W / 2.0
        n = len(self.items)
        first = max(0, int(math.floor(self.pos - VISIBLE_RADIUS)))
        last = min(n - 1, int(math.ceil(self.pos + VISIBLE_RADIUS)))
        order = sorted(range(first, last + 1), key=lambda i: -abs(i - self.pos))
        self._hits = []
        for i in order:
            self._paint_cover(p, i, i - self.pos, cx0, base_y, box)

        # caption below the covers
        fg = self.foreground()
        it = self.items[self.cur]
        f = QFont(self.font())
        f.setPointSizeF(max(9.0, f.pointSizeF()) + 2)
        f.setBold(True)
        p.setFont(f)
        p.setPen(fg)
        fm = QFontMetrics(f)
        name = fm.elidedText(it.name, Qt.ElideMiddle, int(W * 0.8))
        p.drawText(QRectF(0, H - 82, W, 24), Qt.AlignCenter, name)
        f2 = QFont(self.font())
        p.setFont(f2)
        c = QColor(fg)
        c.setAlpha(170)
        p.setPen(c)
        p.drawText(QRectF(0, H - 58, W, 20), Qt.AlignCenter,
                   "%d / %d" % (self.cur + 1, n))

    def _paint_cover(self, p, i, d, cx0, base_y, box):
        it = self.items[i]
        ad = abs(d)
        t = max(-1.0, min(1.0, d))
        gap, step = box * SIDE_GAP, box * SIDE_STEP
        x = cx0 + math.copysign(min(ad, 1.0) * gap + max(ad - 1.0, 0.0) * step, d)
        sc = 1.0 - (1.0 - SIDE_SCALE) * min(ad, 1.0)

        # fade towards the window edges (and towards the end of the visible range of covers)
        fx = abs(x - cx0) / max(1.0, cx0)
        if fx <= EDGE_FADE_START:
            fade = 1.0
        else:
            fade = max(0.0, (1.0 - fx) / max(0.01, 1.0 - EDGE_FADE_START))
        fade = min(fade, max(0.0, min(1.0, (VISIBLE_RADIUS - ad) / 3.0)))
        if fade <= 0.01:
            return

        ang = math.radians(COVER_ANGLE * t * COVER_SIGN)
        cam = max(self.width(), 700) * 1.3
        persp = QTransform(math.cos(ang), 0.0, -math.sin(ang) / cam,
                           0.0, 1.0, 0.0,
                           0.0, 0.0, 1.0)

        pm = it.cover
        p.save()
        p.translate(x, base_y)
        p.setTransform(persp, True)
        p.setOpacity(fade)
        if pm is None:
            k = sc
            p.scale(k, k)
            w, h = box * 0.85, box * 0.64
            rect = QRectF(-w / 2.0, -h, w, h)
            p.fillRect(rect, QColor(128, 128, 128, 70))
            p.setPen(self.foreground())
            f = QFont(self.font())
            f.setPointSizeF(max(6.0, f.pointSizeF() / max(k, 0.3)))
            p.setFont(f)
            p.drawText(rect, Qt.AlignCenter, "⚠" if it.failed else "…")
        else:
            w, h = pm.width(), pm.height()
            k = box / float(max(w, h)) * sc
            p.scale(k, k)
            rect = QRectF(-w / 2.0, -h, w, h)
            b = (self.border_w / k) if (self.border_on and self.border_w > 0) else 0.0
            if b:
                rect = rect.adjusted(-b, -b, b, b)
                p.fillRect(rect, self.border_color)
            p.drawPixmap(QPointF(-w / 2.0, -h), pm)
            shade = int(95 * min(ad, 1.0))
            if shade:
                p.fillRect(rect, QColor(0, 0, 0, shade))
            if it.refl is None:
                it.refl = make_reflection(pm)
            p.setOpacity(fade * 0.55 * (1.0 - 0.35 * min(ad, 1.0)))
            p.drawPixmap(QPointF(-w / 2.0, 2.0 + 2.0 * b), it.refl)
            if b:
                # reflection of the border: a strip below the photo and the side edges,
                # fading the same way as the reflection (alpha 120 -> 0)
                y0 = 2.0 + b
                y1 = 2.0 + 2.0 * b + it.refl.height()
                col = QColor(self.border_color)
                col.setAlpha(120)
                end = QColor(col)
                end.setAlpha(0)
                g = QLinearGradient(0, y0, 0, y1)
                g.setColorAt(0.0, col)
                g.setColorAt(1.0, end)
                gb = QBrush(g)
                p.fillRect(QRectF(-w / 2.0 - b, y0, w + 2.0 * b, b), gb)
                p.fillRect(QRectF(-w / 2.0 - b, y0 + b, b, y1 - y0 - b), gb)
                p.fillRect(QRectF(w / 2.0, y0 + b, b, y1 - y0 - b), gb)
            p.setOpacity(fade)
        poly = p.worldTransform().map(QPolygonF(rect))
        p.restore()
        if fade > 0.15:         # nearly invisible covers do not react to clicks
            self._hits.append((i, poly))

    def hit(self, pos):
        pt = QPointF(pos)
        for idx, poly in reversed(self._hits):
            if poly.containsPoint(pt, Qt.OddEvenFill):
                return idx
        return None

    # ---- mouse ------------------------------------------------------------

    def mousePressEvent(self, ev):
        self.setFocus()
        if ev.button() == Qt.LeftButton:
            self._press_pos = ev.pos()
            self._press_cur = self.cur
            self._pan_start = QPointF(self.pan)
            self._dragging = False

    def mouseMoveEvent(self, ev):
        if self._press_pos is None or not (ev.buttons() & Qt.LeftButton):
            return
        d = ev.pos() - self._press_pos
        if not self._dragging and d.manhattanLength() > 6:
            self._dragging = True
            self.setCursor(Qt.ClosedHandCursor)
        if not self._dragging:
            return
        if self.mode == "flow":
            step = max(40.0, self.box() * 0.28)
            self.go(self._press_cur - int(round(d.x() / step)))
        else:
            self.pan = self._pan_start + QPointF(d)
            self._clamp_pan()
            self.update()

    def mouseReleaseEvent(self, ev):
        if ev.button() != Qt.LeftButton or self._press_pos is None:
            return
        if self._dragging:
            self.unsetCursor()
        elif self.mode == "flow":
            idx = self.hit(ev.pos())
            self._click_idx = idx
            if idx is not None:
                self.go(idx)
        self._press_pos = None
        self._dragging = False

    def mouseDoubleClickEvent(self, ev):
        if ev.button() != Qt.LeftButton:
            return
        if self.mode == "flow":
            # the covers may have already moved after the first click,
            # so we use the photo hit by the first click
            idx = self._click_idx if self._click_idx is not None else self.hit(ev.pos())
            self._click_idx = None
            if idx is not None:
                self.go(idx)
                self.openRequested.emit()
        else:
            self.toggle_actual()

    def wheelEvent(self, ev):
        dy = ev.angleDelta().y() or ev.angleDelta().x()
        if not dy:
            return
        if self.mode == "view":
            self.zoom_by(1.15 ** (dy / 120.0), QPointF(ev.pos()))
            return
        self._wheel_acc += dy
        steps = int(self._wheel_acc / 120)
        if steps:
            self._wheel_acc -= steps * 120
            self.go(self.cur - steps)


# --------------------------------------------------------------------------
# Main window
# --------------------------------------------------------------------------

class MainWindow(QMainWindow):
    def __init__(self, start=None):
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.setWindowIcon(QIcon.fromTheme("image-x-generic"))
        self.setAcceptDrops(True)
        self.resize(1200, 760)

        self.cfg = QSettings()
        self.exts = supported_exts()
        self.folder = None
        self.recursive = self.cfg.value("recursive", False, type=bool)
        self.sort_key = self.cfg.value("sort/key", "name", type=str)
        self.sort_desc = self.cfg.value("sort/desc", False, type=bool)
        self.interval = self.cfg.value("slideshow/interval", 3, type=int)
        self._was_maximized = False

        self.view = PhotoView(self)
        self.setCentralWidget(self.view)
        self.status_lbl = QLabel()
        self.show_lbl = QLabel()
        self.statusBar().addWidget(self.status_lbl, 1)
        self.statusBar().addPermanentWidget(self.show_lbl)

        self.show_timer = QTimer(self)
        self.show_timer.timeout.connect(self._slide_next)

        self._build_actions()
        self._build_menus()

        self.view.currentChanged.connect(self._on_current)
        self.view.viewChanged.connect(self.update_status)
        self.view.modeChanged.connect(self._on_mode)
        self.view.openRequested.connect(lambda: self.view.set_mode("view"))
        self.view.customContextMenuRequested.connect(self._context_menu)

        geo = self.cfg.value("window/geometry")
        if geo is not None:
            self.restoreGeometry(geo)
        self._load_background()
        self._apply_border()
        self.statusBar().setVisible(self.act_status.isChecked())
        self.view.set_slider_visible(self.act_slider.isChecked())
        self._on_mode("flow")

        self._open_start(start)
        self.view.setFocus()

    # ---- actions and menus ------------------------------------------------------

    def _act(self, text, slot=None, keys=None, checkable=False, checked=False):
        a = QAction(text, self)
        if keys is not None:
            if not isinstance(keys, (list, tuple)):
                keys = [keys]
            a.setShortcuts([QKeySequence(k) for k in keys])
        if checkable:
            a.setCheckable(True)
            a.setChecked(checked)
            if slot:
                a.toggled.connect(slot)
        elif slot:
            a.triggered.connect(lambda _checked=False, s=slot: s())
        self.addAction(a)       # shortcuts also work when the menu is hidden
        return a

    def _build_actions(self):
        v = self.view
        K = Qt
        # File
        self.act_open_dir = self._act("Open folder…", self.open_folder_dialog,
                                      QKeySequence.Open)
        self.act_open_file = self._act("Open file…", self.open_file_dialog,
                                       "Ctrl+Shift+O")
        self.act_recursive = self._act("Include subfolders", self._set_recursive,
                                       checkable=True, checked=self.recursive)
        self.act_refresh = self._act("Refresh", self.reload, "Ctrl+R")
        self.act_copy = self._act("Copy image to clipboard", self.copy_image,
                                  QKeySequence.Copy)
        self.act_reveal = self._act("Show in file manager", self.reveal)
        self.act_wallpaper = self._act("Set as desktop background", self.set_wallpaper)
        self.act_props = self._act("Properties", self.show_properties, "Alt+Return")
        self.act_trash = self._act("Move to trash", self.trash_current,
                                   QKeySequence.Delete)
        self.act_quit = self._act("Quit", self.close, QKeySequence.Quit)

        # Go
        self.act_prev = self._act("Previous", v.prev, [K.Key_Left, K.Key_Backspace])
        self.act_next = self._act("Next", v.next, [K.Key_Right, K.Key_Space])
        self.act_first = self._act("First", lambda: v.go(0), K.Key_Home)
        self.act_last = self._act("Last", lambda: v.go(len(v.items) - 1), K.Key_End)
        self.act_back10 = self._act("Back 10", lambda: v.go(v.cur - 10), K.Key_PageUp)
        self.act_fwd10 = self._act("Forward 10", lambda: v.go(v.cur + 10), K.Key_PageDown)
        self.act_goto = self._act("Go to number…", self.goto_dialog, "Ctrl+G")

        # View
        self.act_toggle = self._act("Toggle coverflow / preview", self.toggle_view,
                                    [K.Key_Return, K.Key_Enter])
        self.act_full = self._act("Full screen", self.toggle_fullscreen, K.Key_F11)
        self.act_slideshow = self._act("Slideshow", self.set_slideshow, K.Key_F5,
                                       checkable=True)
        self.act_zoom_in = self._act("Zoom in", lambda: v.zoom_by(1.25),
                                     [K.Key_Plus, K.Key_Equal, QKeySequence.ZoomIn])
        self.act_zoom_out = self._act("Zoom out", lambda: v.zoom_by(1 / 1.25),
                                      [K.Key_Minus, QKeySequence.ZoomOut])
        self.act_zoom_fit = self._act("Fit to window", v.zoom_fit, K.Key_0)
        self.act_zoom_100 = self._act("Actual size (100%)", v.zoom_actual, K.Key_1)
        self.act_rot_r = self._act("Rotate clockwise", lambda: v.rotate_current(90), K.Key_R)
        self.act_rot_l = self._act("Rotate counterclockwise", lambda: v.rotate_current(-90), K.Key_L)
        self.act_status = self._act(
            "Status bar", self._set_status_visible, checkable=True,
            checked=self.cfg.value("view/statusbar", True, type=bool))
        self.act_slider = self._act(
            "Navigation slider", self._set_slider_visible, checkable=True,
            checked=self.cfg.value("view/slider", True, type=bool))
        self.border_width = self.cfg.value("border/width", 3, type=int)
        self.act_border = self._act(
            "Photo border", self._set_border_on, "Ctrl+B", checkable=True,
            checked=self.cfg.value("border/on", True, type=bool))
        self.act_border_color = self._act("Border color…", self.pick_border_color)

        # Background
        self.act_bg_next = self._act("Next background", self.next_background, K.Key_B)
        self.act_bg_color = self._act("Custom color…", self.pick_bg_color)
        self.act_bg_grad = self._act("Custom gradient…", self.pick_bg_gradient)
        self.act_bg_image = self._act("Image as background…", self.pick_bg_image)
        self.act_bg_clear = self._act("Remove background image", self.clear_bg_image)

        # Help
        self.act_help = self._act("Keyboard shortcuts", self.show_help, K.Key_F1)
        self.act_about = self._act("About", self.show_about)

    def _build_menus(self):
        mb = self.menuBar()

        m = mb.addMenu("&File")
        for a in (self.act_open_dir, self.act_open_file, self.act_recursive,
                  self.act_refresh):
            m.addAction(a)
        m.addSeparator()
        for a in (self.act_copy, self.act_wallpaper, self.act_reveal,
                  self.act_props, self.act_trash):
            m.addAction(a)
        m.addSeparator()
        m.addAction(self.act_quit)

        m = mb.addMenu("&Go")
        for a in (self.act_prev, self.act_next, self.act_first, self.act_last):
            m.addAction(a)
        m.addSeparator()
        for a in (self.act_back10, self.act_fwd10, self.act_goto):
            m.addAction(a)

        m = mb.addMenu("&View")
        for a in (self.act_toggle, self.act_full, self.act_slideshow):
            m.addAction(a)
        sub = m.addMenu("Slideshow interval")
        grp = QActionGroup(self)
        grp.setExclusive(True)
        for sec in SLIDESHOW_INTERVALS:
            a = QAction("%d s" % sec, self)
            a.setCheckable(True)
            a.setChecked(sec == self.interval)
            a.triggered.connect(lambda _c=False, s=sec: self._set_interval(s))
            grp.addAction(a)
            sub.addAction(a)
        m.addSeparator()
        for a in (self.act_zoom_in, self.act_zoom_out, self.act_zoom_fit,
                  self.act_zoom_100):
            m.addAction(a)
        m.addSeparator()
        m.addAction(self.act_rot_r)
        m.addAction(self.act_rot_l)
        m.addSeparator()
        sub = m.addMenu("Sort by")
        grp = QActionGroup(self)
        grp.setExclusive(True)
        for label, key in (("Name", "name"), ("Date modified", "date"),
                           ("File size", "size")):
            a = QAction(label, self)
            a.setCheckable(True)
            a.setChecked(key == self.sort_key)
            a.triggered.connect(lambda _c=False, k=key: self._set_sort(k))
            grp.addAction(a)
            sub.addAction(a)
        sub.addSeparator()
        self.act_desc = QAction("Descending", self)
        self.act_desc.setCheckable(True)
        self.act_desc.setChecked(self.sort_desc)
        self.act_desc.toggled.connect(self._set_sort_desc)
        sub.addAction(self.act_desc)
        m.addSeparator()
        sub = m.addMenu("Border")
        sub.addAction(self.act_border)
        wsub = sub.addMenu("Thickness")
        grp = QActionGroup(self)
        grp.setExclusive(True)
        for px in (1, 2, 3, 5, 8, 12):
            a = QAction("%d px" % px, self)
            a.setCheckable(True)
            a.setChecked(px == self.border_width)
            a.triggered.connect(lambda _c=False, v=px: self._set_border_width(v))
            grp.addAction(a)
            wsub.addAction(a)
        sub.addAction(self.act_border_color)
        m.addSeparator()
        m.addAction(self.act_status)
        m.addAction(self.act_slider)

        # Background
        m = mb.addMenu("&Background")
        self.bg_actions = []
        for idx, (label, _mode, _c1, _c2) in enumerate(BG_PRESETS):
            a = QAction(label, self)
            a.setCheckable(True)
            a.triggered.connect(lambda _c=False, i=idx: self.apply_preset(i))
            self.bg_actions.append(a)
            m.addAction(a)
            if idx == 4:
                m.addSeparator()
        m.addSeparator()
        for a in (self.act_bg_color, self.act_bg_grad, self.act_bg_image,
                  self.act_bg_clear, self.act_bg_next):
            m.addAction(a)

        m = mb.addMenu("&Help")
        m.addAction(self.act_help)
        m.addAction(self.act_about)

    def _context_menu(self, point):
        m = QMenu(self)
        for a in (self.act_toggle, self.act_full, self.act_slideshow):
            m.addAction(a)
        m.addSeparator()
        for a in (self.act_rot_r, self.act_rot_l, self.act_copy):
            m.addAction(a)
        m.addSeparator()
        m.addAction(self.act_bg_next)
        m.addAction(self.act_open_dir)
        m.addSeparator()
        for a in (self.act_wallpaper, self.act_reveal, self.act_props,
                  self.act_trash):
            m.addAction(a)
        m.exec_(self.view.mapToGlobal(point))

    # ---- opening --------------------------------------------------------

    def _open_start(self, start):
        if start and os.path.isfile(start):
            self.open_path(start)
        elif start and os.path.isdir(start):
            self.open_folder(start)
        else:
            last = self.cfg.value("last_folder", "", type=str)
            if last and os.path.isdir(last):
                self.open_folder(last)
                return
            pics = QStandardPaths.writableLocation(QStandardPaths.PicturesLocation)
            if pics and os.path.isdir(pics):
                self.open_folder(pics)
            else:
                self.view.set_items([])
                self.update_status()

    def open_folder_dialog(self):
        start = self.folder or QStandardPaths.writableLocation(
            QStandardPaths.PicturesLocation)
        d = QFileDialog.getExistingDirectory(self, "Open photo folder", start)
        if d:
            self.open_folder(d)

    def open_file_dialog(self):
        pats = " ".join("*.%s" % e for e in sorted(self.exts))
        f, _ = QFileDialog.getOpenFileName(
            self, "Open photo", self.folder or "",
            "Images (%s);;All files (*)" % pats)
        if f:
            self.open_path(f)

    def open_path(self, path):
        if os.path.isdir(path):
            self.open_folder(path)
        elif os.path.isfile(path):
            self.open_folder(os.path.dirname(os.path.abspath(path)),
                             select=os.path.abspath(path))

    def open_folder(self, folder, select=None):
        folder = os.path.abspath(folder)
        self.folder = folder
        paths = sort_paths(scan_images(folder, self.recursive, self.exts),
                           self.sort_key, self.sort_desc)
        self.view.set_items(paths, select)
        self.cfg.setValue("last_folder", folder)
        if not paths:
            self.statusBar().showMessage("No supported photos in: " + folder, 5000)
            self.view.set_mode("flow")
        self.update_status()

    def reload(self):
        if not self.folder:
            return
        it = self.view.current_item()
        self.open_folder(self.folder, it.path if it else None)

    def dragEnterEvent(self, ev):
        if ev.mimeData().hasUrls():
            ev.acceptProposedAction()

    def dropEvent(self, ev):
        for url in ev.mimeData().urls():
            if url.isLocalFile():
                self.open_path(url.toLocalFile())
                break

    # ---- view settings -------------------------------------------------

    def _set_recursive(self, on):
        self.recursive = on
        self.cfg.setValue("recursive", on)
        self.reload()

    def _set_sort(self, key):
        self.sort_key = key
        self.cfg.setValue("sort/key", key)
        self.reload()

    def _set_sort_desc(self, on):
        self.sort_desc = on
        self.cfg.setValue("sort/desc", on)
        self.reload()

    def _set_status_visible(self, on):
        self.cfg.setValue("view/statusbar", on)
        self.statusBar().setVisible(on and not self.isFullScreen())

    def _apply_border(self):
        self.view.set_border(self.act_border.isChecked(), self.border_width,
                             self.cfg.value("border/color", "#ffffff", type=str))

    def _set_border_on(self, on):
        self.cfg.setValue("border/on", on)
        self._apply_border()

    def _set_border_width(self, px):
        self.border_width = px
        self.cfg.setValue("border/width", px)
        self._apply_border()

    def pick_border_color(self):
        cur = QColor(self.cfg.value("border/color", "#ffffff", type=str))
        c = QColorDialog.getColor(cur, self, "Border color")
        if c.isValid():
            self.cfg.setValue("border/color", c.name())
            if not self.act_border.isChecked():
                self.act_border.setChecked(True)     # will call _set_border_on
            else:
                self._apply_border()

    def _set_slider_visible(self, on):
        self.cfg.setValue("view/slider", on)
        self.view.set_slider_visible(on)

    def toggle_view(self):
        self.view.set_mode("flow" if self.view.mode == "view" else "view")

    def toggle_fullscreen(self):
        if self.isFullScreen():
            if self._was_maximized:
                self.showMaximized()
            else:
                self.showNormal()
            fs = False
        else:
            self._was_maximized = self.isMaximized()
            self.showFullScreen()
            fs = True
        self.menuBar().setVisible(not fs)
        self.statusBar().setVisible(not fs and self.act_status.isChecked())
        self.view.setFocus()

    def keyPressEvent(self, ev):
        if ev.key() == Qt.Key_Escape:
            if self.view.mode == "view":
                self.view.set_mode("flow")
                return
            if self.isFullScreen():
                self.toggle_fullscreen()
                return
        super().keyPressEvent(ev)

    def _on_mode(self, mode):
        in_view = (mode == "view")
        for a in (self.act_zoom_in, self.act_zoom_out, self.act_zoom_fit,
                  self.act_zoom_100):
            a.setEnabled(in_view)
        self.update_status()

    def _on_current(self, _idx):
        if self.show_timer.isActive():
            self.show_timer.start()        # restart the countdown
        self.update_status()

    # ---- slideshow -----------------------------------------------------

    def _set_interval(self, sec):
        self.interval = sec
        self.cfg.setValue("slideshow/interval", sec)
        if self.show_timer.isActive():
            self.show_timer.start(sec * 1000)
            self.update_status()

    def set_slideshow(self, on):
        if on and len(self.view.items) > 1:
            self.show_timer.start(self.interval * 1000)
        else:
            self.show_timer.stop()
            if on:      # nothing to show
                self.act_slideshow.blockSignals(True)
                self.act_slideshow.setChecked(False)
                self.act_slideshow.blockSignals(False)
        self.update_status()

    def _slide_next(self):
        v = self.view
        if len(v.items) < 2:
            self.act_slideshow.setChecked(False)
            return
        v.go(0 if v.cur >= len(v.items) - 1 else v.cur + 1)

    # ---- background ---------------------------------------------------------------

    def _load_background(self):
        mode = self.cfg.value("bg/mode", "solid", type=str)
        c1 = self.cfg.value("bg/c1", "#000000", type=str)
        c2 = self.cfg.value("bg/c2", "#3b3b42", type=str)
        img = self.cfg.value("bg/image", "", type=str)
        if mode == "image" and not (img and os.path.isfile(img)):
            mode = "solid"
        self.view.set_background(mode, c1, c2, img if mode == "image" else "")
        self._sync_bg_checks()

    def _save_background(self):
        b = self.view.bg
        self.cfg.setValue("bg/mode", b["mode"])
        self.cfg.setValue("bg/c1", b["c1"].name())
        self.cfg.setValue("bg/c2", b["c2"].name())
        self.cfg.setValue("bg/image", b["image"])

    def _preset_index(self):
        b = self.view.bg
        for i, (_l, mode, c1, c2) in enumerate(BG_PRESETS):
            if mode != b["mode"] or QColor(c1) != b["c1"]:
                continue
            if mode == "gradient" and QColor(c2) != b["c2"]:
                continue
            return i
        return -1

    def _sync_bg_checks(self):
        cur = self._preset_index()
        for i, a in enumerate(self.bg_actions):
            a.setChecked(i == cur)
        self.act_bg_clear.setEnabled(self.view.bg["mode"] == "image")

    def apply_preset(self, idx):
        _label, mode, c1, c2 = BG_PRESETS[idx]
        self.view.set_background(mode, c1, c2 or c1, "")
        self._save_background()
        self._sync_bg_checks()

    def next_background(self):
        cur = self._preset_index()
        self.apply_preset((cur + 1) % len(BG_PRESETS))

    def pick_bg_color(self):
        c = QColorDialog.getColor(self.view.bg["c1"], self, "Background color")
        if c.isValid():
            self.view.set_background("solid", c, c, "")
            self._save_background()
            self._sync_bg_checks()

    def pick_bg_gradient(self):
        top = QColorDialog.getColor(self.view.bg["c1"], self, "Gradient: top color")
        if not top.isValid():
            return
        bottom = QColorDialog.getColor(self.view.bg["c2"], self,
                                       "Gradient: bottom color")
        if not bottom.isValid():
            return
        self.view.set_background("gradient", top, bottom, "")
        self._save_background()
        self._sync_bg_checks()

    def pick_bg_image(self):
        pats = " ".join("*.%s" % e for e in sorted(self.exts))
        f, _ = QFileDialog.getOpenFileName(
            self, "Background image", self.folder or "", "Images (%s)" % pats)
        if not f:
            return
        if QPixmap(f).isNull():
            QMessageBox.warning(self, APP_NAME, "Cannot load this image.")
            return
        self.view.set_background("image", image=f)
        self._save_background()
        self._sync_bg_checks()

    def clear_bg_image(self):
        self.apply_preset(1)

    # ---- file operations -------------------------------------------------

    def copy_image(self):
        it = self.view.current_item()
        if it is None:
            return
        reader = QImageReader(it.path)
        reader.setAutoTransform(True)
        img = reader.read()
        if img.isNull():
            return
        if it.rot:
            t = QTransform()
            t.rotate(it.rot)
            img = img.transformed(t, Qt.SmoothTransformation)
        QApplication.clipboard().setImage(img)
        self.statusBar().showMessage("Image copied to clipboard", 2500)

    def reveal(self):
        it = self.view.current_item()
        if it is not None:
            QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.dirname(it.path)))

    def set_wallpaper(self):
        it = self.view.current_item()
        if it is None:
            return
        path = it.path

        # a photo rotated in the program is saved as a separate file
        if it.rot:
            reader = QImageReader(it.path)
            reader.setAutoTransform(True)
            img = reader.read()
            if img.isNull():
                QMessageBox.warning(self, APP_NAME, "Cannot load the photo.")
                return
            t = QTransform()
            t.rotate(it.rot)
            img = img.transformed(t, Qt.SmoothTransformation)
            ddir = QStandardPaths.writableLocation(QStandardPaths.AppDataLocation)
            os.makedirs(ddir, exist_ok=True)
            path = os.path.join(ddir, "wallpaper-%d.png" % int(datetime.now().timestamp()))
            if not img.save(path, "PNG"):
                QMessageBox.warning(self, APP_NAME, "Could not save the rotated photo.")
                return

        env = ((os.environ.get("XDG_CURRENT_DESKTOP") or "") + ":" +
               (os.environ.get("DESKTOP_SESSION") or "")).lower()
        uri = QUrl.fromLocalFile(path).toString()
        has = shutil.which
        cmds = []
        name = ""

        def has_word(*words):
            return any(w in env for w in words)

        if has_word("cinnamon") and has("gsettings"):
            name = "Cinnamon"
            base = ["gsettings", "set", "org.cinnamon.desktop.background"]
            cmds = [base + ["picture-uri", uri], base + ["picture-options", "zoom"]]
        elif has_word("mate") and has("gsettings"):
            name = "MATE"
            base = ["gsettings", "set", "org.mate.background"]
            cmds = [base + ["picture-filename", path], base + ["picture-options", "zoom"]]
        elif has_word("gnome", "unity", "budgie", "pantheon", "ubuntu", "pop") \
                and has("gsettings"):
            name = "GNOME"
            base = ["gsettings", "set", "org.gnome.desktop.background"]
            cmds = [base + ["picture-uri", uri], base + ["picture-uri-dark", uri],
                    base + ["picture-options", "zoom"]]
        elif has_word("xfce") and has("xfconf-query"):
            name = "Xfce"
            try:
                out = subprocess.run(["xfconf-query", "-c", "xfce4-desktop", "-l"],
                                     capture_output=True, text=True).stdout
            except OSError:
                out = ""
            props = [l.strip() for l in out.splitlines()
                     if l.strip().endswith("/last-image")]
            cmds = [["xfconf-query", "-c", "xfce4-desktop", "-p", pr, "-s", path]
                    for pr in props]
        elif has_word("kde", "plasma") and has("plasma-apply-wallpaperimage"):
            name = "KDE Plasma"
            cmds = [["plasma-apply-wallpaperimage", path]]
        elif has_word("lxqt") and has("pcmanfm-qt"):
            name = "LXQt"
            cmds = [["pcmanfm-qt", "--set-wallpaper", path, "--wallpaper-mode=zoom"]]
        elif has_word("lxde") and has("pcmanfm"):
            name = "LXDE"
            cmds = [["pcmanfm", "--set-wallpaper", path, "--wallpaper-mode=crop"]]
        elif has("feh"):
            name = "feh (until the end of the session only)"
            cmds = [["feh", "--bg-fill", path]]

        if not cmds:
            QMessageBox.warning(
                self, APP_NAME,
                "Could not recognize the desktop environment (%s), so the desktop "
                "background cannot be set.\nPlease set it manually in the system settings."
                % (env.strip(":") or "no information"))
            return

        ok = True
        for c in cmds:
            try:
                r = subprocess.run(c, capture_output=True, timeout=15)
                ok = ok and r.returncode == 0
            except (OSError, subprocess.SubprocessError):
                ok = False
        if ok:
            self.statusBar().showMessage("Desktop background set (%s)" % name, 4000)
        else:
            QMessageBox.warning(self, APP_NAME,
                                "Could not set the desktop background (%s)." % name)

    def show_properties(self):
        it = self.view.current_item()
        if it is None:
            return
        try:
            st = os.stat(it.path)
            size = human_size(st.st_size)
            mtime = datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M:%S")
        except OSError:
            size = mtime = "?"
        dims = image_dims(it.path)
        fmt = os.path.splitext(it.name)[1][1:].upper() or "?"
        text = ("<table cellspacing='6'>"
                "<tr><td><b>Name:</b></td><td>%s</td></tr>"
                "<tr><td><b>Folder:</b></td><td>%s</td></tr>"
                "<tr><td><b>Format:</b></td><td>%s</td></tr>"
                "<tr><td><b>Dimensions:</b></td><td>%s</td></tr>"
                "<tr><td><b>File size:</b></td><td>%s</td></tr>"
                "<tr><td><b>Modified:</b></td><td>%s</td></tr></table>") % (
            self._esc(it.name), self._esc(os.path.dirname(it.path)), fmt,
            "%d × %d px" % dims if dims else "?", size, mtime)
        QMessageBox.information(self, "Properties", text)

    @staticmethod
    def _esc(s):
        return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

    def trash_current(self):
        it = self.view.current_item()
        if it is None:
            return
        gio = shutil.which("gio")
        trash_put = shutil.which("trash-put")
        if gio or trash_put:
            q = "Move to trash?\n\n%s" % it.name
        else:
            q = ("No trash tool found (gio / trash-put).\n"
                 "Delete the file PERMANENTLY?\n\n%s" % it.name)
        if QMessageBox.question(self, "Delete photo", q,
                                QMessageBox.Yes | QMessageBox.No,
                                QMessageBox.No) != QMessageBox.Yes:
            return
        ok = False
        try:
            if gio:
                ok = subprocess.run([gio, "trash", it.path],
                                    capture_output=True).returncode == 0
            elif trash_put:
                ok = subprocess.run([trash_put, it.path],
                                    capture_output=True).returncode == 0
            else:
                os.remove(it.path)
                ok = True
        except OSError:
            ok = False
        if ok:
            self.view.remove_index(self.view.cur)
            if not self.view.items:
                self.view.set_mode("flow")
            self.update_status()
        else:
            QMessageBox.warning(self, APP_NAME, "Could not delete the file.")

    def goto_dialog(self):
        n = len(self.view.items)
        if not n:
            return
        v, ok = QInputDialog.getInt(self, "Go to number", "Photo number:",
                                    self.view.cur + 1, 1, n)
        if ok:
            self.view.go(v - 1)

    # ---- status ------------------------------------------------------------

    def update_status(self):
        v = self.view
        it = v.current_item()
        if self.show_timer.isActive():
            self.show_lbl.setText("▶ slideshow (%d s)  " % self.interval)
        else:
            self.show_lbl.setText("")
        if it is None:
            self.status_lbl.setText("No photos")
            self.setWindowTitle(APP_NAME)
            return
        parts = ["%d / %d" % (v.cur + 1, len(v.items)), it.name]
        dims = image_dims(it.path)
        if dims:
            parts.append("%d × %d" % dims)
        try:
            parts.append(human_size(os.path.getsize(it.path)))
        except OSError:
            pass
        if v.mode == "view":
            pct = v.zoom_percent()
            if pct is not None:
                parts.append("%d%%" % pct)
        if it.rot:
            parts.append("rotated %d°" % it.rot)
        self.status_lbl.setText("   ·   ".join(parts))
        self.setWindowTitle("%s  (%d/%d) - %s" % (it.name, v.cur + 1,
                                                  len(v.items), APP_NAME))

    # ---- help -------------------------------------------------------------

    def show_help(self):
        rows = [
            ("← / →, Backspace / Space", "previous / next photo"),
            ("Home / End", "first / last"),
            ("PgUp / PgDn", "10 photos back / forward"),
            ("Mouse wheel", "coverflow: scroll; preview: zoom"),
            ("Dragging with the mouse", "coverflow: scroll; preview: pan"),
            ("Click a cover", "select the photo"),
            ("Enter / double-click", "coverflow ↔ photo preview"),
            ("Esc", "back from the preview / leave full screen"),
            ("+ / − / 0 / 1", "preview: zoom in / zoom out / fit / 100%"),
            ("R / L", "rotate clockwise / counterclockwise (in the view only)"),
            ("F11", "full screen"),
            ("F5", "slideshow"),
            ("B", "next background"),
            ("Ctrl+B", "show / hide the photo border"),
            ("Ctrl+O / Ctrl+Shift+O", "open folder / file"),
            ("Ctrl+R", "refresh the folder"),
            ("Ctrl+G", "go to number"),
            ("Ctrl+C", "copy the image to the clipboard"),
            ("Alt+Enter", "properties"),
            ("Delete", "move to trash"),
            ("Ctrl+Q", "quit"),
        ]
        html = "<table cellspacing='5'>" + "".join(
            "<tr><td><b>%s</b></td><td>%s</td></tr>" % (self._esc(a), self._esc(b))
            for a, b in rows) + "</table>"
        QMessageBox.information(self, "Keyboard shortcuts", html)

    def show_about(self):
        QMessageBox.about(
            self, "About",
            "<b>%s</b><br>A photo viewer with a coverflow effect.<br>"
            "Python 3 + PyQt5." % APP_NAME)

    # ---- closing ---------------------------------------------------------

    def closeEvent(self, ev):
        self.show_timer.stop()
        if not self.isFullScreen():
            self.cfg.setValue("window/geometry", self.saveGeometry())
        self.view.shutdown()
        super().closeEvent(ev)


def main():
    QApplication.setAttribute(Qt.AA_EnableHighDpiScaling, True)
    QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps, True)
    app = QApplication(sys.argv)
    app.setApplicationName("coverflow-photos")
    app.setOrganizationName("CoverFlowPhotos")
    app.setDesktopFileName("coverflow-photos")
    start = sys.argv[1] if len(sys.argv) > 1 else None
    win = MainWindow(start)
    win.show()
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()
