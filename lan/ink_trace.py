"""电脑书写痕迹记录与回放（增量局部区域记录，不录全屏视频）。

原理：
- 以「参考帧差分」捕捉屏幕变化：参考帧只在真正写入一次记录后才更新，
  因此慢速书写（每一小步变化都很轻微）不会因为单帧差值低于阈值而漏笔。
- 每次有变化时，把画面分成小网格并合并相邻变化格为少量脏矩形（dirty rects），
  直接从当前原图裁出这些小矩形存成无损 PNG（补丁），只把新画面盖回去即可精确回放。
- 若单帧变化区域过大（比如翻页/全屏动画，脏面积占比 > 45% 或矩形块过多），
  自动改用整帧 JPEG 作为补丁，兼顾小体积与极端场景下的性能。
- 定期写入全屏 JPEG 关键帧（keyframes），使回放任意时间点时只需从最近关键帧
  补画少量补丁，哪怕长时间录制也能瞬间跳转、且图像精确还原。
- 录制产物为单个 `.ink` 文件（ZIP 容器，内含 manifest.json / events.json /
  base.jpg / patches/* / keyframes/*），可导出为离线自包含 HTML 播放器。
- 仅依赖 Python 标准库与 Pillow，不依赖 numpy / cv2 / mss / av。
"""

from __future__ import annotations

import base64
import io
import json
import math
import os
import re
import shutil
import threading
import time
import zipfile
from datetime import datetime

from PIL import Image, ImageChops

FORMAT_TAG = "pcm-ink-trace"
FORMAT_VERSION = 1

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,80}$")


def _resample_box():
    return getattr(getattr(Image, "Resampling", Image), "BOX", Image.BOX)


def _resample_bilinear():
    return getattr(getattr(Image, "Resampling", Image), "BILINEAR", Image.BILINEAR)


def safe_session_id(value) -> str | None:
    """校验会话 id（纯字母数字下划线短横线，杜绝路径穿越）。"""
    s = str(value or "")
    return s if _SAFE_ID_RE.match(s) else None


def compute_diff_mask(prev_img: Image.Image, cur_img: Image.Image, threshold: int = 16) -> Image.Image:
    """返回 L 模式二值掩膜：任一 RGB 通道差值 >= threshold 的像素标为 255，否则 0。

    使用三通道最大差而非灰度亮度差，避免红/蓝等彩色笔迹因亮度加权被低估而漏记。
    """
    if prev_img.size != cur_img.size:
        raise ValueError("diff size mismatch: %r vs %r" % (prev_img.size, cur_img.size))
    if prev_img.mode != "RGB":
        prev_img = prev_img.convert("RGB")
    if cur_img.mode != "RGB":
        cur_img = cur_img.convert("RGB")
    d = ImageChops.difference(prev_img, cur_img)
    r, g, b = d.split()
    mx = ImageChops.lighter(ImageChops.lighter(r, g), b)
    th = max(1, min(255, int(threshold)))
    return mx.point(lambda v: 255 if v >= th else 0)


