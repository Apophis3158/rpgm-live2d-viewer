# Fallback Runtime (`vendor/`)

When opening an **RPG Maker MZ** game folder that includes `js/`, the viewer loads the game's own runtime scripts directly and **no files are needed here**.

If you want to preview **standalone Live2D asset folders** (without an RPG Maker `js/` directory), place the following 3 files into this folder (Live2D Cubism Core is proprietary and cannot be redistributed in this repository):

- `pixi.js` (PixiJS v5, e.g. v5.3.x)
- `live2dcubismcore.min.js` (from the [Live2D Cubism SDK for Web](https://www.live2d.com/sdk/download/web/) or an existing RPG Maker MZ project's `js/plugins/`)
- `cubism4ForMZ.js` (`PIXI.live2d` adapter compatible with Cubism 4/5)
