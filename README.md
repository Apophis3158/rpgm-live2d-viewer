# RPGM Live2D Viewer

A lightweight, zero-dependency local web viewer for inspecting **Live2D Cubism 4/5** models, motions, expressions, and event-linked audio/backgrounds in **RPG Maker MZ/MV** games (with optional support for standalone `*.model3.json` folders).

## Features

- **Zero Python dependencies**: Standard-library Python 3.8+ HTTP server with a single-file web UI.
- **RPG Maker MZ/MV integration**: Reuses the game's built-in `js/` Live2D runtime, auto-discovers non-standard asset paths (persisted in `config.yaml` `assetDirs`), and recovers motion-linked playable SE/BGS sound effects and scene pictures from `data/*.json` event commands.
- **Multi-model & expression browser**: Scans up to 4 directory levels for all `*.model3.json` files, groups models automatically, and exposes all motion groups and `.exp3.json` expressions.
- **High-refresh physics throttle**: Optional toggle to step Cubism physics at the animation's native FPS with smooth linear interpolation on high-Hz monitors.
- **English / Chinese UI**: Defaults to English with an optional Chinese translation toggle in Settings.

## Requirements

- **Python 3.8+**
- Modern web browser (Chrome / Edge / Firefox)

## Quick Start

```bash
python server.py
```

On macOS/Linux you may need `python3 server.py`. The browser opens automatically at `http://127.0.0.1:8899/`, and the server runs until you press `Ctrl+C` or click **Stop Server** in the UI.

> On Windows, an optional `start.bat` / `start.ps1` wrapper is included if you prefer double-clicking or locating a Python installation outside `PATH`.

Click **Change…** under **Game Folder** in the left settings drawer to browse and load an RPG Maker MZ/MV game directory (or see [vendor/README.md](vendor/README.md) for standalone Live2D folders).

## Shortcuts

| Key | Action |
| :--- | :--- |
| `↑` / `↓` or `W` / `S` | Previous / Next model |
| `←` / `→` or `A` / `D` | Previous / Next motion |
| `Q` / `E` | Previous / Next expression |
| `Space` / `P` | Play / Pause |
| `1` / `2` / `3` | Loop current / Play once / Sequence |
| `R` / Double-click | Reset view |
| `Wheel` / `Drag` | Zoom / Pan |
| `B` / `N` | Cycle background / Next 16:9 image |
| `H` / `F` | Toggle UI / Fullscreen |

## License

[MIT](LICENSE). Live2D Cubism Core and SDK components remain subject to Live2D Inc.'s license terms.