def find_dirty_rects(mask: Image.Image, cell_size: int = 32,
                     merge_gap: int = 2) -> list[tuple[int, int, int, int]]:
    """把二值变化掩膜合并成少量像素矩形 (x, y, w, h)。

    1) 先把掩膜 BOX 缩小到网格分辨率判断哪些 cell 有变化（纯 C 缩放，极快）；
    2) 对占用 cell 做邻近连通聚类（切比雪夫距离 <= 1+merge_gap 的 cell 合并成一簇），
       避免一行文字被拆成几十个相邻小碎框，同时也不会把屏幕两端的零星变化
       硬塞进一个覆盖全屏的大矩形。
    """
    w, h = mask.size
    cs = max(8, int(cell_size))
    gw = max(1, (w + cs - 1) // cs)
    gh = max(1, (h + cs - 1) // cs)
    if (gw, gh) != (w, h):
        small = mask.resize((gw, gh), _resample_box())
    else:
        small = mask
    small = small.point(lambda v: 255 if v > 0 else 0)
    px = small.load()
    occupied = {(x, y) for y in range(gh) for x in range(gw) if px[x, y] > 0}
    if not occupied:
        return []

    reach = 1 + max(0, int(merge_gap))
    visited = set()
    rects: list[tuple[int, int, int, int]] = []
    for seed in list(occupied):
        if seed in visited:
            continue
        stack = [seed]
        visited.add(seed)
        minx = maxx = seed[0]
        miny = maxy = seed[1]
        while stack:
            cx, cy = stack.pop()
            if cx < minx:
                minx = cx
            if cx > maxx:
                maxx = cx
            if cy < miny:
                miny = cy
            if cy > maxy:
                maxy = cy
            for ny in range(cy - reach, cy + reach + 1):
                for nx in range(cx - reach, cx + reach + 1):
                    if (nx, ny) in occupied and (nx, ny) not in visited:
                        visited.add((nx, ny))
                        stack.append((nx, ny))
        x0 = max(0, minx * cs)
        y0 = max(0, miny * cs)
        x1 = min(w, (maxx + 1) * cs)
        y1 = min(h, (maxy + 1) * cs)
        rects.append((x0, y0, max(1, x1 - x0), max(1, y1 - y0)))
    rects.sort(key=lambda r: (r[1], r[0]))
    return rects


def _jpeg_bytes(img: Image.Image, quality: int = 86, subsampling: int = 0) -> bytes:
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=quality, subsampling=subsampling)
    return buf.getvalue()


def _png_bytes(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, "PNG", optimize=False)
    return buf.getvalue()


def normalize_frame(img: Image.Image, max_dim: int, size=None) -> Image.Image:
    """转 RGB 并按 max_dim 限制长边（首次确定尺寸后后续帧强制同尺寸，保证像素严格对齐）。"""
    if isinstance(img, (bytes, bytearray)):
        img = Image.open(io.BytesIO(bytes(img)))
    if img.mode != "RGB":
        img = img.convert("RGB")
    if size is not None:
        if img.size != tuple(size):
            img = img.resize(tuple(size), _resample_bilinear())
        return img
    w0, h0 = img.size
    md = max(320, int(max_dim))
    scale = min(1.0, md / float(max(w0, h0))) if max(w0, h0) > 0 else 1.0
    tw = max(2, int(round(w0 * scale)))
    th = max(2, int(round(h0 * scale)))
    if (tw, th) != (w0, h0):
        return img.resize((tw, th), _resample_bilinear())
    return img.copy()


class InkTraceSession:
    """单次书写痕迹录制会话（后台线程采样，写临时目录，停止时打包成单个 .ink 文件）。"""

    def __init__(self, grabber, out_dir: str, fps: float = 12.0,
                 max_dim: int = 1600, threshold: int = 16,
                 cell_size: int = 32, keyframe_events: int = 120,
                 keyframe_ms: float = 20000.0):
        self.grabber = grabber
        self.out_dir = os.path.abspath(out_dir)
        self.fps = max(2.0, min(30.0, float(fps)))
        self.max_dim = max(640, min(2560, int(max_dim)))
        self.threshold = max(2, min(120, int(threshold)))
        self.cell_size = max(8, min(128, int(cell_size)))
        self.keyframe_events = max(20, int(keyframe_events))
        self.keyframe_ms = max(3000.0, float(keyframe_ms))

        self.session_id = "ink_%s_%s" % (
            datetime.now().strftime("%Y%m%d_%H%M%S"),
            ("%04x" % (int(time.time() * 1000) & 0xffff)),
        )
        self.tmp_dir = os.path.join(self.out_dir, ".tmp_" + self.session_id)
        self.final_path = os.path.join(self.out_dir, self.session_id + ".ink")

        self._stop_evt = threading.Event()
        self._ready_evt = threading.Event()
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None

        self.running = False
        self.started_wall = ""
        self.error = ""
        self.width = 0
        self.height = 0

        self._t0_mono = 0.0
        self._sampled_frames = 0
        self._events: list[dict] = []
        self._events_since_kf = 0
        self._last_kf_ms = 0
        self._ref_img: Image.Image | None = None
        self._written_bytes = 0
        self._last_saved: dict | None = None
        self._last_sample_t_ms = 0

    # ------------------------------------------------------------------ 控制

    def start(self, ready_timeout: float = 5.0):
        if self.running or (self._thread is not None and self._thread.is_alive()):
            return True, "已经在记录中"
        try:
            os.makedirs(self.out_dir, exist_ok=True)
            if os.path.exists(self.tmp_dir):
                shutil.rmtree(self.tmp_dir, ignore_errors=True)
            os.makedirs(os.path.join(self.tmp_dir, "patches"), exist_ok=True)
            os.makedirs(os.path.join(self.tmp_dir, "keyframes"), exist_ok=True)
        except Exception as e:
            self.error = "无法创建记录目录: %s" % e
            return False, self.error

        self._stop_evt.clear()
        self._ready_evt.clear()
        self.error = ""
        self._last_saved = None
        self.running = True
        self._thread = threading.Thread(target=self._run, name="ink-trace-rec", daemon=True)
        self._thread.start()

        self._ready_evt.wait(timeout=max(0.5, float(ready_timeout)))
        with self._lock:
            if not self.running and self.error:
                return False, self.error
        return True, ""

    def stop(self, join_timeout: float = 15.0):
        t = self._thread
        if t is None:
            with self._lock:
                info = self._last_saved
            return True, (info or {"id": self.session_id, "already_stopped": True})
        self._stop_evt.set()
        t.join(timeout=max(1.0, float(join_timeout)))
        if t.is_alive():
            return False, {"error": "记录线程尚未结束，请稍候"}
        with self._lock:
            info = self._last_saved
            err = self.error
        if info is None and err:
            return False, {"error": err}
        return True, (info or {"id": self.session_id})

    def status(self) -> dict:
        with self._lock:
            dur_ms = 0
            if self.running and self._t0_mono:
                dur_ms = int((time.monotonic() - self._t0_mono) * 1000)
            return {
                "type": "ink_state",
                "running": bool(self.running),
                "recording": bool(self.running),
                "id": self.session_id if (self.running or self._last_saved is None) else self._last_saved.get("id"),
                "seconds": round(dur_ms / 1000.0, 1),
                "duration_ms": dur_ms,
                "event_count": len(self._events),
                "size_bytes": int(self._written_bytes),
                "width": self.width,
                "height": self.height,
                "fps": self.fps,
                "max_dim": self.max_dim,
                "threshold": self.threshold,
                "error": self.error or "",
                "last_saved": self._last_saved,
            }

    # ------------------------------------------------------------------ 线程内部

    def _write_tmp_file(self, rel_path: str, data: bytes):
        full = os.path.join(self.tmp_dir, rel_path.replace("/", os.sep))
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "wb") as f:
            f.write(data)
        with self._lock:
            self._written_bytes += len(data) + 64

    def _run(self):
        try:
            raw0 = self.grabber()
            if raw0 is None:
                raise RuntimeError("抓屏失败：当前环境无法获取屏幕画面（若在用摄像头模式请先切回屏幕画面）")
            base_img = normalize_frame(raw0, self.max_dim)
            self.width, self.height = base_img.size
            base_jpg = _jpeg_bytes(base_img, quality=88, subsampling=0)
            self._write_tmp_file("base.jpg", base_jpg)
            # 参考帧记录前端实际拥有的画面：初始为无损底图（避免 JPEG 量化噪点被误判成笔迹），
            # 之后每写入一块补丁就把「实际发出的补丁像素」贴回参考帧，绝不把未发送的原图像素标成已发送。
            self._ref_img = base_img.copy()

            self._t0_mono = time.monotonic()
            self.started_wall = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            self._last_kf_ms = 0

            with self._lock:
                self.running = True
            self._ready_evt.set()

            interval = 1.0 / self.fps
            next_tick = time.monotonic()
            while not self._stop_evt.is_set():
                self._sample_once()
                next_tick += interval
                now = time.monotonic()
                if next_tick < now - interval:
                    # 抓屏耗时超过一个周期时不追帧风暴，顺延下一拍
                    next_tick = now
                delay = next_tick - now
                if delay > 0:
                    self._stop_evt.wait(delay)

            # 收尾前再抓最后一帧（带 force），确保用户点停止前的最后一笔也落盘
            try:
                self._sample_once(force=True)
            except Exception as e:
                self.error = "最后一帧采样失败: %s" % e
            self._finalize()
        except Exception as e:
            self.error = str(e) or e.__class__.__name__
            self._ready_evt.set()
        finally:
            with self._lock:
                self.running = False
            self._ready_evt.set()
            close_fn = getattr(self.grabber, "close", None)
            if callable(close_fn):
                try:
                    close_fn()
                except Exception:
                    pass
            # 清理录制临时目录（无论成功失败都不留垃圾）
            shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def _sample_once(self, force: bool = False):
        cur_raw = self.grabber()
        if cur_raw is None:
            return
        cur = normalize_frame(cur_raw, self.max_dim, size=(self.width, self.height))
        with self._lock:
            self._sampled_frames += 1
            ref = self._ref_img
        if ref is None:
            ref = cur

        now_mono = time.monotonic()
        t_ms = max(0, int((now_mono - self._t0_mono) * 1000))

        # 平时用正常阈值让慢写微弱变化继续累积；停止收尾（force）时阈值降为 1，
        # 把最后一点低于常规阈值的残余色差也写入补丁，保证末帧像素级精确收敛。
        mask = compute_diff_mask(ref, cur, 1 if force else self.threshold)
        bbox = mask.getbbox()
        if bbox is None:
            with self._lock:
                self._last_sample_t_ms = t_ms
            return

        # 检查是否到了写关键帧的时机
        due_kf = (self._events_since_kf >= self.keyframe_events or
                  ((t_ms - self._last_kf_ms) >= self.keyframe_ms and self._events_since_kf > 0))

        rects = find_dirty_rects(mask, cell_size=self.cell_size)
        dirty_area = sum(rw * rh for (_, _, rw, rh) in rects)
        use_full = (dirty_area > 0.45 * self.width * self.height) or (len(rects) > 16) or not rects

        ev_index = len(self._events)
        items = []

        if due_kf:
            # 写全屏 JPEG 关键帧（画面完整快照），参考帧同步替换为该 JPEG 解码图（与前端像素一致）
            kf_rel = "keyframes/k%05d.jpg" % ev_index
            kf_bytes = _jpeg_bytes(cur, quality=86, subsampling=0)
            self._write_tmp_file(kf_rel, kf_bytes)
            ev = {"t": t_ms, "keyframe": kf_rel, "items": []}
            new_ref = Image.open(io.BytesIO(kf_bytes)).convert("RGB")
            with self._lock:
                if self._events and t_ms < self._events[-1]["t"]:
                    ev["t"] = self._events[-1]["t"]
                self._events.append(ev)
                self._events_since_kf = 0
                self._last_kf_ms = ev["t"]
                self._ref_img = new_ref
                self._last_sample_t_ms = ev["t"]
            return

        next_ref = self._ref_img.copy()
        if use_full:
            p_rel = "patches/f%06d.jpg" % ev_index
            p_bytes = _jpeg_bytes(cur, quality=86, subsampling=1)
            self._write_tmp_file(p_rel, p_bytes)
            items.append([p_rel, 0, 0, self.width, self.height])
            next_ref = Image.open(io.BytesIO(p_bytes)).convert("RGB")
        else:
            for i, (rx, ry, rw, rh) in enumerate(rects):
                patch = cur.crop((rx, ry, rx + rw, ry + rh))
                p_rel = "patches/p%06d_%d.png" % (ev_index, i)
                self._write_tmp_file(p_rel, _png_bytes(patch))
                items.append([p_rel, rx, ry, rw, rh])
                # 只把「实际发送的补丁像素」贴入参考帧：未发送的微弱变化保留在参考差中继续累积
                next_ref.paste(patch, (rx, ry))

        ev = {"t": t_ms, "items": items}
        with self._lock:
            if self._events and t_ms < self._events[-1]["t"]:
                ev["t"] = self._events[-1]["t"]
            self._events.append(ev)
            self._events_since_kf += 1
            self._ref_img = next_ref
            self._last_sample_t_ms = ev["t"]

    def _finalize(self):
        dur_ms = max(0, int((time.monotonic() - self._t0_mono) * 1000)) if self._t0_mono else 0
        events = self._events
        manifest = {
            "format": FORMAT_TAG,
            "version": FORMAT_VERSION,
            "id": self.session_id,
            "created_at": self.started_wall or datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "width": self.width,
            "height": self.height,
            "duration_ms": dur_ms,
            "fps": self.fps,
            "max_dim": self.max_dim,
            "threshold": self.threshold,
            "event_count": len(events),
            "sampled_frames": self._sampled_frames,
            "base_file": "base.jpg",
            "notes": "增量局部书写痕迹记录（只记屏幕变化小区域）",
        }

        part_path = self.final_path + ".part"
        with zipfile.ZipFile(part_path, "w", allowZip64=True) as zf:
            zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False).encode("utf-8"),
                        compress_type=zipfile.ZIP_DEFLATED)
            zf.writestr("events.json", json.dumps(events, ensure_ascii=False).encode("utf-8"),
                        compress_type=zipfile.ZIP_DEFLATED)
            base_path = os.path.join(self.tmp_dir, "base.jpg")
            if os.path.isfile(base_path):
                zf.write(base_path, "base.jpg", compress_type=zipfile.ZIP_STORED)
            for rel_dir in ("patches", "keyframes"):
                d_full = os.path.join(self.tmp_dir, rel_dir)
                if not os.path.isdir(d_full):
                    continue
                for fn in sorted(os.listdir(d_full)):
                    fp = os.path.join(d_full, fn)
                    if os.path.isfile(fp):
                        zf.write(fp, rel_dir + "/" + fn, compress_type=zipfile.ZIP_STORED)
        os.replace(part_path, self.final_path)
        size_bytes = os.path.getsize(self.final_path)

        summary = {
            "id": self.session_id,
            "name": self.session_id + ".ink",
            "created_at": manifest["created_at"],
            "duration_ms": dur_ms,
            "size_bytes": size_bytes,
            "event_count": len(events),
            "width": self.width,
            "height": self.height,
        }
        with self._lock:
            self._last_saved = summary


