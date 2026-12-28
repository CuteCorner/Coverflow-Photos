# CoverFlow Photos

A lightweight photo viewer for Linux with a **coverflow effect**: your photos are
laid out in a row with perspective, reflections and smooth animation, and you
flip through them with the arrow keys. Highly customizable.

It is a single Python file built on PyQt5, so there is nothing to compile and
no `pip` packages to install on Debian.

## Features

- Coverflow view with reflections, perspective, fading and animated transitions
- Navigation with the arrow keys, mouse wheel, dragging, clicking a cover or the slider
- Full-size preview with zoom, panning, 100 % view and rotation
- Photo border (on/off, thickness, color), also reflected below the covers
- Changeable background: solid colors, gradients, your own color, gradient or image
- Slideshow, full screen, sorting (name / date / size), optional subfolders
- Copy to clipboard, properties, show in file manager, move to trash
- **Set as desktop background** (GNOME, Cinnamon, MATE, Xfce, KDE Plasma, LXQt, LXDE, or `feh`)
- Thumbnails are loaded in the background, so large folders do not freeze the window
- Opens a photo from your file manager and shows its whole folder around it
- Remembers window size, background, border, sorting and the last folder

## Requirements

- Debian 12 (bookworm), Debian 13 (trixie) or a derivative (Ubuntu, Linux Mint, ...)
- Python 3 (included with Debian) and PyQt5 5.15 (`python3-pyqt5`)

## Installation

### 1. Install the dependencies

```bash
sudo apt update
sudo apt install python3-pyqt5 qt5-image-formats-plugins
```

`qt5-image-formats-plugins` adds support for more formats (for example WebP and TIFF).
Without it only the formats built into Qt (JPEG, PNG, GIF, BMP, ...) will open.

Optional packages:

| Package | Why |
| --- | --- |
| `qtwayland5` | native Wayland window (otherwise the program runs through XWayland, which also works) |
| `libglib2.0-bin` or `trash-cli` | "Move to trash" (provides `gio` / `trash-put`; without them the program offers to delete the file permanently) |
| `feh` | "Set as desktop background" on window managers that are not listed above |

### 2. Try it without installing

Put `coverflow_photos.py` anywhere and run it:

```bash
python3 coverflow_photos.py ~/Pictures
```

The argument can be a folder or a single photo. Without an argument the program
opens the last used folder, or `~/Pictures` on the first run. You can also drag
a photo or a folder onto the window.

### 3. Install it for your user

This makes the program available as the command `coverflow-photos`:

```bash
install -Dm755 coverflow_photos.py ~/.local/bin/coverflow-photos
```

On Debian `~/.local/bin` is added to `PATH` at login when the folder exists, so
log out and in once (or start the program with its full path until then).

### 4. Add it to the application menu and open photos with a click

Create the launcher (this command fills in your home folder automatically):

```bash
mkdir -p ~/.local/share/applications
cat > ~/.local/share/applications/coverflow-photos.desktop <<EOF
[Desktop Entry]
Type=Application
Name=CoverFlow Photos
Comment=Photo viewer with a coverflow effect
Exec=$HOME/.local/bin/coverflow-photos %f
Icon=image-x-generic
Terminal=false
Categories=Graphics;Viewer;
MimeType=image/jpeg;image/png;image/gif;image/webp;image/bmp;image/tiff;
EOF
update-desktop-database ~/.local/share/applications
```

CoverFlow Photos now appears in the application menu, and in the file manager's
**Open With** list when you right-click a photo.

To make it the default program for double-clicking photos:

```bash
xdg-mime default coverflow-photos.desktop image/jpeg image/png image/gif image/webp image/bmp image/tiff
```

(`update-desktop-database` and `xdg-mime` come with the `desktop-file-utils` and
`xdg-utils` packages, which are installed on a normal Debian desktop.)

### Installing for all users instead

```bash
sudo install -Dm755 coverflow_photos.py /usr/local/bin/coverflow-photos
```

Use `/usr/local/bin/coverflow-photos` in the `Exec=` line and save the launcher
as `/usr/local/share/applications/coverflow-photos.desktop` (with `sudo`).

### Updating

Run the `install -Dm755 ...` command from step 3 again with the new file.

### Uninstalling

