#!/usr/bin/env python3
"""Offline fixed-script renderer for `perforated-street-stamp` (f095 · 齿边双色街景邮票).

Generates a single 720x1280 (9:16) PNG:
  - Full-bleed EXIF-transposed cover-cropped street photo as untouched color base.
  - Central vertical postage stamp cut from the EXACT aligned coordinates:
    * Warm cream paper border (#d7cdb6) with supersampled evenly spaced semicircular
      perforations punched around all 4 edges with matched corner phase.
    * Soft drop shadow strictly outside the paper silhouette (never dirtying the
      clear punch holes — hole interiors preserve exact original background photo pixels).
    * Inner duotone risograph/halftone artwork mapped via 0.24R+0.62G+0.14B luminance,
      adaptive 58th-percentile threshold clamped to [74, 185], two-scale local contrast
      (radii 26 & 4 via integral image), and deterministic seeded grain (91846) mapping
      shadows to deep forest green (#1c462c) and highlights to acid yellow-green (#dae156).
    * Crisp top-left and top-right uppercase location labels inside the stamp header.
"""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import sys
from typing import Any

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

try:
    import cv2  # type: ignore
except ImportError:
    cv2 = None

SKILL_ROOT = Path(__file__).resolve().parent.parent
FONTS_DIR = SKILL_ROOT / "assets" / "fonts"


def emit_json(payload: dict[str, Any], exit_code: int) -> int:
    print(json.dumps(payload, ensure_ascii=False))
    return exit_code


def fail(code: str, message: str, remedy: str, details: dict[str, Any] | None = None) -> int:
    return emit_json(
        {
            "status": "failed",
            "error": {
                "code": code,
                "message": message,
                "remedy": remedy,
                "details": details or {},
            },
        },
        1,
    )


def parse_hex_color(value: str, fallback: tuple[int, int, int]) -> tuple[int, int, int]:
    if not isinstance(value, str):
        return fallback
    s = value.strip().lstrip("#")
    if len(s) == 3:
        s = "".join(c * 2 for c in s)
    if len(s) != 6:
        return fallback
    try:
        return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))
    except ValueError:
        return fallback


def contains_cjk(text: str) -> bool:
    for ch in text:
        cp = ord(ch)
        if (
            0x4E00 <= cp <= 0x9FFF
            or 0x3400 <= cp <= 0x4DBF
            or 0x3000 <= cp <= 0x303F
            or 0xFF00 <= cp <= 0xFFEF
        ):
            return True
    return False


def load_font(text: str, size: int) -> tuple[ImageFont.FreeTypeFont, bool]:
    if contains_cjk(text):
        candidates = [
            FONTS_DIR / "NotoSansSC-Bold.ttf",
            FONTS_DIR / "Inter-ExtraBold.ttf",
            FONTS_DIR / "JetBrainsMono-Bold.ttf",
        ]
    else:
        candidates = [
            FONTS_DIR / "JetBrainsMono-Bold.ttf",
            FONTS_DIR / "Inter-ExtraBold.ttf",
            FONTS_DIR / "NotoSansSC-Bold.ttf",
        ]
    for path in candidates:
        if path.is_file():
            try:
                return ImageFont.truetype(str(path), max(8, int(size))), True
            except OSError:
                continue
    return ImageFont.load_default(), False


def cover_crop(img: Image.Image, target_w: int, target_h: int, focus: tuple[float, float]) -> Image.Image:
    src_w, src_h = img.size
    fx = float(np.clip(focus[0], 0.0, 1.0))
    fy = float(np.clip(focus[1], 0.0, 1.0))
    scale = max(target_w / src_w, target_h / src_h)
    crop_w = min(src_w, int(round(target_w / scale)))
    crop_h = min(src_h, int(round(target_h / scale)))
    x0 = int(round(np.clip(fx * src_w - crop_w / 2.0, 0.0, max(0.0, src_w - crop_w))))
    y0 = int(round(np.clip(fy * src_h - crop_h / 2.0, 0.0, max(0.0, src_h - crop_h))))
    return img.crop((x0, y0, x0 + crop_w, y0 + crop_h)).resize((target_w, target_h), Image.Resampling.LANCZOS)