class InkTraceManager:
    """管理当前录制会话（单实例运行），并负责列出/读取/删除 .ink 历史文件。"""

    def __init__(self, out_dir_getter, grabber_factory):
        """
        out_dir_getter: 返回录制保存根目录的 callable
        grabber_factory: 无参 callable，返回一个用于本次录制的 grabber（返回 PIL.Image）
        """
        self._out_dir_getter = out_dir_getter
        self._grabber_factory = grabber_factory
        self._lock = threading.Lock()
        self._session: InkTraceSession | None = None

    def out_dir(self) -> str:
        p = os.path.join(self._out_dir_getter(), "ink")
        os.makedirs(p, exist_ok=True)
        return p

    def status(self) -> dict:
        with self._lock:
            s = self._session
            if s is not None:
                return s.status()
            return {
                "type": "ink_state", "running": False, "recording": False,
                "id": None, "seconds": 0, "duration_ms": 0, "event_count": 0,
                "size_bytes": 0, "width": 0, "height": 0, "error": "",
                "last_saved": None,
            }

    def start(self, fps: float = 12.0, max_dim: int = 1600, threshold: int = 16):
        with self._lock:
            cur = self._session
            if cur is not None and cur.running:
                st = cur.status()
                st["message"] = "已经在记录书写痕迹"
                return True, st
            try:
                grabber = self._grabber_factory()
            except Exception as e:
                return False, {"type": "ink_state", "running": False, "recording": False,
                               "error": "抓屏初始化失败: %s" % e}
            sess = InkTraceSession(
                grabber=grabber, out_dir=self.out_dir(),
                fps=fps, max_dim=max_dim, threshold=threshold,
            )
            self._session = sess
        ok, msg = sess.start()
        st = sess.status()
        if not ok:
            st["error"] = st.get("error") or msg or "启动记录失败"
            with self._lock:
                if self._session is sess:
                    self._session = None
            return False, st
        return True, st

    def stop(self):
        with self._lock:
            sess = self._session
        if sess is None:
            st = self.status()
            return True, st
        ok, info = sess.stop()
        st = sess.status()
        if ok and info:
            st["last_saved"] = info
            st["saved_id"] = info.get("id")
        elif not ok:
            st["error"] = st.get("error") or str(info.get("error", "停止失败") if isinstance(info, dict) else info)
        with self._lock:
            if self._session is sess:
                self._session = None
        st["running"] = False
        st["recording"] = False
        return ok, st

    def list_sessions(self) -> list[dict]:
        return list_sessions(self.out_dir())

    def path_for(self, session_id: str) -> str | None:
        sid = safe_session_id(session_id)
        if not sid:
            return None
        p = os.path.join(self.out_dir(), sid + ".ink")
        return p if os.path.isfile(p) else None

    def is_recording_id(self, session_id: str) -> bool:
        st = self.status()
        return bool(st.get("running") and st.get("id") == session_id)

    def delete(self, session_id: str) -> tuple[bool, str]:
        sid = safe_session_id(session_id)
        if not sid:
            return False, "会话 id 不合法"
        if self.is_recording_id(sid):
            return False, "正在记录这个会话，先点停止再删除"
        p = os.path.join(self.out_dir(), sid + ".ink")
        if not os.path.isfile(p):
            return False, "没有这个书写记录"
        try:
            os.remove(p)
            return True, ""
        except Exception as e:
            return False, "删除失败: %s" % e


