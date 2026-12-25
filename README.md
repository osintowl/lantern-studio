# Lantern Studio

An open-source stop-motion studio for Linux. Use a HUE HD camera, or any webcam Linux can see, to shoot a film one frame at a time.

Lantern shows the live camera, keeps the last frames on screen, and onion-skins the previous frame over the live view so the next move is easy to line up. Each film is a folder of pictures on disk.

## What you need

- Linux with a V4L2 camera (`/dev/video*`)
- Python 3 with Pillow
- ffmpeg
- A browser

The HUE animation camera works well. Other USB webcams work too. Lantern picks the first real capture camera and skips virtual cameras such as OBS.

## Start

```bash
git clone https://github.com/osintowl/lantern-studio.git
cd lantern-studio
./lantern
```

The studio opens at [http://127.0.0.1:8741](http://127.0.0.1:8741). Films are saved in `~/Videos/Lantern Studio`.

If the launcher cannot find a browser, open that address yourself. The camera is read by the local server, so the browser does not need camera permission.

## On the set

1. Create a film.
2. Watch the live camera. The last frame stays in the right rail, and onion skin lays the previous frame over the live view.
3. Press **Space** or **Capture**.
4. Move the figure a little, then capture again.
5. Press **Play** to watch the scene.
6. Export an MP4 when the film is ready.

Scenes, title cards, holds, and more than one film are supported.

## Shortcuts

| Key | Action |
| --- | --- |
| Space | Capture |
| P | Play scene |
| L | Back to live camera |
| ← → | Step frames |
| O | Toggle onion skin |
| G | Cycle guides |
| M | Mirror preview |
| Delete | Delete selected frame |
| Ctrl+Z | Undo last capture |

## License

MIT
