# -*- coding: utf-8 -*-
"""屏幕横幅与角落气泡：样式模板、参数规范化、自动折行与多位置堆叠几何计算（纯标准库）。

把样式计算与 tkinter 窗口创建解耦，方便在 CI / 无显示器环境下做纯函数测试。
"""
from __future__ import annotations

import re

# 8 套高颜值模板（黑金、科技蓝、极简白、霓虹粉、警示红、薄荷绿、落日橙、赛博紫）
TEMPLATES = {
    "dark_gold": {
        "label": "黑金质感",
        "bg": "#14161f", "color": "#f5d78e", "border_color": "#d4af6a",
        "alpha": 0.95, "font_size": 38, "bold": True, "border_width": 2,
    },
    "cyber_blue": {
        "label": "科技蓝光",
        "bg": "#0b1c30", "color": "#7ee8ff", "border_color": "#24b5ff",
        "alpha": 0.94, "font_size": 38, "bold": True, "border_width": 2,
    },
    "clean_light": {
        "label": "极简白玻",
        "bg": "#f7f8fc", "color": "#1f2430", "border_color": "#d5dae6",
        "alpha": 0.96, "font_size": 36, "bold": True, "border_width": 2,
    },
    "neon_pink": {
        "label": "霓虹甜酷",
        "bg": "#241026", "color": "#ff9de2", "border_color": "#ff4fc3",
        "alpha": 0.94, "font_size": 38, "bold": True, "border_width": 2,
    },
    "alert_red": {
        "label": "警示红",
        "bg": "#b91c1c", "color": "#ffffff", "border_color": "#fecaca",
        "alpha": 0.96, "font_size": 40, "bold": True, "border_width": 2,
    },
    "mint_green": {
        "label": "薄荷清新",
        "bg": "#0f2e25", "color": "#6ef7b8", "border_color": "#34d399",
        "alpha": 0.94, "font_size": 36, "bold": True, "border_width": 2,
    },
    "sunset_orange": {
        "label": "落日暖橙",
        "bg": "#331a0c", "color": "#ffcb6b", "border_color": "#fb923c",
        "alpha": 0.94, "font_size": 38, "bold": True, "border_width": 2,
    },
    "violet_dream": {
        "label": "赛博紫",
        "bg": "#1b1035", "color": "#d8b4fe", "border_color": "#a855f7",
        "alpha": 0.94, "font_size": 38, "bold": True, "border_width": 2,
    },
}

OVERLAY_POS = ("top", "middle", "bottom")
POPUP_POS = ("top-right", "bottom-right", "top-left", "bottom-left",
             "top-center", "bottom-center", "center")

_NAMED_COLORS = {
    "黑色": "#000000", "白色": "#ffffff", "红色": "#ff3b30", "橙色": "#ff9500",
    "黄色": "#ffcc00", "绿色": "#34c759", "青色": "#00d2d3", "蓝色": "#007aff",
    "紫色": "#af52de", "粉色": "#ff69b4", "金色": "#d4af6a", "灰色": "#8e8e93",
    "透明": "#000000",
}

_HEX_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")


def normalize_color(value, fallback="#ffffff"):
    """把中文颜色名 / #RGB / #RRGGBB 统一成 #RRGGBB，非法值回退 fallback。"""
    s = str(value or "").strip()
    if not s:
        return fallback
    if s in _NAMED_COLORS:
        s = _NAMED_COLORS[s]
    if _HEX_RE.match(s):
        if len(s) == 4:
            s = "#" + "".join(ch * 2 for ch in s[1:])
        return s.lower()
    return fallback


def _clamp_int(value, lo, hi, default):
    try:
        iv = int(round(float(value)))
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, iv))


def _clamp_float(value, lo, hi, default):
    try:
        fv = float(value)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, fv))


def _bool(value, default):
    if value is None:
        return default
    if isinstance(value, str):
        return value.strip().lower() not in ("0", "false", "off", "no", "")
    return bool(value)