# ---------------------------------------------------------------------- 读取 / 导出


def list_sessions(out_dir: str) -> list[dict]:
    out = []
    if not os.path.isdir(out_dir):
        return out
    for fn in os.listdir(out_dir):
        if not fn.endswith(".ink"):
            continue
        sid = safe_session_id(fn[:-4])
        if not sid:
            continue
        p = os.path.join(out_dir, fn)
        try:
            with zipfile.ZipFile(p, "r") as zf:
                mf = json.loads(zf.read("manifest.json").decode("utf-8"))
            out.append({
                "id": mf.get("id", sid),
                "name": fn,
                "created_at": mf.get("created_at", ""),
                "duration_ms": int(mf.get("duration_ms", 0) or 0),
                "size_bytes": os.path.getsize(p),
                "event_count": int(mf.get("event_count", 0) or 0),
                "width": int(mf.get("width", 0) or 0),
                "height": int(mf.get("height", 0) or 0),
            })
        except Exception:
            # 损坏或写入半截的文件不进列表
            continue
    out.sort(key=lambda x: x.get("created_at", ""), reverse=True)
    return out


def _open_valid_ink(ink_path: str) -> zipfile.ZipFile:
    if not ink_path or not os.path.isfile(ink_path):
        raise FileNotFoundError("书写记录不存在")
    zf = zipfile.ZipFile(ink_path, "r")
    try:
        mf = json.loads(zf.read("manifest.json").decode("utf-8"))
        if mf.get("format") != FORMAT_TAG:
            raise ValueError("不是有效的书写痕迹文件")
    except Exception:
        zf.close()
        raise
    return zf


