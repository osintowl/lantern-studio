#!/usr/bin/env python3
"""Lantern Studio — local stop-motion server."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
import traceback
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from pathlib import Path
from urllib.parse import unquote, urlparse

from PIL import Image, ImageDraw, ImageFont, ImageOps

HOST = "127.0.0.1"
PORT = 8741
APP_DIR = Path(__file__).resolve().parent
STATIC_DIR = APP_DIR / "static"
DATA_DIR = Path.home() / "Videos" / "Lantern Studio"
SAFE_ID = re.compile(r"^[a-zA-Z0-9_-]+$")
FONT_SERIF = Path("/usr/share/fonts/liberation-serif-fonts/LiberationSerif-Bold.ttf")
FONT_SANS = Path("/usr/share/fonts/liberation-sans-fonts/LiberationSans-Regular.ttf")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:10]}"


def slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return slug[:40] or "film"


def read_json(path: Path, default=None):
    if not path.exists():
        return default
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def write_json(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=2)
        handle.write("\n")
    tmp.replace(path)


def jpeg_bytes(image: Image.Image, quality: int = 90) -> bytes:
    buf = BytesIO()
    image.convert("RGB").save(buf, format="JPEG", quality=quality, optimize=True)
    return buf.getvalue()


def fit_frame(image: Image.Image, size: tuple[int, int] | None) -> Image.Image:
    image = ImageOps.exif_transpose(image).convert("RGB")
    if not size:
        return image
    canvas = Image.new("RGB", size, (8, 7, 6))
    fitted = ImageOps.contain(image, size, Image.Resampling.LANCZOS)
    x = (size[0] - fitted.width) // 2
    y = (size[1] - fitted.height) // 2
    canvas.paste(fitted, (x, y))
    return canvas


class CameraHub:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.cond = threading.Condition(self.lock)
        self.proc: subprocess.Popen | None = None
        self.thread: threading.Thread | None = None
        self.stderr_thread: threading.Thread | None = None
        self.latest: bytes | None = None
        self.frame_id = 0
        self.published = 0
        self.device = None
        self.width = 1920
        self.height = 1080
        self.running = False
        self.error = None
        self.warmup_left = 0
        self._camera_cache: list[dict] | None = None
        self._camera_cache_at = 0.0

    def status(self) -> dict:
        with self.lock:
            return {
                "running": self.running and self.latest is not None,
                "device": self.device,
                "width": self.width,
                "height": self.height,
                "frame_id": self.frame_id,
                "error": self.error,
            }

    def list_cameras(self) -> list[dict]:
        now = time.time()
        if self._camera_cache is not None and now - self._camera_cache_at < 8:
            return self._camera_cache
        cameras = []
        root = Path("/sys/class/video4linux")
        if not root.exists():
            return cameras
        live_device = self.device if self.running else None
        for node in sorted(root.iterdir(), key=lambda p: p.name):
            device = f"/dev/{node.name}"
            label = (node / "name").read_text(encoding="utf-8", errors="replace").strip()
            if live_device == device:
                capture = True
            else:
                capture = self._is_capture_device(device)
            cameras.append(
                {
                    "id": device,
                    "node": node.name,
                    "name": label,
                    "capture": capture,
                    "preferred": capture and "obs" not in label.lower(),
                }
            )
        self._camera_cache = cameras
        self._camera_cache_at = now
        return cameras

    def default_device(self) -> str | None:
        cameras = [cam for cam in self.list_cameras() if cam["capture"]]
        preferred = [cam for cam in cameras if cam["preferred"]]
        pool = preferred or cameras
        return pool[0]["id"] if pool else None

    def _is_capture_device(self, device: str) -> bool:
        try:
            result = subprocess.run(
                ["ffmpeg", "-hide_banner", "-f", "v4l2", "-list_formats", "all", "-i", device],
                capture_output=True,
                text=True,
                timeout=4,
            )
        except (subprocess.TimeoutExpired, FileNotFoundError):
            return False
        text = (result.stderr or "") + (result.stdout or "")
        return "Compressed:" in text or "Raw:" in text or "mjpeg" in text.lower()

    def start(self, device: str | None = None, width: int = 1920, height: int = 1080) -> dict:
        device = device or self.default_device()
        if not device:
            raise RuntimeError("No capture camera found")
        self.stop()
        attempts = [(width, height), (1280, 720), (640, 480)]
        last_error = "Could not start camera"
        for attempt_w, attempt_h in attempts:
            try:
                self._spawn(device, attempt_w, attempt_h)
                if self._wait_until_ready(timeout=6.0):
                    return self.status()
                last_error = self.error or f"No frames from {device} at {attempt_w}x{attempt_h}"
            except Exception as exc:  # noqa: BLE001
                last_error = str(exc)
            self.stop()
        raise RuntimeError(last_error)

    def _spawn(self, device: str, width: int, height: int) -> None:
        cmd = [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "v4l2",
            "-input_format",
            "mjpeg",
            "-video_size",
            f"{width}x{height}",
            "-framerate",
            "30",
            "-i",
            device,
            "-q:v",
            "4",
            "-f",
            "mjpeg",
            "pipe:1",
        ]
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=0,
        )
        with self.lock:
            self.proc = proc
            self.device = device
            self.width = width
            self.height = height
            self.running = True
            self.error = None
            self.latest = None
            self.frame_id = 0
            self.published = 0
            self.warmup_left = 12
        self.thread = threading.Thread(target=self._reader, daemon=True)
        self.stderr_thread = threading.Thread(target=self._drain_stderr, daemon=True)
        self.thread.start()
        self.stderr_thread.start()

    def _drain_stderr(self) -> None:
        proc = self.proc
        if not proc or not proc.stderr:
            return
        chunks = []
        try:
            while True:
                line = proc.stderr.readline()
                if not line:
                    break
                chunks.append(line.decode("utf-8", errors="replace"))
        except Exception:  # noqa: BLE001
            return
        text = "".join(chunks).strip()
        if text:
            with self.lock:
                if self.running and self.latest is None:
                    self.error = text.splitlines()[-1]

    def _reader(self) -> None:
        proc = self.proc
        if not proc or not proc.stdout:
            return
        buf = b""
        try:
            while True:
                with self.lock:
                    if not self.running or self.proc is not proc:
                        break
                chunk = proc.stdout.read(8192)
                if not chunk:
                    break
                buf += chunk
                while True:
                    start = buf.find(b"\xff\xd8")
                    if start < 0:
                        buf = b""
                        break
                    end = buf.find(b"\xff\xd9", start + 2)
                    if end < 0:
                        buf = buf[start:]
                        if len(buf) > 8_000_000:
                            buf = b""
                        break
                    jpeg = buf[start : end + 2]
                    buf = buf[end + 2 :]
                    with self.cond:
                        self.frame_id += 1
                        if self.warmup_left > 0:
                            self.warmup_left -= 1
                            continue
                        self.latest = jpeg
                        self.published += 1
                        self.cond.notify_all()
        finally:
            with self.cond:
                if self.proc is proc:
                    self.running = False
                    if self.latest is None and not self.error:
                        self.error = "Camera stream ended"
                    self.cond.notify_all()

    def _wait_until_ready(self, timeout: float) -> bool:
        deadline = time.time() + timeout
        with self.cond:
            while time.time() < deadline:
                if self.latest is not None:
                    return True
                if not self.running and self.error:
                    return False
                remaining = deadline - time.time()
                if remaining <= 0:
                    break
                self.cond.wait(timeout=min(0.2, remaining))
            return self.latest is not None

    def wait_frame(self, last_id: int, timeout: float = 2.0) -> tuple[bytes | None, int]:
        with self.cond:
            if self.published == last_id or self.latest is None:
                self.cond.wait(timeout=timeout)
            return self.latest, self.published

    def snapshot(self) -> bytes:
        with self.lock:
            if not self.latest:
                raise RuntimeError(self.error or "Camera is not live")
            return self.latest

    def stop(self) -> None:
        with self.lock:
            proc = self.proc
            self.running = False
            self.proc = None
        if proc:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()
        with self.cond:
            self.latest = None
            self.cond.notify_all()


class Studio:
    def __init__(self) -> None:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.camera = CameraHub()

    def project_dir(self, project_id: str) -> Path:
        if not SAFE_ID.match(project_id):
            raise ValueError("Invalid project id")
        path = DATA_DIR / project_id
        if not path.exists():
            raise FileNotFoundError("Project not found")
        return path

    def load_project(self, project_id: str) -> dict:
        return read_json(self.project_dir(project_id) / "project.json")

    def save_project(self, project: dict) -> None:
        project["updated_at"] = utc_now()
        write_json(DATA_DIR / project["id"] / "project.json", project)

    def scene_dir(self, project_id: str, scene_id: str) -> Path:
        if not SAFE_ID.match(scene_id):
            raise ValueError("Invalid scene id")
        path = self.project_dir(project_id) / "scenes" / scene_id
        if not path.exists():
            raise FileNotFoundError("Scene not found")
        return path

    def load_scene(self, project_id: str, scene_id: str) -> dict:
        return read_json(self.scene_dir(project_id, scene_id) / "scene.json")

    def save_scene(self, project_id: str, scene: dict) -> None:
        write_json(self.scene_dir(project_id, scene["id"]) / "scene.json", scene)

    def summarize_project(self, project: dict) -> dict:
        frame_count = 0
        hold_count = 0
        cover = None
        scenes_meta = []
        for scene_id in project.get("scene_order", []):
            try:
                scene = self.load_scene(project["id"], scene_id)
            except FileNotFoundError:
                continue
            frames = scene.get("frames", [])
            frame_count += len(frames)
            hold_count += sum(max(1, int(frame.get("hold", 1))) for frame in frames)
            thumb = None
            if frames:
                chosen = next((frame for frame in reversed(frames) if frame.get("kind") != "title"), frames[-1])
                thumb = f"/media/{project['id']}/scenes/{scene_id}/thumbs/{chosen['file']}"
                cover = thumb
            scenes_meta.append(
                {
                    "id": scene_id,
                    "title": scene.get("title", "Scene"),
                    "notes": scene.get("notes", ""),
                    "frame_count": len(frames),
                    "thumb": thumb,
                }
            )
        fps = int(project.get("fps", 12))
        cover_path = DATA_DIR / project["id"] / "cover.jpg"
        if cover_path.exists():
            cover = f"/media/{project['id']}/cover.jpg"
        return {
            **project,
            "frame_count": frame_count,
            "exposure_count": hold_count,
            "duration": round(hold_count / max(fps, 1), 2),
            "cover": cover,
            "scenes": scenes_meta,
        }

    def list_projects(self) -> list[dict]:
        projects = []
        if not DATA_DIR.exists():
            return projects
        for folder in DATA_DIR.iterdir():
            meta = folder / "project.json"
            if folder.is_dir() and meta.exists():
                try:
                    projects.append(self.summarize_project(read_json(meta)))
                except Exception:  # noqa: BLE001
                    continue
        projects.sort(key=lambda item: item.get("updated_at", ""), reverse=True)
        return projects

    def create_project(self, title: str, logline: str = "") -> dict:
        title = (title or "Untitled Film").strip() or "Untitled Film"
        project_id = f"{slugify(title)}-{uuid.uuid4().hex[:6]}"
        folder = DATA_DIR / project_id
        (folder / "scenes").mkdir(parents=True, exist_ok=True)
        (folder / "exports").mkdir(parents=True, exist_ok=True)
        scene = self._new_scene_files(folder, "Scene 1")
        project = {
            "id": project_id,
            "title": title,
            "logline": logline.strip(),
            "fps": 12,
            "width": None,
            "height": None,
            "scene_order": [scene["id"]],
            "created_at": utc_now(),
            "updated_at": utc_now(),
        }
        write_json(folder / "project.json", project)
        return self.summarize_project(project)

    def _new_scene_files(self, project_folder: Path, title: str) -> dict:
        scene_id = new_id("scene")
        scene_folder = project_folder / "scenes" / scene_id
        (scene_folder / "frames").mkdir(parents=True, exist_ok=True)
        (scene_folder / "thumbs").mkdir(parents=True, exist_ok=True)
        scene = {
            "id": scene_id,
            "title": title,
            "notes": "",
            "next_number": 1,
            "frames": [],
        }
        write_json(scene_folder / "scene.json", scene)
        return scene

    def update_project(self, project_id: str, fields: dict) -> dict:
        with self.lock:
            project = self.load_project(project_id)
            if "title" in fields:
                title = str(fields["title"]).strip()
                if title:
                    project["title"] = title
            if "logline" in fields:
                project["logline"] = str(fields["logline"])
            if "fps" in fields:
                fps = int(fields["fps"])
                project["fps"] = min(30, max(1, fps))
            if "scene_order" in fields:
                order = [sid for sid in fields["scene_order"] if sid in project["scene_order"]]
                missing = [sid for sid in project["scene_order"] if sid not in order]
                project["scene_order"] = order + missing
            self.save_project(project)
            return self.summarize_project(project)

    def delete_project(self, project_id: str) -> None:
        with self.lock:
            folder = self.project_dir(project_id)
            shutil.rmtree(folder)

    def add_scene(self, project_id: str, title: str = "") -> dict:
        with self.lock:
            project = self.load_project(project_id)
            folder = self.project_dir(project_id)
            index = len(project["scene_order"]) + 1
            scene = self._new_scene_files(folder, title.strip() or f"Scene {index}")
            project["scene_order"].append(scene["id"])
            self.save_project(project)
            return scene

    def update_scene(self, project_id: str, scene_id: str, fields: dict) -> dict:
        with self.lock:
            scene = self.load_scene(project_id, scene_id)
            if "title" in fields:
                title = str(fields["title"]).strip()
                if title:
                    scene["title"] = title
            if "notes" in fields:
                scene["notes"] = str(fields["notes"])
            if "frame_order" in fields:
                by_id = {frame["id"]: frame for frame in scene["frames"]}
                ordered = [by_id[fid] for fid in fields["frame_order"] if fid in by_id]
                leftover = [frame for frame in scene["frames"] if frame["id"] not in {f["id"] for f in ordered}]
                scene["frames"] = ordered + leftover
            self.save_scene(project_id, scene)
            project = self.load_project(project_id)
            self.save_project(project)
            return scene

    def delete_scene(self, project_id: str, scene_id: str) -> dict:
        with self.lock:
            project = self.load_project(project_id)
            if scene_id not in project["scene_order"]:
                raise FileNotFoundError("Scene not found")
            if len(project["scene_order"]) == 1:
                raise RuntimeError("A film needs at least one scene")
            shutil.rmtree(self.scene_dir(project_id, scene_id))
            project["scene_order"] = [sid for sid in project["scene_order"] if sid != scene_id]
            self.save_project(project)
            return self.summarize_project(project)

    def _ensure_size(self, project: dict, image: Image.Image) -> tuple[int, int]:
        if project.get("width") and project.get("height"):
            return int(project["width"]), int(project["height"])
        project["width"] = image.width
        project["height"] = image.height
        return image.width, image.height

    def _write_frame_files(self, project_id: str, scene: dict, image: Image.Image, update_cover: bool = True) -> dict:
        number = int(scene.get("next_number", 1))
        filename = f"{number:06d}.jpg"
        scene_folder = self.scene_dir(project_id, scene["id"])
        frame_path = scene_folder / "frames" / filename
        thumb_path = scene_folder / "thumbs" / filename
        image.save(frame_path, format="JPEG", quality=92, optimize=True)
        thumb = image.copy()
        thumb.thumbnail((320, 180), Image.Resampling.LANCZOS)
        thumb.save(thumb_path, format="JPEG", quality=80, optimize=True)
        cover = DATA_DIR / project_id / "cover.jpg"
        if update_cover or not cover.exists():
            thumb.save(cover, format="JPEG", quality=82, optimize=True)
        frame = {
            "id": new_id("frame"),
            "file": filename,
            "hold": 1,
            "created_at": utc_now(),
        }
        scene["frames"].append(frame)
        scene["next_number"] = number + 1
        return frame

    def capture(self, project_id: str, scene_id: str) -> dict:
        jpeg = self.camera.snapshot()
        image = Image.open(BytesIO(jpeg)).convert("RGB")
        with self.lock:
            project = self.load_project(project_id)
            scene = self.load_scene(project_id, scene_id)
            size = self._ensure_size(project, image)
            image = fit_frame(image, size)
            frame = self._write_frame_files(project_id, scene, image)
            self.save_scene(project_id, scene)
            self.save_project(project)
            return {"frame": frame, "scene": scene, "project": self.summarize_project(project)}

    def import_image(self, project_id: str, scene_id: str, payload: bytes) -> dict:
        image = Image.open(BytesIO(payload))
        with self.lock:
            project = self.load_project(project_id)
            scene = self.load_scene(project_id, scene_id)
            size = self._ensure_size(project, ImageOps.exif_transpose(image).convert("RGB"))
            fitted = fit_frame(image, size)
            frame = self._write_frame_files(project_id, scene, fitted)
            self.save_scene(project_id, scene)
            self.save_project(project)
            return {"frame": frame, "scene": scene, "project": self.summarize_project(project)}

    def add_title_card(self, project_id: str, scene_id: str, fields: dict) -> dict:
        with self.lock:
            project = self.load_project(project_id)
            scene = self.load_scene(project_id, scene_id)
            width = int(project.get("width") or self.camera.width or 1920)
            height = int(project.get("height") or self.camera.height or 1080)
            project["width"] = width
            project["height"] = height
            image = self._render_title_card(width, height, fields)
            frame = self._write_frame_files(project_id, scene, image, update_cover=False)
            hold = int(fields.get("hold", 24))
            frame["hold"] = min(120, max(1, hold))
            frame["kind"] = "title"
            self.save_scene(project_id, scene)
            self.save_project(project)
            return {"frame": frame, "scene": scene, "project": self.summarize_project(project)}

    def _render_title_card(self, width: int, height: int, fields: dict) -> Image.Image:
        bg = fields.get("background") or "#120e0b"
        fg = fields.get("color") or "#f3e6d0"
        accent = fields.get("accent") or "#e0a14a"
        image = Image.new("RGB", (width, height), bg)
        draw = ImageDraw.Draw(image)
        title = (fields.get("title") or "Title").strip() or "Title"
        subtitle = (fields.get("subtitle") or "").strip()
        title_font = ImageFont.truetype(str(FONT_SERIF), size=max(48, width // 14))
        sub_font = ImageFont.truetype(str(FONT_SANS), size=max(22, width // 42))
        draw.rectangle((width * 0.18, height * 0.46, width * 0.82, height * 0.46 + 3), fill=accent)
        title_box = draw.textbbox((0, 0), title, font=title_font)
        title_w = title_box[2] - title_box[0]
        title_h = title_box[3] - title_box[1]
        draw.text(((width - title_w) / 2, height * 0.46 - title_h - 28), title, font=title_font, fill=fg)
        if subtitle:
            sub_box = draw.textbbox((0, 0), subtitle, font=sub_font)
            sub_w = sub_box[2] - sub_box[0]
            draw.text(((width - sub_w) / 2, height * 0.46 + 28), subtitle, font=sub_font, fill=fg)
        return image

    def update_frame(self, project_id: str, scene_id: str, frame_id: str, fields: dict) -> dict:
        with self.lock:
            scene = self.load_scene(project_id, scene_id)
            frame = next((item for item in scene["frames"] if item["id"] == frame_id), None)
            if not frame:
                raise FileNotFoundError("Frame not found")
            if "hold" in fields:
                frame["hold"] = min(120, max(1, int(fields["hold"])))
            self.save_scene(project_id, scene)
            project = self.load_project(project_id)
            self.save_project(project)
            return scene

    def delete_frames(self, project_id: str, scene_id: str, frame_ids: list[str]) -> dict:
        with self.lock:
            scene = self.load_scene(project_id, scene_id)
            keep = []
            scene_folder = self.scene_dir(project_id, scene_id)
            wanted = set(frame_ids)
            for frame in scene["frames"]:
                if frame["id"] in wanted:
                    for folder in ("frames", "thumbs"):
                        path = scene_folder / folder / frame["file"]
                        if path.exists():
                            path.unlink()
                else:
                    keep.append(frame)
            scene["frames"] = keep
            self.save_scene(project_id, scene)
            project = self.load_project(project_id)
            self.save_project(project)
            return {"scene": scene, "project": self.summarize_project(project)}

    def duplicate_frame(self, project_id: str, scene_id: str, frame_id: str) -> dict:
        with self.lock:
            scene = self.load_scene(project_id, scene_id)
            index = next((i for i, item in enumerate(scene["frames"]) if item["id"] == frame_id), None)
            if index is None:
                raise FileNotFoundError("Frame not found")
            source = scene["frames"][index]
            scene_folder = self.scene_dir(project_id, scene_id)
            image = Image.open(scene_folder / "frames" / source["file"]).convert("RGB")
            number = int(scene.get("next_number", 1))
            filename = f"{number:06d}.jpg"
            image.save(scene_folder / "frames" / filename, format="JPEG", quality=92, optimize=True)
            thumb_src = scene_folder / "thumbs" / source["file"]
            if thumb_src.exists():
                shutil.copy2(thumb_src, scene_folder / "thumbs" / filename)
            clone = {
                "id": new_id("frame"),
                "file": filename,
                "hold": source.get("hold", 1),
                "created_at": utc_now(),
            }
            scene["frames"].insert(index + 1, clone)
            scene["next_number"] = number + 1
            self.save_scene(project_id, scene)
            project = self.load_project(project_id)
            self.save_project(project)
            return {"frame": clone, "scene": scene, "project": self.summarize_project(project)}

    def _scene_exposures(self, project_id: str, scene: dict) -> list[Path]:
        scene_folder = self.scene_dir(project_id, scene["id"])
        paths = []
        for frame in scene.get("frames", []):
            path = scene_folder / "frames" / frame["file"]
            hold = max(1, int(frame.get("hold", 1)))
            paths.extend([path] * hold)
        return paths

    def export_film(self, project_id: str, scene_id: str | None, fps: int | None) -> dict:
        with self.lock:
            project = self.load_project(project_id)
            fps = int(fps or project.get("fps") or 12)
            fps = min(30, max(1, fps))
            paths: list[Path] = []
            if scene_id:
                scene = self.load_scene(project_id, scene_id)
                paths = self._scene_exposures(project_id, scene)
                label = slugify(scene.get("title", "scene"))
            else:
                for sid in project.get("scene_order", []):
                    scene = self.load_scene(project_id, sid)
                    paths.extend(self._scene_exposures(project_id, scene))
                label = slugify(project.get("title", "film"))
            if not paths:
                raise RuntimeError("Nothing to export yet")
            export_dir = self.project_dir(project_id) / "exports"
            export_dir.mkdir(exist_ok=True)
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            outfile = export_dir / f"{label}-{stamp}.mp4"
            concat = export_dir / f"{label}-{stamp}.txt"
            with concat.open("w", encoding="utf-8") as handle:
                for path in paths:
                    handle.write(f"file '{path.as_posix()}'\n")
        cmd = [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "concat",
            "-safe",
            "0",
            "-r",
            str(fps),
            "-i",
            str(concat),
            "-pix_fmt",
            "yuv420p",
            "-c:v",
            "libx264",
            "-crf",
            "18",
            "-r",
            str(fps),
            "-movflags",
            "+faststart",
            str(outfile),
        ]
        result = subprocess.run(cmd, capture_output=True, text=True)
        concat.unlink(missing_ok=True)
        if result.returncode != 0:
            raise RuntimeError(result.stderr.strip() or "Export failed")
        rel = f"/media/{project_id}/exports/{outfile.name}"
        return {"path": str(outfile), "url": rel, "fps": fps, "frames": len(paths)}

    def media_path(self, parts: list[str]) -> Path:
        if not parts or not SAFE_ID.match(parts[0]):
            raise FileNotFoundError("Not found")
        root = (DATA_DIR / parts[0]).resolve()
        target = root.joinpath(*parts[1:]).resolve()
        if root not in target.parents and target != root:
            raise FileNotFoundError("Not found")
        if not target.exists() or not target.is_file():
            raise FileNotFoundError("Not found")
        return target


STUDIO = Studio()


class Handler(BaseHTTPRequestHandler):
    server_version = "LanternStudio/1.0"

    def log_message(self, format: str, *args) -> None:  # noqa: A003
        print(f"[lantern] {self.address_string()} {format % args}")

    def _send(self, code: int, body: bytes, content_type: str, extra: dict | None = None) -> None:
        try:
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            if extra:
                for key, value in extra.items():
                    self.send_header(key, value)
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            return

    def _json(self, payload, code: int = 200) -> None:
        body = json.dumps(payload).encode("utf-8")
        self._send(code, body, "application/json; charset=utf-8")

    def _error(self, code: int, message: str) -> None:
        self._json({"ok": False, "error": message}, code)

    def _read_json(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        if not raw:
            return {}
        return json.loads(raw.decode("utf-8"))

    def _read_body(self) -> bytes:
        length = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(length) if length > 0 else b""

    def do_GET(self) -> None:  # noqa: N802
        try:
            self._route_get()
        except FileNotFoundError as exc:
            self._error(404, str(exc))
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            return
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            self._error(500, str(exc))

    def do_POST(self) -> None:  # noqa: N802
        try:
            self._route_post()
        except FileNotFoundError as exc:
            self._error(404, str(exc))
        except (ValueError, RuntimeError) as exc:
            self._error(400, str(exc))
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            return
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            self._error(500, str(exc))

    def do_PATCH(self) -> None:  # noqa: N802
        try:
            self._route_patch()
        except FileNotFoundError as exc:
            self._error(404, str(exc))
        except (ValueError, RuntimeError) as exc:
            self._error(400, str(exc))
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            return
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            self._error(500, str(exc))

    def do_DELETE(self) -> None:  # noqa: N802
        try:
            self._route_delete()
        except FileNotFoundError as exc:
            self._error(404, str(exc))
        except (ValueError, RuntimeError) as exc:
            self._error(400, str(exc))
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            return
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            self._error(500, str(exc))

    def _route_get(self) -> None:
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        if path in ("/", "/index.html"):
            return self._file(STATIC_DIR / "index.html", "text/html; charset=utf-8")
        if path.startswith("/static/"):
            rel = path[len("/static/") :]
            target = (STATIC_DIR / rel).resolve()
            if STATIC_DIR.resolve() not in target.parents and target != STATIC_DIR.resolve():
                raise FileNotFoundError("Not found")
            return self._file(target, self._mime(target))
        if path == "/api/status":
            return self._json(
                {
                    "ok": True,
                    "camera": STUDIO.camera.status(),
                    "cameras": STUDIO.camera.list_cameras(),
                    "data_dir": str(DATA_DIR),
                }
            )
        if path == "/api/projects":
            return self._json({"ok": True, "projects": STUDIO.list_projects()})
        if path.startswith("/api/projects/"):
            parts = [p for p in path.split("/") if p]
            if len(parts) == 3:
                project = STUDIO.summarize_project(STUDIO.load_project(parts[2]))
                scenes = []
                for scene_id in project["scene_order"]:
                    scene = STUDIO.load_scene(project["id"], scene_id)
                    scenes.append(self._scene_payload(project["id"], scene))
                return self._json({"ok": True, "project": project, "scenes": scenes})
        if path == "/live.mjpg":
            return self._stream_mjpeg()
        if path == "/live.jpg":
            jpeg = STUDIO.camera.snapshot()
            return self._send(200, jpeg, "image/jpeg")
        if path.startswith("/media/"):
            parts = [p for p in path.split("/") if p][1:]
            target = STUDIO.media_path(parts)
            return self._file(target, self._mime(target), cache=True)
        raise FileNotFoundError("Not found")

    def _scene_payload(self, project_id: str, scene: dict) -> dict:
        frames = []
        for frame in scene.get("frames", []):
            frames.append(
                {
                    **frame,
                    "url": f"/media/{project_id}/scenes/{scene['id']}/frames/{frame['file']}",
                    "thumb": f"/media/{project_id}/scenes/{scene['id']}/thumbs/{frame['file']}",
                }
            )
        return {**scene, "frames": frames}

    def _route_post(self) -> None:
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        parts = [p for p in path.split("/") if p]
        if path == "/api/camera/start":
            body = self._read_json()
            status = STUDIO.camera.start(
                device=body.get("device"),
                width=int(body.get("width") or 1920),
                height=int(body.get("height") or 1080),
            )
            return self._json({"ok": True, "camera": status})
        if path == "/api/camera/stop":
            STUDIO.camera.stop()
            return self._json({"ok": True, "camera": STUDIO.camera.status()})
        if path == "/api/projects":
            body = self._read_json()
            project = STUDIO.create_project(body.get("title", ""), body.get("logline", ""))
            return self._json({"ok": True, "project": project})
        if len(parts) >= 3 and parts[0] == "api" and parts[1] == "projects":
            project_id = parts[2]
            if len(parts) == 4 and parts[3] == "scenes":
                body = self._read_json()
                scene = STUDIO.add_scene(project_id, body.get("title", ""))
                return self._json({"ok": True, "scene": scene})
            if len(parts) == 4 and parts[3] == "export":
                body = self._read_json()
                result = STUDIO.export_film(project_id, body.get("scene_id"), body.get("fps"))
                return self._json({"ok": True, **result})
            if len(parts) == 6 and parts[3] == "scenes":
                scene_id = parts[4]
                action = parts[5]
                if action == "capture":
                    result = STUDIO.capture(project_id, scene_id)
                    result["scene"] = self._scene_payload(project_id, result["scene"])
                    result["ok"] = True
                    return self._json(result)
                if action == "import":
                    result = STUDIO.import_image(project_id, scene_id, self._read_body())
                    result["scene"] = self._scene_payload(project_id, result["scene"])
                    result["ok"] = True
                    return self._json(result)
                if action == "title":
                    result = STUDIO.add_title_card(project_id, scene_id, self._read_json())
                    result["scene"] = self._scene_payload(project_id, result["scene"])
                    result["ok"] = True
                    return self._json(result)
                if action == "delete-frames":
                    body = self._read_json()
                    result = STUDIO.delete_frames(project_id, scene_id, body.get("ids") or [])
                    result["scene"] = self._scene_payload(project_id, result["scene"])
                    result["ok"] = True
                    return self._json(result)
            if len(parts) == 8 and parts[3] == "scenes" and parts[5] == "frames":
                scene_id = parts[4]
                frame_id = parts[6]
                action = parts[7]
                if action == "duplicate":
                    result = STUDIO.duplicate_frame(project_id, scene_id, frame_id)
                    result["scene"] = self._scene_payload(project_id, result["scene"])
                    result["ok"] = True
                    return self._json(result)
        raise FileNotFoundError("Not found")

    def _route_patch(self) -> None:
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        parts = [p for p in path.split("/") if p]
        body = self._read_json()
        if len(parts) == 3 and parts[0] == "api" and parts[1] == "projects":
            project = STUDIO.update_project(parts[2], body)
            return self._json({"ok": True, "project": project})
        if len(parts) == 5 and parts[0] == "api" and parts[3] == "scenes":
            scene = STUDIO.update_scene(parts[2], parts[4], body)
            return self._json({"ok": True, "scene": self._scene_payload(parts[2], scene)})
        if len(parts) == 7 and parts[5] == "frames":
            scene = STUDIO.update_frame(parts[2], parts[4], parts[6], body)
            return self._json({"ok": True, "scene": self._scene_payload(parts[2], scene)})
        raise FileNotFoundError("Not found")

    def _route_delete(self) -> None:
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        parts = [p for p in path.split("/") if p]
        if len(parts) == 3 and parts[0] == "api" and parts[1] == "projects":
            STUDIO.delete_project(parts[2])
            return self._json({"ok": True})
        if len(parts) == 5 and parts[3] == "scenes":
            project = STUDIO.delete_scene(parts[2], parts[4])
            return self._json({"ok": True, "project": project})
        raise FileNotFoundError("Not found")

    def _stream_mjpeg(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=lanternframe")
        self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
        self.send_header("Pragma", "no-cache")
        self.end_headers()
        last_id = -1
        try:
            while True:
                jpeg, frame_id = STUDIO.camera.wait_frame(last_id, timeout=1.5)
                if not jpeg or frame_id == last_id:
                    if not STUDIO.camera.running:
                        break
                    continue
                last_id = frame_id
                header = (
                    b"--lanternframe\r\n"
                    b"Content-Type: image/jpeg\r\n"
                    + f"Content-Length: {len(jpeg)}\r\n\r\n".encode("ascii")
                )
                self.wfile.write(header)
                self.wfile.write(jpeg)
                self.wfile.write(b"\r\n")
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            return

    def _file(self, path: Path, content_type: str, cache: bool = False) -> None:
        if not path.exists() or not path.is_file():
            raise FileNotFoundError("Not found")
        data = path.read_bytes()
        extra = {"Cache-Control": "private, max-age=3600"} if cache else None
        self._send(200, data, content_type, extra)

    def _mime(self, path: Path) -> str:
        return {
            ".html": "text/html; charset=utf-8",
            ".css": "text/css; charset=utf-8",
            ".js": "application/javascript; charset=utf-8",
            ".svg": "image/svg+xml",
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".png": "image/png",
            ".webp": "image/webp",
            ".mp4": "video/mp4",
            ".json": "application/json; charset=utf-8",
            ".ico": "image/x-icon",
        }.get(path.suffix.lower(), "application/octet-stream")


def main() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"Lantern Studio running at http://{HOST}:{PORT}")
    print(f"Projects live in {DATA_DIR}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down")
    finally:
        STUDIO.camera.stop()
        server.server_close()


if __name__ == "__main__":
    main()
