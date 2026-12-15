# <img src="src/inlinea/assets/images/inlinea.png" width="32" height="32" align="center"> Inlinea

A native PDF reader and annotation tool for Linux, built with Python, GTK 4, and Libadwaita.

I couldn’t find a PDF editor on Linux that felt clean and fast for annotation. Most tools were either powerful but clunky, or simple but missing basic workflows, so I started building one.
Inlinea is meant to be fast, minimal and just work - open a PDF, highlight stuff, add notes, save, done.

<p align="center">
  <img src="src/inlinea/assets/images/screenshot0.png" width="49%" />
  <img src="src/inlinea/assets/images/screenshot1.png" width="49%" />
</p>

## What it does

<table>
  <tr>
    <td valign="top"><b>Draggable tabs</b><br>
    pull a tab out into its own window, drag it back to merge. Browser-style.</td>
    <td valign="top"><b>Session restore</b><br>
    remembers every open file, scroll position, zoom level, and active tab across restarts.</td>
  </tr>
  <tr>
    <td valign="top"><b>Crash recovery</b><br>
    detects unclean shutdowns and brings back your full workspace on relaunch.</td>
    <td valign="top"><b>Native PDF annotations</b><br>
    highlights, underlines, text notes, area selections. Saved as standard PDF markup, no sidecar files.</td>
  </tr>
  <tr>
    <td valign="top"><b>Quick markup</b><br>
    select some text and press Ctrl+H to highlight it or Ctrl+U to underline it, no need to pick a tool first.</td>
    <td valign="top"><b>Images</b><br>
    paste a screenshot or a copied image file with Ctrl+V and the picture follows your cursor until you click the spot you want. The Add image button also lists your latest screenshots, or you can browse for a file, and image files can be dropped straight onto a page. Resize from the corners, turn it with the handle above it, and drag it onto another page. Images are stored inside the PDF, so you can still resize or turn them after reopening. The clipboard list only shows what is on the clipboard right now, not a clipboard manager's history.</td>
  </tr>
  <tr>
    <td valign="top"><b>Search</b><br>
    Ctrl+F or the magnifier button finds text in the whole document. Enter jumps to the next match, Shift+Enter to the previous one.</td>
    <td valign="top"><b>Jump to page</b><br>
    click the page number in the header, type a new one, press Enter or click away.</td>
  </tr>
  <tr>
    <td valign="top"><b>Flattened export</b><br>
    burns annotations into the page layout for sharing with anyone, regardless of their reader.</td>
    <td valign="top"><b>Text formatting</b><br>
    bold, italic, underline and a font picker on text annotations. Full undo/redo for everything.</td>
  </tr>
  <tr>
    <td valign="top"><b>Virtual scroll</b><br>
    pages load and unload as you scroll. 500-page PDFs stay snappy.</td>
    <td valign="top"><b>Focal-point zoom</b><br>
    Ctrl+Scroll and pinch zoom into where your cursor is, not the center of the screen.</td>
  </tr>
</table>

## Getting Started

### Dependencies

You'll need GTK 4, Libadwaita, Poppler, Cairo, and PyMuPDF installed.

### Arch Linux (AUR)

```bash
yay -S inlinea
```
**Fedora / RHEL:**
```bash
sudo dnf install \
  gtk4-devel libadwaita-devel python3-gobject \
  python3-cairo poppler-glib-devel cairo-devel python3-pymupdf
```

**Ubuntu / Debian:**
```bash
sudo apt install \
  libgtk-4-dev libadwaita-1-dev python3-gi python3-cairo \
  libgirepository1.0-dev libpoppler-glib-dev gir1.2-poppler-0.18 python3-pymupdf
```

### Install & Run

```bash
git clone https://github.com/kaurmanjot20/inlinea.git
cd inlinea

# Run directly from source (the code is under src/)
PYTHONPATH=src python3 -m inlinea
```

**Arch Linux:**

```bash
sudo pacman -S gtk4 libadwaita python-gobject python-cairo poppler-glib python-pymupdf
git clone https://github.com/kaurmanjot20/inlinea.git
cd inlinea

# Run directly from source (the code is under src/)
PYTHONPATH=src python3 -m inlinea
```

To run `python3 -m inlinea` without `PYTHONPATH`, install the package first with
`pip install --user -e .`.

### Working in a virtualenv

If you work in a virtualenv, create it with `--system-site-packages`:

```bash
python3 -m venv --system-site-packages .venv
source .venv/bin/activate
pip install -e .
python3 -m inlinea
```

GTK, Poppler, and Cairo bindings (`python3-gi`, `python3-cairo`) are installed via the system package manager, not PyPI. A standard venv hides those packages; `--system-site-packages` lets the venv inherit them while keeping everything else isolated. The `pip install -e .` registers the `inlinea` package itself into the venv.

### Desktop Integration (Right-click "Open With" support)

If you are running from source and want to be able to double-click PDFs or right-click to "Open With -> Inlinea" in your system file manager, simply run the desktop integration script:

```bash
bash install-desktop.sh
```

This will automatically create a local executable wrapper in `~/.local/bin/` and register the `.desktop` shortcut with your system.

## Contributing

Contributions are welcome - whether it's a bug fix, a new feature, or just cleaning something up. Check out the [Contributing Guidelines](CONTRIBUTING.md) for how to get started.

All PRs go through review before merging. Please open an issue first if you're planning something big so we can discuss the approach.

## License

MIT - see [LICENSE](LICENSE) for details.