def read_meta(ink_path: str) -> dict:
    with _open_valid_ink(ink_path) as zf:
        mf = json.loads(zf.read("manifest.json").decode("utf-8"))
        ev = json.loads(zf.read("events.json").decode("utf-8"))
    return {
        "id": mf.get("id"),
        "created_at": mf.get("created_at"),
        "width": mf.get("width"),
        "height": mf.get("height"),
        "duration_ms": mf.get("duration_ms"),
        "event_count": len(ev),
        "base_file": mf.get("base_file", "base.jpg"),
        "events": ev,
    }


def _mime_for(name: str) -> str:
    return "image/jpeg" if name.lower().endswith((".jpg", ".jpeg")) else "image/png"


def read_images_b64(ink_path: str, filenames, max_files: int = 400,
                    max_total_bytes: int = 48 * 1024 * 1024) -> dict:
    """从 .ink 中批量读取图片，返回 {文件名: dataURL}。带白名单校验和字节预算保护。"""
    if not isinstance(filenames, (list, tuple)):
        raise ValueError("files 必须是数组")
    names = []
    seen = set()
    for fn in filenames[:max_files]:
        s = str(fn or "")
        if not s or s in seen or ".." in s or s.startswith("/") or "\\" in s:
            continue
        seen.add(s)
        names.append(s)
    out = {}
    total = 0
    with _open_valid_ink(ink_path) as zf:
        valid = set(zf.namelist())
        for fn in names:
            if fn not in valid:
                continue
            raw = zf.read(fn)
            total += len(raw)
            if total > max_total_bytes:
                break
            b64 = base64.b64encode(raw).decode("ascii")
            out[fn] = "data:%s;base64,%s" % (_mime_for(fn), b64)
    return out