def box_mean_integral(arr: np.ndarray, radius: int) -> np.ndarray:
    """Exact fast O(H*W) box filter using 2D integral image with edge padding."""
    r = max(1, int(radius))
    h, w = arr.shape
    padded = np.pad(arr.astype(np.float64), ((r, r), (r, r)), mode="edge")
    integ = np.zeros((padded.shape[0] + 1, padded.shape[1] + 1), dtype=np.float64)
    integ[1:, 1:] = np.cumsum(np.cumsum(padded, axis=0), axis=1)
    win = 2 * r + 1
    sums = (
        integ[win : win + h, win : win + w]
        - integ[0:h, win : win + w]
        - integ[win : win + h, 0:w]
        + integ[0:h, 0:w]
    )
    return (sums / float(win * win)).astype(np.float32)


def make_duotone_risograph(
    crop_rgb: np.ndarray,
    dark_ink: tuple[int, int, int],
    light_ink: tuple[int, int, int],
    grain_seed: int = 91846,
    threshold_pct: float = 58.0,
    scale_factor: float = 1.0,
) -> np.ndarray:
    """Map street photo slice to crisp 2-color risograph duotone with local contrast & grain."""
    rf = crop_rgb[:, :, 0].astype(np.float32)
    gf = crop_rgb[:, :, 1].astype(np.float32)
    bf = crop_rgb[:, :, 2].astype(np.float32)

    # Exact spec luminance weights
    luma = 0.24 * rf + 0.62 * gf + 0.14 * bf
    base_thr = float(np.clip(np.percentile(luma, threshold_pct), 74.0, 185.0))

    r_wide = max(4, int(round(26 * scale_factor)))
    r_fine = max(2, int(round(4 * scale_factor)))
    mean_wide = box_mean_integral(luma, r_wide)
    mean_fine = box_mean_integral(luma, r_fine)

    # Local contrast enhancement: remove slow lighting drift, accentuate sharp micro-structures
    adjusted = (
        luma
        - 0.42 * (mean_wide - base_thr)
        + 0.34 * (luma - mean_fine)
    )

    # Deterministic seeded risograph fine + medium print stipple grain
    h, w = luma.shape
    rng = np.random.default_rng(grain_seed)
    fine_noise = rng.normal(0.0, 1.0, size=(h, w)).astype(np.float32)
    # Slight 2x2 print-dot texture blended with crisp pixel grain
    ch, cw = max(2, h // 2), max(2, w // 2)
    coarse_small = rng.normal(0.0, 1.0, size=(ch, cw)).astype(np.float32)
    coarse_img = Image.fromarray(
        np.clip((coarse_small * 0.25 + 0.5) * 255.0, 0, 255).astype(np.uint8), mode="L"
    ).resize((w, h), Image.Resampling.BILINEAR)
    coarse_noise = (np.asarray(coarse_img, dtype=np.float32) / 255.0 - 0.5) * 4.0

    grain = fine_noise * 17.5 + coarse_noise * 8.5
    diff = adjusted + grain - base_thr

    # Crisp high-contrast ink split with very subtle anti-aliased edge band
    blend = np.clip((diff + 5.5) / 11.0, 0.0, 1.0)
    # S-curve to keep riso dots punchy and crisp
    blend = blend * blend * (3.0 - 2.0 * blend)

    dk = np.array(dark_ink, dtype=np.float32)
    lt = np.array(light_ink, dtype=np.float32)
    out = dk[None, None, :] * (1.0 - blend[:, :, None]) + lt[None, None, :] * blend[:, :, None]
    return np.clip(out, 0.0, 255.0).astype(np.uint8)


def build_perforated_stamp_masks(
    w: int,
    h: int,
    sx: int,
    sy: int,
    sw: int,
    sh: int,
    pitch: float,
    hole_radius: float,
    ss: int = 4,
) -> tuple[Image.Image, np.ndarray, list[tuple[float, float]]]:
    """Build supersampled perforated stamp alpha mask and exact hole-interior mask."""
    # Choose exact integer perforation counts so corners have identical symmetric phase
    nx = max(6, int(round(sw / max(8.0, pitch))))
    ny = max(8, int(round(sh / max(8.0, pitch))))
    px_step = sw / float(nx)
    py_step = sh / float(ny)

    holes: list[tuple[float, float]] = []
    # Top & bottom edges: offset by 0.5 * step so all 4 corners have crisp square teeth
    for i in range(nx):
        hx = sx + (i + 0.5) * px_step
        holes.append((hx, float(sy)))
        holes.append((hx, float(sy + sh)))
    for j in range(ny):
        hy = sy + (j + 0.5) * py_step
        holes.append((float(sx), hy))
        holes.append((float(sx + sw), hy))

    # Supersampled 4x mask for razor-sharp anti-aliased scalloped paper edges
    mask_hi = Image.new("L", (w * ss, h * ss), 0)
    md = ImageDraw.Draw(mask_hi)
    md.rectangle([sx * ss, sy * ss, (sx + sw) * ss, (sy + sh) * ss], fill=255)
    rr = hole_radius * ss
    for hx, hy in holes:
        md.ellipse([hx * ss - rr, hy * ss - rr, hx * ss + rr, hy * ss + rr], fill=0)
    stamp_alpha = mask_hi.resize((w, h), Image.Resampling.LANCZOS)

    # Compute exact hole interior boolean mask at 1x resolution so drop shadow NEVER enters holes
    hole_mask_img = Image.new("L", (w, h), 0)
    hd = ImageDraw.Draw(hole_mask_img)
    hr_guard = hole_radius + 1.2
    for hx, hy in holes:
        hd.ellipse([hx - hr_guard, hy - hr_guard, hx + hr_guard, hy + hr_guard], fill=255)
    hole_interior = np.asarray(hole_mask_img, dtype=np.uint8) > 0
    return stamp_alpha, hole_interior, holes


def resolve_stamp_rect(cfg: dict[str, Any], w: int, h: int) -> tuple[int, int, int, int]:
    raw = cfg.get("stamp_rect", cfg.get("stampRect"))
    if isinstance(raw, (list, tuple)) and len(raw) == 4:
        vals = [float(v) for v in raw]
        if all(0.0 <= v <= 1.0 for v in vals):
            sx = int(round(vals[0] * w))
            sy = int(round(vals[1] * h))
            sw = int(round(vals[2] * w))
            sh = int(round(vals[3] * h))
        else:
            sx = int(round(vals[0] * (w / 720.0)))
            sy = int(round(vals[1] * (h / 1280.0)))
            sw = int(round(vals[2] * (w / 720.0)))
            sh = int(round(vals[3] * (h / 1280.0)))
    else:
        sx = int(round(168 * (w / 720.0)))
        sy = int(round(279 * (h / 1280.0)))
        sw = int(round(382 * (w / 720.0)))
        sh = int(round(648 * (h / 1280.0)))

    sw = max(int(w * 0.28), min(int(w * 0.86), sw))
    sh = max(int(h * 0.25), min(int(h * 0.86), sh))
    sx = max(int(w * 0.04), min(w - sw - int(w * 0.04), sx))
    sy = max(int(h * 0.04), min(h - sh - int(h * 0.04), sy))
    return sx, sy, sw, sh


def load_config(args: argparse.Namespace) -> dict[str, Any]:
    if args.config_json:
        return json.loads(args.config_json)
    if args.config:
        if args.config == "-":
            return json.load(sys.stdin)
        return json.loads(Path(args.config).read_text(encoding="utf-8"))
    return {}


def main() -> int:
    parser = argparse.ArgumentParser(description="Render perforated-street-stamp (f095) PNG.")
    parser.add_argument("--out", required=True, help="Output directory path (relative to workspace).")
    parser.add_argument("--config-json", default="", help="Inline JSON configuration string.")
    parser.add_argument("--config", default="", help="Path to JSON config file or '-' for stdin.")
    args = parser.parse_args()

    try:
        cfg = load_config(args)
    except Exception as exc:
        return fail("INVALID_CONFIG_JSON", f"Failed to parse JSON config: {exc}", "Pass valid JSON via --config-json.")

    if not isinstance(cfg, dict):
        return fail("INVALID_CONFIG_TYPE", "Configuration root must be a JSON object.", "Pass a JSON object.")

    photo_raw = ""
    if isinstance(cfg.get("photos"), list) and cfg["photos"]:
        photo_raw = str(cfg["photos"][0]).strip()
    elif isinstance(cfg.get("photo"), str):
        photo_raw = cfg["photo"].strip()
    if not photo_raw:
        return fail("MISSING_PHOTO", "Input street photo path is required.", "Pass `photos: [\"path/to/street.jpg\"]`.")

    cwd = Path.cwd()
    photo_path = Path(photo_raw)
    if not photo_path.is_absolute():
        photo_path = cwd / photo_path
    if not photo_path.is_file():
        return fail(
            "PHOTO_NOT_FOUND",
            f"Photo file does not exist: {photo_raw}",
            "Upload the photo into the workspace and pass its real relative path.",
            {"path": photo_raw},
        )

    try:
        src_img = ImageOps.exif_transpose(Image.open(photo_path)).convert("RGB")
    except Exception as exc:
        return fail("PHOTO_DECODE_ERROR", f"Cannot decode input image: {exc}", "Provide a valid JPEG/PNG/WebP image.")

    w = max(360, min(2160, int(cfg.get("width", 720))))
    h = max(640, min(3840, int(cfg.get("height", 1280))))
    scale_f = w / 720.0

    raw_focus = cfg.get("focus", [0.50, 0.50])
    focus = (0.50, 0.50)
    if isinstance(raw_focus, (list, tuple)) and len(raw_focus) >= 2:
        if isinstance(raw_focus[0], (list, tuple)) and len(raw_focus[0]) >= 2:
            focus = (float(raw_focus[0][0]), float(raw_focus[0][1]))
        else:
            focus = (float(raw_focus[0]), float(raw_focus[1]))

    # 1. Base color photo rendered ONCE; stamp inner artwork slices directly from this exact array
    base_img = cover_crop(src_img, w, h, focus)
    base_rgb = np.asarray(base_img, dtype=np.uint8)

    # 2. Stamp geometry & colors
    sx, sy, sw, sh = resolve_stamp_rect(cfg, w, h)
    ink_cfg = cfg.get("ink", cfg.get("palette", {}))
    if not isinstance(ink_cfg, dict):
        ink_cfg = {}
    dark_ink = parse_hex_color(
        str(cfg.get("dark_ink", ink_cfg.get("dark", "#1c462c"))), (28, 70, 44)
    )
    light_ink = parse_hex_color(
        str(cfg.get("light_ink", ink_cfg.get("light", "#dae156"))), (218, 225, 86)
    )
    paper_color = parse_hex_color(
        str(cfg.get("paper", ink_cfg.get("paper", "#d7cdb6"))), (215, 205, 182)
    )

    pitch = float(cfg.get("pitch", 18.5)) * scale_f
    hole_radius = float(cfg.get("hole_radius", cfg.get("holeRadius", 5.5))) * scale_f
    grain_seed = int(cfg.get("grain_seed", cfg.get("grainSeed", cfg.get("seed", 91846))))
    thr_pct = float(np.clip(float(cfg.get("threshold_percentile", 58.0)), 30.0, 85.0))

    raw_text = cfg.get("text", ["BERLIN", "FRIEDRICHSHAIN"])
    if isinstance(raw_text, str):
        labels = [raw_text.strip() or "BERLIN", ""]
    elif isinstance(raw_text, list):
        labels = [str(t).strip() for t in raw_text[:2]]
        while len(labels) < 2:
            labels.append("")
    else:
        labels = ["BERLIN", "FRIEDRICHSHAIN"]
    # Uppercase Latin labels cleanly like archival stamp typography
    labels = [lbl.upper() if not contains_cjk(lbl) else lbl for lbl in labels]

    # 3. Build supersampled perforated stamp silhouette
    stamp_alpha, hole_interior, _ = build_perforated_stamp_masks(
        w, h, sx, sy, sw, sh, pitch=pitch, hole_radius=hole_radius, ss=4
    )

    # 4. Subtle external drop shadow strictly outside the paper silhouette & NEVER inside punch holes
    canvas = base_img.convert("RGBA")
    shadow_alpha = stamp_alpha.filter(ImageFilter.GaussianBlur(radius=max(3.0, 7.5 * scale_f)))
    sh_np = np.asarray(shadow_alpha, dtype=np.float32) / 255.0
    # Shift shadow slightly down-right for tactile paper elevation
    dx_sh = max(1, int(round(3.0 * scale_f)))
    dy_sh = max(2, int(round(6.0 * scale_f)))
    shifted_sh = np.zeros_like(sh_np)
    shifted_sh[dy_sh:, dx_sh:] = sh_np[: h - dy_sh, : w - dx_sh]
    # Zero shadow inside stamp paper AND strictly zero inside all punch holes so holes stay 100% original photo!
    stamp_a_np = np.asarray(stamp_alpha, dtype=np.float32) / 255.0
    outside_only = np.clip(1.0 - stamp_a_np, 0.0, 1.0)
    shifted_sh *= outside_only
    shifted_sh[hole_interior] = 0.0
    # Keep shadow cleanly bounded within 22px of stamp box so far background stays untouched
    bound_mask = np.zeros((h, w), dtype=np.float32)
    m_pad = int(round(20 * scale_f))
    bound_mask[max(0, sy - m_pad) : min(h, sy + sh + m_pad), max(0, sx - m_pad) : min(w, sx + sw + m_pad)] = 1.0
    shifted_sh *= bound_mask

    shadow_rgba = np.zeros((h, w, 4), dtype=np.uint8)
    shadow_rgba[:, :, 0] = 14
    shadow_rgba[:, :, 1] = 18
    shadow_rgba[:, :, 2] = 16
    shadow_rgba[:, :, 3] = np.clip(shifted_sh * 88.0, 0.0, 255.0).astype(np.uint8)
    canvas.alpha_composite(Image.fromarray(shadow_rgba, mode="RGBA"), dest=(0, 0))

    # 5. Build cream paper body with subtle organic fiber grain
    rng_paper = np.random.default_rng(grain_seed + 13)
    paper_arr = np.empty((sh, sw, 3), dtype=np.float32)
    paper_arr[:, :, 0] = paper_color[0]
    paper_arr[:, :, 1] = paper_color[1]
    paper_arr[:, :, 2] = paper_color[2]
    paper_arr += rng_paper.normal(0.0, 3.2, size=(sh, sw, 3)).astype(np.float32)
    paper_patch = np.clip(paper_arr, 0.0, 255.0).astype(np.uint8)

    stamp_layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    stamp_layer.paste(Image.fromarray(paper_patch, mode="RGB").convert("RGBA"), (sx, sy))

    # 6. Inner aligned duotone risograph artwork
    border_x = max(12, int(round(sw * 0.052)))
    border_y = max(12, int(round(sw * 0.052)))
    ix0 = sx + border_x
    iy0 = sy + border_y
    ix1 = sx + sw - border_x
    iy1 = sy + sh - border_y

    # Top dark-ink header band inside the inner frame for crisp top-left / top-right location labels
    header_h = max(16, int(round(20 * scale_f)))
    crop_slice = base_rgb[iy0:iy1, ix0:ix1]
    duo_rgb = make_duotone_risograph(
        crop_slice,
        dark_ink=dark_ink,
        light_ink=light_ink,
        grain_seed=grain_seed,
        threshold_pct=thr_pct,
        scale_factor=scale_f,
    )

    # Blend slim dark header backing at very top of inner artwork so labels are razor-crisp like f095
    duo_img = Image.fromarray(duo_rgb, mode="RGB").convert("RGBA")
    header_overlay = Image.new("RGBA", duo_img.size, (0, 0, 0, 0))
    hd = ImageDraw.Draw(header_overlay)
    hd.rectangle([0, 0, duo_img.size[0], header_h], fill=(*dark_ink, 238))
    # Tiny crisp 1px inner border rule framing the duotone print
    hd.rectangle([0, 0, duo_img.size[0] - 1, duo_img.size[1] - 1], outline=(*dark_ink, 200), width=max(1, int(round(scale_f))))
    duo_img = Image.alpha_composite(duo_img, header_overlay)

    # 7. Crisp top-left and top-right location labels inside the stamp header
    glyph_ok = True
    inner_w = ix1 - ix0
    pad_lbl = max(6, int(round(8 * scale_f)))
    label_fs = max(10, int(round(12.5 * scale_f)))

    # Auto-shrink font size slightly if combined label widths exceed 86% of inner width
    def measure_labels(fs: int) -> tuple[int, int, ImageFont.FreeTypeFont, ImageFont.FreeTypeFont, bool]:
        f_l, ok_l = load_font(labels[0] or "A", fs)
        f_r, ok_r = load_font(labels[1] or "A", fs)
        d_tmp = ImageDraw.Draw(duo_img)
        wl = (d_tmp.textbbox((0, 0), labels[0], font=f_l)[2] - d_tmp.textbbox((0, 0), labels[0], font=f_l)[0]) if labels[0] else 0
        wr = (d_tmp.textbbox((0, 0), labels[1], font=f_r)[2] - d_tmp.textbbox((0, 0), labels[1], font=f_r)[0]) if labels[1] else 0
        return wl, wr, f_l, f_r, (ok_l and ok_r)

    wl, wr, f_l, f_r, ok_f = measure_labels(label_fs)
    while label_fs > 8 and (wl + wr + pad_lbl * 3) > inner_w * 0.92:
        label_fs -= 1
        wl, wr, f_l, f_r, ok_f = measure_labels(label_fs)
    glyph_ok = glyph_ok and ok_f

    dd_lbl = ImageDraw.Draw(duo_img)
    lbl_color = (*light_ink, 248)
    if labels[0]:
        bb = dd_lbl.textbbox((0, 0), labels[0], font=f_l)
        th = bb[3] - bb[1]
        ty = int(round((header_h - th) / 2.0 - bb[1]))
        dd_lbl.text((pad_lbl - bb[0], ty), labels[0], font=f_l, fill=lbl_color)
    if labels[1]:
        bb = dd_lbl.textbbox((0, 0), labels[1], font=f_r)
        tw = bb[2] - bb[0]
        th = bb[3] - bb[1]
        ty = int(round((header_h - th) / 2.0 - bb[1]))
        tx = int(round(inner_w - pad_lbl - tw - bb[0]))
        dd_lbl.text((tx, ty), labels[1], font=f_r, fill=lbl_color)

    stamp_layer.paste(duo_img, (ix0, iy0))
    # Apply crisp supersampled perforated mask to entire stamp layer
    stamp_layer.putalpha(stamp_alpha)
    canvas.alpha_composite(stamp_layer, dest=(0, 0))

    # Strict pixel integrity guarantee inside every punch-hole center: exact base_rgb
    out_rgb = np.asarray(canvas.convert("RGB"), dtype=np.uint8).copy()
    strict_holes = (np.asarray(stamp_alpha, dtype=np.uint8) == 0) & hole_interior
    out_rgb[strict_holes] = base_rgb[strict_holes]

    # 8. Save single final PNG
    out_dir = Path(args.out)
    if not out_dir.is_absolute():
        out_dir = cwd / out_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    out_name = str(cfg.get("output_name", "perforated_street_stamp.png")).strip() or "perforated_street_stamp.png"
    if not out_name.lower().endswith(".png"):
        out_name += ".png"
    out_path = out_dir / out_name
    Image.fromarray(out_rgb, mode="RGB").save(out_path, format="PNG", optimize=True)

    try:
        rel_out = out_path.resolve().relative_to(cwd.resolve()).as_posix()
    except ValueError:
        rel_out = out_path.as_posix()

    return emit_json(
        {
            "status": "success",
            "artifact": {
                "relative_path": rel_out,
                "format": "png",
                "width": w,
                "height": h,
            },
            "checks": {
                "glyph_coverage": "ok" if glyph_ok else "fallback",
                "external_network_urls": 0,
            },
            "visual_review": "not_performed",
        },
        0,
    )


if __name__ == "__main__":
    sys.exit(main())