```bash
rm ~/.local/bin/coverflow-photos
rm ~/.local/share/applications/coverflow-photos.desktop
rm -r ~/.config/CoverFlowPhotos        # saved settings (optional)
rm -r ~/.local/share/CoverFlowPhotos   # rotated wallpaper copies (optional)
update-desktop-database ~/.local/share/applications
```

## Controls

| Key / action | What it does |
| --- | --- |
| `←` / `→`, `Backspace` / `Space` | previous / next photo |
| `Home` / `End` | first / last photo |
| `PgUp` / `PgDn` | 10 photos back / forward |
| Mouse wheel | coverflow: scroll; preview: zoom |
| Dragging with the mouse | coverflow: scroll; preview: pan |
| Click a cover | select that photo |
| `Enter` / double-click | switch between coverflow and the photo preview |
| `Esc` | back from the preview / leave full screen |
| `+` `-` `0` `1` | preview: zoom in / zoom out / fit to window / 100 % |
| `R` / `L` | rotate clockwise / counterclockwise (only in the program, the file is not changed) |
| `F11` | full screen |
| `F5` | slideshow (interval in *View -> Slideshow interval*) |
| `B` | next background |
| `Ctrl+B` | show / hide the photo border |
| `Ctrl+O` / `Ctrl+Shift+O` | open folder / open file |
| `Ctrl+R` | refresh the folder |
| `Ctrl+G` | go to photo number |
| `Ctrl+C` | copy the image to the clipboard |
| `Alt+Enter` | properties |
| `Delete` | move to trash |
| `F1` | list of shortcuts |
| `Ctrl+Q` | quit |

Right-click opens a context menu. The *Background* menu has presets and lets you
pick your own color, gradient or image; *View -> Border* controls the photo border.

## Customizing the look

The constants at the top of the file control the coverflow. Edit them and restart
the program (the values below are the defaults in this file):

| Constant | Default | Meaning |
| --- | --- | --- |
| `COVER_SIZE` | `2.35` | size of the center photo (the photo is always kept inside the window) |
| `SIDE_SCALE` | `0.55` | size of the side covers relative to the center one |
| `SIDE_GAP` | `0.72` | gap between the center cover and the first side cover |
| `SIDE_STEP` | `0.17` | gap between the following side covers |
| `COVER_ANGLE` | `-62.0` | tilt of the side covers in degrees |
| `COVER_SIGN` | `0.50` | tilt multiplier (`1.0` full tilt, `-1.0` opposite direction, `0.5` half) |
| `VISIBLE_RADIUS` | `3` | how many covers are drawn on each side |
| `LOAD_RADIUS` | `3` | how many photos are preloaded on each side |
| `EDGE_FADE_START` | `1.00` | where covers start to fade towards the window edges (`1.0` = no fading) |

The room kept free below the center photo for its reflection, the caption and the
slider is the `150` in `fit = (self.height() - 150) / 1.00` in the `box()` method.

Settings you change in the menus are saved in
`~/.config/CoverFlowPhotos/coverflow-photos.conf`.

## Set as desktop background

*File -> Set as desktop background* uses the tool of your desktop environment
(`gsettings` for GNOME, Cinnamon and MATE, `xfconf-query` for Xfce,
`plasma-apply-wallpaperimage` for KDE Plasma, `pcmanfm-qt` / `pcmanfm` for
LXQt / LXDE) and falls back to `feh` (only until the end of the session).
If you rotated the photo in the program, a rotated copy is saved in
`~/.local/share/CoverFlowPhotos/coverflow-photos/` and used instead; the original
is not changed.

## Troubleshooting

- **`ModuleNotFoundError: No module named 'PyQt5'`** - install `python3-pyqt5`.
  If you use a virtual environment or pyenv, run the program with `/usr/bin/python3`
  instead (or create the environment with `python3 -m venv --system-site-packages`).
- **A photo format does not open** - install `qt5-image-formats-plugins`. Formats
  such as HEIC or camera RAW files are not supported out of the box.
- **Everything is too small or too large on a HiDPI screen** - start the program
  with a scale factor, for example `QT_SCALE_FACTOR=1.5 coverflow-photos`.
- **Wrong window icon or no launcher match on Wayland** - make sure the launcher
  file is named exactly `coverflow-photos.desktop`.
- **"Set as desktop background" says the desktop is not recognized** - install `feh`,
  or set the background manually in your system settings.
- **Start from scratch** - delete `~/.config/CoverFlowPhotos`.