def build_standalone_html(ink_path: str) -> str:
    """生成完全离线自包含的 HTML 书写回放文件（内嵌所有图片与播放器 JS，零外部依赖）。"""
    meta = read_meta(ink_path)
    base_file = meta["base_file"]
    # 收集所有需要的图片 key（关键帧 + 所有补丁 + 底图）
    all_files = [base_file]
    for ev in meta["events"]:
        if ev.get("keyframe"):
            all_files.append(ev["keyframe"])
        for it in ev.get("items", []):
            if it and it[0]:
                all_files.append(it[0])
    images = {}
    with _open_valid_ink(ink_path) as zf:
        valid = set(zf.namelist())
        for fn in dict.fromkeys(all_files):  # 保持顺序去重
            if fn in valid:
                raw = zf.read(fn)
                images[fn] = "data:%s;base64,%s" % (_mime_for(fn), base64.b64encode(raw).decode("ascii"))

    def js_json(obj):
        return json.dumps(obj, ensure_ascii=False).replace("</", "<\\/")

    manifest_payload = {k: v for k, v in meta.items() if k != "events"}
    title_text = "书写痕迹回放 · %s" % (meta.get("created_at") or meta.get("id") or "")
    template = _STANDALONE_HTML_TEMPLATE
    html = (template
            .replace("__PAGE_TITLE__", _escape_html(title_text))
            .replace("__META_JSON__", js_json(manifest_payload))
            .replace("__EVENTS_JSON__", js_json(meta["events"]))
            .replace("__IMAGES_JSON__", js_json(images)))
    return html


def run_self_test(tmp_dir: str | None = None) -> bool:
    """供打包后 exe 冒烟自检调用：真实跑一遍差分采样 -> .ink 打包 -> 读取 -> 离线HTML导出。"""
    import tempfile
    from PIL import ImageDraw

    own_tmp = tmp_dir is None
    work = tmp_dir or tempfile.mkdtemp(prefix="ink_selftest_")
    try:
        os.makedirs(work, exist_ok=True)
        state = {"n": 0}

        def fake_grabber():
            state["n"] += 1
            im = Image.new("RGB", (480, 320), (250, 250, 248))
            if state["n"] >= 2:
                d = ImageDraw.Draw(im)
                # 模拟一笔慢慢延伸的字迹
                x_end = min(400, 60 + state["n"] * 30)
                d.line([(40, 120), (x_end, 120)], fill=(25, 25, 30), width=5)
            return im

        sess = InkTraceSession(grabber=fake_grabber, out_dir=work, fps=30, max_dim=640, threshold=16)
        ok, msg = sess.start(ready_timeout=3.0)
        if not ok:
            return False
        time.sleep(0.35)
        ok_stop, info = sess.stop(join_timeout=5.0)
        if not ok_stop or not os.path.isfile(sess.final_path):
            return False
        meta = read_meta(sess.final_path)
        if not meta.get("events") or meta.get("width") != 480:
            return False
        first_key = None
        for ev in meta["events"]:
            if ev.get("keyframe"):
                first_key = ev["keyframe"]
                break
            if ev.get("items"):
                first_key = ev["items"][0][0]
                break
        imgs = read_images_b64(sess.final_path, [first_key] if first_key else [])
        if first_key and first_key not in imgs:
            return False
        html = build_standalone_html(sess.final_path)
        return "<canvas" in html and "data:image/" in html and "http://" not in html
    except Exception:
        return False
    finally:
        if own_tmp:
            shutil.rmtree(work, ignore_errors=True)


