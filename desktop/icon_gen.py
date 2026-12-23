"""Генерация мультиразмерной иконки Windows .ico на чистом Python stdlib.

Формат: контейнер ICONDIR / ICONDIRENTRY с вложенными 32-битными RGBA PNG
(16x16, 32x32, 48x48), поддерживаемый Windows Vista / 10 / 11 и LoadImageW.
"""

from __future__ import annotations

import math
import os
import struct
import zlib
from pathlib import Path

BRAND_BLUE_RGB: tuple[int, int, int] = (0x25, 0x63, 0xEB)
BRAND_BLUE_DARK_RGB: tuple[int, int, int] = (0x1D, 0x4E, 0xD8)
MARK_WHITE_RGB: tuple[int, int, int] = (0xFF, 0xFF, 0xFF)
DEFAULT_ICON_SIZES: tuple[int, ...] = (16, 32, 48)
APP_ICON_SIZES: tuple[int, ...] = (16, 32, 48, 256)
DEFAULT_ICON_REL_PATH = Path(".state") / "otklik_tray.ico"
APP_ICON_FILENAME = "otklik_app.ico"
APP_USER_MODEL_ID = "OwlBuilds.Otklik.Desktop"


def _png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    """Формирует чанк PNG с длиной (big-endian) и контрольной суммой CRC32."""
    crc = zlib.crc32(chunk_type)
    crc = zlib.crc32(data, crc) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", crc)


def _encode_png_rgba(width: int, height: int, rgba_pixels: bytearray) -> bytes:
    """Кодирует массив пикселей RGBA (без premultiply) в валидный PNG."""
    expected = width * height * 4
    if len(rgba_pixels) != expected:
        raise ValueError(f"Ожидалось {expected} байт RGBA, получено {len(rgba_pixels)}")

    raw = bytearray((width * 4 + 1) * height)
    row_stride = width * 4
    for y in range(height):
        dst_off = y * (row_stride + 1)
        src_off = y * row_stride
        raw[dst_off] = 0  # Фильтр PNG: None
        raw[dst_off + 1 : dst_off + 1 + row_stride] = rgba_pixels[src_off : src_off + row_stride]

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    idat = zlib.compress(bytes(raw), level=9)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", idat)
        + _png_chunk(b"IEND", b"")
    )


def _dist_to_segment(
    px: float,
    py: float,
    ax: float,
    ay: float,
    bx: float,
    by: float,
) -> float:
    """Евклидово расстояние от точки (px, py) до отрезка AB."""
    vx = bx - ax
    vy = by - ay
    denom = vx * vx + vy * vy
    if denom <= 1e-12:
        return math.hypot(px - ax, py - ay)
    t = ((px - ax) * vx + (py - ay) * vy) / denom
    if t < 0.0:
        t = 0.0
    elif t > 1.0:
        t = 1.0
    return math.hypot(px - (ax + t * vx), py - (ay + t * vy))


def _rounded_rect_sdf(px: float, py: float, size: float, margin: float, radius: float) -> float:
    """Знаковое расстояние до скруглённого квадрата (<= 0 внутри фигуры)."""
    cx = size * 0.5
    cy = size * 0.5
    half = size * 0.5 - margin - radius
    dx = abs(px - cx) - half
    dy = abs(py - cy) - half
    outside = math.hypot(max(dx, 0.0), max(dy, 0.0))
    inside = min(max(dx, dy), 0.0)
    return outside + inside - radius