def normalize_notice_params(data, kind="overlay"):
    """清洗并补全横幅或气泡的全部自定义参数。

    kind: 'overlay'（横幅，支持 static/marquee）或 'popup'（气泡）。
    显式传入的字段优先于模板默认值；模板不存在时回退到 dark_gold。
    """
    d = dict(data or {})
    tpl_name = str(d.get("template") or "dark_gold")
    tpl = TEMPLATES.get(tpl_name, TEMPLATES["dark_gold"])
    tpl_key = tpl_name if tpl_name in TEMPLATES else "dark_gold"

    default_fs = int(tpl.get("font_size", 38)) if kind == "overlay" else max(20, min(30, int(round(tpl.get("font_size", 38) * 0.62))))
    default_dur = 20 if kind == "overlay" else 5

    text = str(d.get("text") or "").strip()[:500]
    icon = str(d.get("icon") or "").strip()[:4]
    mode = str(d.get("mode") or ("marquee" if kind == "overlay" else "static")).strip().lower()
    if kind == "popup":
        mode = "static"
        raw_pos = str(d.get("pos") or "top-right").strip()
        pos_alias = {"top": "top-center", "middle": "center", "bottom": "bottom-center"}
        pos = pos_alias.get(raw_pos, raw_pos)
        if pos not in POPUP_POS:
            pos = "top-right"
    else:
        pos = str(d.get("pos") or "top").strip()
        if pos not in OVERLAY_POS:
            pos = "top"

    default_border_w = int(tpl.get("border_width", 2))
    return {
        "kind": kind,
        "template": tpl_key,
        "text": text,
        "icon": icon,
        "mode": mode if mode in ("static", "marquee") else "marquee",
        "pos": pos,
        "color": normalize_color(d.get("color"), tpl["color"]),
        "bg": normalize_color(d.get("bg"), tpl["bg"]),
        "border_color": normalize_color(d.get("border_color"), tpl["border_color"]),
        "border_width": _clamp_int(d.get("border_width"), 0, 8, default_border_w),
        "alpha": round(_clamp_float(d.get("alpha"), 0.25, 1.0, float(tpl.get("alpha", 0.95))), 2),
        "font_size": _clamp_int(d.get("font_size"), 18, 96, default_fs),
        "bold": _bool(d.get("bold"), bool(tpl.get("bold", True))),
        "speed": _clamp_int(d.get("speed"), 1, 30, 6),
        "duration": _clamp_float(d.get("duration"), 0, 3600, default_dur),
        "topmost": _bool(d.get("topmost"), True),
        "click_close": _bool(d.get("click_close"), True),
        "sound": _bool(d.get("sound"), False),
    }


def _char_width(ch, font_size):
    o = ord(ch)
    # 中文/全角/Emoji 按全宽估算，ASCII 按半宽左右估算
    if o >= 0x2E80 or (0x1F000 <= o <= 0x1FAFF):
        return font_size * 1.05
    if ch == " ":
        return font_size * 0.34
    return font_size * 0.58


def wrap_text(text, font_size, max_px, max_lines=8):
    """按像素宽度估算自动折行，保留用户手打的换行符。返回行列表（至少 1 行）。"""
    lines = []
    for para in str(text or "").split("\n"):
        para = para.strip("\r")
        cur = ""
        cur_w = 0.0
        if not para:
            lines.append("")
            continue
        for ch in para:
            cw = _char_width(ch, font_size)
            if cur and cur_w + cw > max_px:
                lines.append(cur)
                cur = ch
                cur_w = cw
            else:
                cur += ch
                cur_w += cw
        if cur:
            lines.append(cur)
    if not lines:
        lines = [""]
    if max_lines and len(lines) > max_lines:
        lines = lines[:max_lines]
        last = lines[-1]
        lines[-1] = (last[:-1] + "…") if len(last) > 1 else "…"
    return lines


def _line_max_width_px(lines, font_size):
    w = 0.0
    for ln in lines:
        lw = sum(_char_width(ch, font_size) for ch in ln)
        w = max(w, lw)
    return int(round(w))