def _escape_html(s: str) -> str:
    return (str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;"))


_STANDALONE_HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>__PAGE_TITLE__</title>
<style>
  * { box-sizing: border-box; }
  html, body { margin: 0; height: 100%; background: #0b0c10; color: #eceef2;
    font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei", sans-serif; }
  .wrap { display: flex; flex-direction: column; height: 100vh; height: 100dvh; }
  header { display: flex; align-items: center; justify-content: space-between; padding: 10px 16px;
    border-bottom: 1px solid rgba(255,255,255,.08); font-size: 14px; color: #d7c092; }
  header .sub { color: #9aa0ab; font-size: 12px; margin-left: 8px; }
  .stage { flex: 1; min-height: 0; display: flex; align-items: center; justify-content: center; padding: 10px; }
  canvas { max-width: 100%; max-height: 100%; background: #000; border-radius: 8px;
    box-shadow: 0 8px 30px rgba(0,0,0,.5); }
  .ctrl { padding: 10px 16px calc(14px + env(safe-area-inset-bottom)); background: #13151c;
    border-top: 1px solid rgba(255,255,255,.08); }
  input[type=range] { width: 100%; accent-color: #d7b46a; margin: 4px 0 10px; }
  .row { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
  button { background: #1d2029; color: #eceef2; border: 1px solid rgba(215,180,106,.32);
    border-radius: 9px; padding: 8px 13px; font-size: 13px; cursor: pointer; }
  button.primary { background: rgba(215,180,106,.18); color: #f2d592; border-color: rgba(215,180,106,.6); }
  .time { font-variant-numeric: tabular-nums; color: #d7b46a; font-size: 13px; margin-left: auto; }
  .hint { color: #858b96; font-size: 11px; margin-top: 8px; }
</style>
</head>
<body>
<div class="wrap">
  <header><div>书写痕迹回放<span class="sub" id="meta-line"></span></div><div id="stat-line" class="sub"></div></header>
  <div class="stage"><canvas id="cv"></canvas></div>
  <div class="ctrl">
    <input type="range" id="seek" min="0" max="1000" value="0" step="1">
    <div class="row">
      <button id="play" class="primary">暂停</button>
      <button id="restart">从头回放</button>
      <button id="speed">1×</button>
      <button id="snap">保存当前画面 PNG</button>
      <span class="time" id="time">00:00.0 / 00:00.0</span>
    </div>
    <div class="hint">只记录了屏幕变化的小块区域 · 拖动进度条可回看任意一笔 · 空格键播放/暂停，←/→ 快退/快进 2 秒</div>
  </div>
</div>
<script>
(function () {
  var META = __META_JSON__;
  var EVENTS = __EVENTS_JSON__;
  var IMAGES = __IMAGES_JSON__;
  var cv = document.getElementById('cv');
  var ctx = cv.getContext('2d');
  cv.width = META.width; cv.height = META.height;

  var cache = {};
  function getImg(key) {
    if (!key || !IMAGES[key]) return null;
    if (cache[key]) return cache[key].complete ? cache[key] : null;
    var im = new Image();
    im.src = IMAGES[key];
    cache[key] = im;
    return im.complete ? im : null;
  }
  // 预热加载全部图片，加载完成后重绘当前画面
  var pending = 0;
  Object.keys(IMAGES).forEach(function (k) {
    pending++;
    var im = new Image();
    im.onload = im.onerror = function () { cache[k] = im; pending--; if (pending % 10 === 0 || pending === 0) renderAt(playhead, true); };
    im.src = IMAGES[k];
    cache[k] = im;
  });

  var playhead = 0, playing = true, speed = 1, lastRaf = performance.now(), drawnUntil = -1;
  var seekEl = document.getElementById('seek');
  seekEl.max = String(Math.max(1, META.duration_ms));

  function fmt(ms) {
    var s = Math.max(0, ms) / 1000;
    var m = Math.floor(s / 60);
    var r = s - m * 60;
    return (m < 10 ? '0' : '') + m + ':' + (r < 10 ? '0' : '') + r.toFixed(1);
  }

  function drawEvent(ev, loadedOnly) {
    if (ev.keyframe) {
      var kf = getImg(ev.keyframe);
      if (kf) ctx.drawImage(kf, 0, 0, cv.width, cv.height);
      return;
    }
    var items = ev.items || [];
    for (var i = 0; i < items.length; i++) {
      var it = items[i];
      var im = getImg(it[0]);
      if (im && im.complete && im.naturalWidth > 0) ctx.drawImage(im, 0, 0, im.naturalWidth, im.naturalHeight, it[1], it[2], it[3], it[4]);
    }
  }

  function renderAt(t, forceFull) {
    t = Math.max(0, Math.min(META.duration_ms, t));
    if (forceFull || t < drawnUntil) {
      var kIdx = -1;
      for (var i = 0; i < EVENTS.length && EVENTS[i].t <= t; i++) {
        if (EVENTS[i].keyframe) kIdx = i;
      }
      if (kIdx >= 0) {
        var kf = getImg(EVENTS[kIdx].keyframe);
        if (kf && kf.complete) {
          ctx.drawImage(kf, 0, 0, cv.width, cv.height);
          for (var j = kIdx + 1; j < EVENTS.length && EVENTS[j].t <= t; j++) drawEvent(EVENTS[j], false);
        } else {
          drawBaseAndAll(t);
        }
      } else {
        drawBaseAndAll(t);
      }
    } else {
      for (var k = 0; k < EVENTS.length; k++) {
        if (EVENTS[k].t > drawnUntil && EVENTS[k].t <= t) drawEvent(EVENTS[k], false);
      }
    }
    drawnUntil = t;
    playhead = t;
    document.getElementById('time').textContent = fmt(t) + ' / ' + fmt(META.duration_ms);
    seekEl.value = String(Math.round(t));
  }

  function drawBaseAndAll(t) {
    var b = getImg(META.base_file || 'base.jpg');
    if (b && b.complete) ctx.drawImage(b, 0, 0, cv.width, cv.height);
    else { ctx.fillStyle = '#ffffff'; ctx.fillRect(0, 0, cv.width, cv.height); }
    for (var j = 0; j < EVENTS.length && EVENTS[j].t <= t; j++) drawEvent(EVENTS[j], false);
  }

  function tick(now) {
    var dt = now - lastRaf;
    lastRaf = now;
    if (playing) {
      playhead += dt * speed;
      if (playhead >= META.duration_ms) { playhead = META.duration_ms; playing = false; document.getElementById('play').textContent = '播放'; }
      renderAt(playhead, false);
    }
    requestAnimationFrame(tick);
  }

  document.getElementById('play').onclick = function () {
    if (playhead >= META.duration_ms) playhead = 0;
    playing = !playing;
    this.textContent = playing ? '暂停' : '播放';
  };
  document.getElementById('restart').onclick = function () { playhead = 0; playing = true; document.getElementById('play').textContent = '暂停'; renderAt(0, true); };
  var SPEEDS = [1, 2, 4, 8, 0.5];
  document.getElementById('speed').onclick = function () {
    speed = SPEEDS[(SPEEDS.indexOf(speed) + 1) % SPEEDS.length];
    this.textContent = speed + '×';
  };
  seekEl.addEventListener('input', function () {
    playing = false; document.getElementById('play').textContent = '播放';
    renderAt(+this.value, true);
  });
  document.getElementById('snap').onclick = function () {
    var a = document.createElement('a');
    a.download = 'ink-frame-' + Math.round(playhead) + 'ms.png';
    a.href = cv.toDataURL('image/png');
    document.body.appendChild(a); a.click(); a.remove();
  };
  window.addEventListener('keydown', function (e) {
    if (e.code === 'Space') { e.preventDefault(); document.getElementById('play').click(); }
    else if (e.code === 'ArrowLeft') { playing = false; document.getElementById('play').textContent = '播放'; renderAt(playhead - 2000, true); }
    else if (e.code === 'ArrowRight') { playing = false; document.getElementById('play').textContent = '播放'; renderAt(playhead + 2000, true); }
  });
  document.getElementById('meta-line').textContent = META.created_at + ' · ' + META.width + '×' + META.height;
  renderAt(0, true);
  requestAnimationFrame(tick);
})();
</script>
</body>
</html>
"""