def _render_frame_rgba(
    size: int,
    *,
    bg_rgb: tuple[int, int, int] = BRAND_BLUE_RGB,
    bg_bottom_rgb: tuple[int, int, int] = BRAND_BLUE_DARK_RGB,
    fg_rgb: tuple[int, int, int] = MARK_WHITE_RGB,
) -> bytearray:
    """Рендерит один квадратный RGBA-кадр с суперсэмплингом и быстрым отсечением границ."""
    # Галочка-импульс: короткий вход, резкий нижний узел и подъём вверх
    segments = (
        ((0.20, 0.53), (0.31, 0.53)),
        ((0.31, 0.53), (0.44, 0.69)),
        ((0.44, 0.69), (0.76, 0.30)),
        ((0.76, 0.30), (0.83, 0.30)),
    )
    fsize = float(size)
    px_segments = tuple(
        (ax * fsize, ay * fsize, bx * fsize, by * fsize)
        for (ax, ay), (bx, by) in segments
    )
    margin = size * 0.04
    radius = size * 0.24
    # Чуть толще на 16x16 для сохранения чёткости линии
    stroke_half = size * (0.068 if size <= 16 else 0.056)
    pad = stroke_half + 1.5
    seg_min_x = min(min(ax, bx) for ax, _ay, bx, _by in px_segments) - pad
    seg_max_x = max(max(ax, bx) for ax, _ay, bx, _by in px_segments) + pad
    seg_min_y = min(min(ay, by) for _ax, ay, _bx, by in px_segments) - pad
    seg_max_y = max(max(ay, by) for _ax, ay, _bx, by in px_segments) + pad

    supersample = 4 if size <= 64 else 2
    inv_ss = 1.0 / supersample
    inv_samples = 1.0 / (supersample * supersample)

    pixels = bytearray(size * size * 4)
    for y in range(size):
        grad_t = y / max(1, size - 1)
        bg_r = bg_rgb[0] + (bg_bottom_rgb[0] - bg_rgb[0]) * grad_t
        bg_g = bg_rgb[1] + (bg_bottom_rgb[1] - bg_rgb[1]) * grad_t
        bg_b = bg_rgb[2] + (bg_bottom_rgb[2] - bg_rgb[2]) * grad_t
        bg_r_i = max(0, min(255, int(round(bg_r))))
        bg_g_i = max(0, min(255, int(round(bg_g))))
        bg_b_i = max(0, min(255, int(round(bg_b))))
        cy_px = y + 0.5
        in_mark_y = seg_min_y <= cy_px <= seg_max_y

        for x in range(size):
            idx = (y * size + x) * 4
            cx_px = x + 0.5
            center_sdf = _rounded_rect_sdf(cx_px, cy_px, fsize, margin, radius)
            if center_sdf > 1.5:
                continue
            if center_sdf < -1.5 and (not in_mark_y or cx_px < seg_min_x or cx_px > seg_max_x):
                pixels[idx] = bg_r_i
                pixels[idx + 1] = bg_g_i
                pixels[idx + 2] = bg_b_i
                pixels[idx + 3] = 255
                continue

            cov_bg = 0.0
            cov_fg = 0.0
            check_mark = in_mark_y and seg_min_x <= cx_px <= seg_max_x
            for sy in range(supersample):
                py = y + (sy + 0.5) * inv_ss
                for sx in range(supersample):
                    px = x + (sx + 0.5) * inv_ss
                    if _rounded_rect_sdf(px, py, fsize, margin, radius) <= 0.0:
                        cov_bg += 1.0
                        if check_mark:
                            min_d = min(
                                _dist_to_segment(px, py, ax, ay, bx, by)
                                for ax, ay, bx, by in px_segments
                            )
                            if min_d <= stroke_half:
                                cov_fg += 1.0

            alpha = cov_bg * inv_samples
            if alpha <= 0.0:
                continue

            fg_ratio = cov_fg / max(cov_bg, 1e-9)
            r = int(round(bg_r * (1.0 - fg_ratio) + fg_rgb[0] * fg_ratio))
            g = int(round(bg_g * (1.0 - fg_ratio) + fg_rgb[1] * fg_ratio))
            b = int(round(bg_b * (1.0 - fg_ratio) + fg_rgb[2] * fg_ratio))
            a = int(round(alpha * 255.0))
            pixels[idx] = max(0, min(255, r))
            pixels[idx + 1] = max(0, min(255, g))
            pixels[idx + 2] = max(0, min(255, b))
            pixels[idx + 3] = max(0, min(255, a))

    return pixels