def _pos_xy(pos, w, h, sw, sh, margin):
    if pos == "top-right":
        return sw - w - margin, margin
    if pos == "bottom-right":
        return sw - w - margin, sh - h - margin * 2
    if pos == "top-left":
        return margin, margin
    if pos == "bottom-left":
        return margin, sh - h - margin * 2
    if pos == "top-center":
        return max(margin, (sw - w) // 2), margin
    if pos == "bottom-center":
        return max(margin, (sw - w) // 2), sh - h - margin * 2
    return max(0, (sw - w) // 2), max(0, (sh - h) // 2)   # center


def popup_geometry(text, icon, font_size, pos, sw, sh, border_width=2, stack_index=0):
    """计算角落气泡窗口 (x, y, w, h)，支持 7 个位置与同位置多条气泡自动错开堆叠。

    stack_index: 同位置已存在的气泡数量（0 表示最新/第一条）。
    """
    sw = max(640, int(sw or 1920))
    sh = max(480, int(sh or 1080))
    font_size = int(font_size or 22)
    margin = 26
    max_w = max(260, min(560, sw - margin * 2))
    max_text_w = max_w - 36 - (int(font_size * 1.6) if icon else 0)
    icon_prefix = (str(icon) + " ") if icon else ""
    body = (icon_prefix + str(text or "")) if icon else str(text or "")
    lines = wrap_text(body, font_size, max(140, max_text_w), max_lines=10)
    text_w = min(max_w - 36, _line_max_width_px(lines, font_size) + (int(font_size * 1.2) if icon else 0))
    w = max(240, min(max_w, text_w + 36))
    line_h = int(font_size * 1.45)
    h = max(64, len(lines) * line_h + 32)
    x, y = _pos_xy(pos, w, h, sw, sh, margin)
    gap = 12
    si = max(0, int(stack_index or 0))
    if pos.startswith("bottom"):
        y = max(margin, y - si * (h + gap))
    elif pos in ("top-left", "top-right", "top-center"):
        y = min(sh - h - margin, y + si * (h + gap))
    return int(x), int(max(0, y)), int(w), int(h)


def overlay_geometry(text, font_size, pos, sw, sh, border_width=2, mode="marquee"):
    """计算横幅条窗口 (x, y, w, h)。宽度铺满全屏，高度随字号/行数自适应。"""
    sw = max(640, int(sw or 1920))
    sh = max(480, int(sh or 1080))
    font_size = max(18, int(font_size or 38))
    if mode == "marquee":
        h = max(68, int(font_size * 1.9) + 26)
    else:
        lines = wrap_text(text, font_size, sw - 140, max_lines=8)
        line_h = int(font_size * 1.45)
        h = max(72, len(lines) * line_h + 40)
    h = min(int(sh * 0.65), h)
    if pos == "middle":
        y = max(0, (sh - h) // 2)
    elif pos == "bottom":
        y = max(0, sh - h)
    else:
        y = 0
    return 0, int(y), int(sw), int(h)


def run_self_test():
    p = normalize_notice_params({"text": "测试横幅", "template": "cyber_blue", "mode": "static", "font_size": 200}, "overlay")
    assert p["template"] == "cyber_blue" and p["mode"] == "static" and p["font_size"] == 96
    g1 = popup_geometry("你好世界", "🔔", 24, "top-right", 1920, 1080, stack_index=0)
    g2 = popup_geometry("你好世界", "🔔", 24, "top-right", 1920, 1080, stack_index=1)
    assert g1[1] < g2[1], "同位置堆叠后第二条应向下错开"
    for _pos in OVERLAY_POS:
        for _mode in ("marquee", "static"):
            ox, oy, ow, oh = overlay_geometry("测试文案\n第二行", 30, _pos, 1920, 1080, 2, _mode)
            assert 0 <= ox and 0 <= oy and ow > 0 and oh > 0, (_pos, _mode)
            assert oy + oh <= 1080, (_pos, oy, oh)
    return True