def build_ico_bytes(sizes: tuple[int, ...] = DEFAULT_ICON_SIZES) -> bytes:
    """Собирает бинарный контейнер .ico с вложенными PNG-кадрами."""
    if not sizes:
        raise ValueError("Список размеров иконки не должен быть пустым")
    for sz in sizes:
        if not (1 <= sz <= 256):
            raise ValueError(f"Недопустимый размер иконки: {sz}")

    png_frames: list[tuple[int, bytes]] = []
    for sz in sizes:
        rgba = _render_frame_rgba(sz)
        png_frames.append((sz, _encode_png_rgba(sz, sz, rgba)))

    header = struct.pack("<HHH", 0, 1, len(png_frames))
    entries = bytearray()
    payload = bytearray()
    offset = 6 + 16 * len(png_frames)

    for sz, png_data in png_frames:
        dim = 0 if sz >= 256 else sz
        entries.extend(
            struct.pack(
                "<BBBBHHII",
                dim,
                dim,
                0,
                0,
                1,
                32,
                len(png_data),
                offset,
            )
        )
        payload.extend(png_data)
        offset += len(png_data)

    return header + bytes(entries) + bytes(payload)


def generate_otklik_icon(
    target_path: Path | None = None,
    *,
    base_dir: Path | None = None,
    sizes: tuple[int, ...] = DEFAULT_ICON_SIZES,
    force: bool = False,
) -> Path:
    """Генерирует и атомарно сохраняет мультиразмерный файл .ico.

    Если ``target_path`` не задан, используется ``<base_dir>/.state/otklik_tray.ico``.
    """
    if target_path is not None:
        out_path = Path(target_path)
    elif base_dir is not None:
        out_path = Path(base_dir) / DEFAULT_ICON_REL_PATH
    else:
        out_path = Path(__file__).resolve().parent.parent / DEFAULT_ICON_REL_PATH

    if not force and out_path.exists():
        try:
            if out_path.stat().st_size > 22:
                return out_path
        except OSError:
            pass

    ico_bytes = build_ico_bytes(sizes=sizes)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = out_path.with_name(f".{out_path.name}.{os.getpid()}.tmp")
    try:
        tmp_path.write_bytes(ico_bytes)
        os.replace(tmp_path, out_path)
    except Exception:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        raise
    return out_path


def _is_valid_cached_ico(ico_path: Path, min_frames: int) -> bool:
    """Проверяет заголовок ICO и минимальное количество вложенных кадров."""
    try:
        if not ico_path.is_file() or ico_path.stat().st_size <= 100:
            return False
        with ico_path.open("rb") as fh:
            hdr = fh.read(6)
        if len(hdr) != 6:
            return False
        reserved, icon_type, count = struct.unpack("<HHH", hdr)
        return reserved == 0 and icon_type == 1 and count >= min_frames
    except OSError:
        return False


def ensure_app_ico_file(target_dir: Path | None = None, *, force: bool = False) -> Path:
    """Создаёт и кэширует мультиразмерный Windows .ico (16, 32, 48, 256)."""
    if target_dir is None:
        out_path = Path(__file__).resolve().parent.parent / ".state" / APP_ICON_FILENAME
    else:
        cand = Path(target_dir)
        out_path = cand if cand.suffix.lower() == ".ico" else cand / APP_ICON_FILENAME

    if not force and _is_valid_cached_ico(out_path, len(APP_ICON_SIZES)):
        return out_path

    return generate_otklik_icon(target_path=out_path, sizes=APP_ICON_SIZES, force=True)


def set_windows_app_user_model_id(
    app_id: str = APP_USER_MODEL_ID,
    *,
    platform_name: str | None = None,
) -> bool:
    """Регистрирует AppUserModelID процесса на Windows для корректной иконки на панели задач."""
    import sys

    eff_platform = platform_name if platform_name is not None else sys.platform
    if eff_platform != "win32":
        return False
    try:
        import ctypes

        hr = int(ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(str(app_id)))
        return hr == 0
    except Exception:
        return False
