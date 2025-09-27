#!/usr/bin/env python3
"""Split the wide second-page images into single-page crops.

Usage:
    python crop_second_pages.py VDT --glob '*_0002*_pub.jpg'
"""
from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

try:
    from PIL import Image
    from PIL import ImageFilter
except ImportError:  # pragma: no cover - we fall back to ImageMagick when Pillow is absent
    Image = None
    ImageFilter = None

MAGICK_BINARY = shutil.which("magick")
IDENTIFY_BINARY = shutil.which("identify")
CONVERT_BINARY = shutil.which("convert") if not MAGICK_BINARY else None


def _identify_size(path: Path) -> tuple[int, int]:
    if MAGICK_BINARY:
        cmd = [MAGICK_BINARY, "identify", "-format", "%w %h", str(path)]
    elif IDENTIFY_BINARY:
        cmd = [IDENTIFY_BINARY, "-format", "%w %h", str(path)]
    else:
        raise RuntimeError(
            "ImageMagick 'identify' command not found. Install Pillow or ImageMagick to proceed."
        )

    result = subprocess.run(cmd, capture_output=True, text=True, check=True)
    width_str, height_str = result.stdout.strip().split()
    return int(width_str), int(height_str)


def _run_magick_crop(src: Path, geometry: str, out_path: Path) -> None:
    if MAGICK_BINARY:
        cmd = [MAGICK_BINARY, str(src), "-crop", geometry, "+repage", str(out_path)]
    elif CONVERT_BINARY:
        cmd = [CONVERT_BINARY, str(src), "-crop", geometry, "+repage", str(out_path)]
    else:
        raise RuntimeError(
            "ImageMagick 'convert' command not found. Install Pillow or ImageMagick to proceed."
        )

    subprocess.run(cmd, check=True)


def _split_geometry(width: int, height: int, overlap: int, split_x: int) -> tuple[str, str]:
    split_x = max(1, min(width - 1, split_x))
    left_width = min(split_x + overlap, width)
    right_x = max(split_x - overlap, 0)
    right_width = width - right_x
    left_geometry = f"{left_width}x{height}+0+0"
    right_geometry = f"{right_width}x{height}+{right_x}+0"
    return left_geometry, right_geometry


def _column_density(values: bytes, width: int) -> list[float]:
    scores = [0.0] * width
    for idx, value in enumerate(values):
        scores[idx % width] += 255 - value
    return scores


def _smooth_scores(scores: list[float], window: int) -> list[float]:
    if window <= 1:
        return scores
    result: list[float] = []
    radius = window // 2
    length = len(scores)
    for idx in range(length):
        start = max(0, idx - radius)
        end = min(length, idx + radius + 1)
        segment = scores[start:end]
        result.append(sum(segment) / len(segment))
    return result


def _find_gutter_column(
    img: Image.Image,
    search_margin: float,
    analysis_width: int,
    smooth_window: int,
    blur_radius: float,
) -> int:
    width, height = img.size
    margin = int(width * search_margin)
    if margin * 2 >= width:
        margin = width // 4

    grayscale = img.convert("L")
    if blur_radius > 0 and ImageFilter is not None:
        grayscale = grayscale.filter(ImageFilter.GaussianBlur(blur_radius))

    scaled_width = min(width, max(32, analysis_width))
    scaled_height = max(1, int(height * (scaled_width / width)))
    analysis = grayscale.resize((scaled_width, scaled_height), Image.BILINEAR)
    scores = _column_density(analysis.tobytes(), scaled_width)
    scores = _smooth_scores(scores, smooth_window)

    start = max(0, int(margin * (scaled_width / width)))
    end = min(scaled_width - 1, int((width - margin) * (scaled_width / width)))
    if end <= start:
        return width // 2

    best_col = min(range(start, end + 1), key=lambda x: scores[x])
    split_x = int(best_col * (width / scaled_width))
    return max(1, min(width - 1, split_x))


def _split_with_pillow(
    path: Path,
    out_dir: Path,
    overlap: int,
    side: str,
    auto_gutter: bool,
    search_margin: float,
    analysis_width: int,
    smooth_window: int,
    blur_radius: float,
) -> None:
    with Image.open(path) as img:
        width, height = img.size
        if width < 2:
            raise ValueError(f"Image {path} is too narrow ({width}px) to split.")

        split_x = width // 2
        if auto_gutter:
            split_x = _find_gutter_column(img, search_margin, analysis_width, smooth_window, blur_radius)

        left_box = (0, 0, min(split_x + overlap, width), height)
        right_box = (max(split_x - overlap, 0), 0, width, height)
        base_name = path.stem
        suffix = path.suffix

        if side in ("left", "both"):
            left_img = img.crop(left_box)
            left_path = out_dir / f"{base_name}_left{suffix}"
            left_img.save(left_path)
            print(f"Saved {left_path}")

        if side in ("right", "both"):
            right_img = img.crop(right_box)
            right_path = out_dir / f"{base_name}_right{suffix}"
            right_img.save(right_path)
            print(f"Saved {right_path}")


def _split_with_imagemagick(
    path: Path,
    out_dir: Path,
    overlap: int,
    side: str,
    split_x: int,
) -> None:
    width, height = _identify_size(path)
    if width < 2:
        raise ValueError(f"Image {path} is too narrow ({width}px) to split.")

    left_geometry, right_geometry = _split_geometry(width, height, overlap, split_x or (width // 2))
    base_name = path.stem
    suffix = path.suffix

    if side in ("left", "both"):
        left_path = out_dir / f"{base_name}_left{suffix}"
        _run_magick_crop(path, left_geometry, left_path)
        print(f"Saved {left_path}")

    if side in ("right", "both"):
        right_path = out_dir / f"{base_name}_right{suffix}"
        _run_magick_crop(path, right_geometry, right_path)
        print(f"Saved {right_path}")


def split_image(
    path: Path,
    out_dir: Path,
    overlap: int,
    side: str,
    dry_run: bool,
    auto_gutter: bool,
    search_margin: float,
    analysis_width: int,
    smooth_window: int,
    blur_radius: float,
    delete_original: bool,
) -> None:
    """Split the given image into left/right halves with optional overlap."""
    if dry_run:
        print(f"[dry-run] Would process {path}")
        if delete_original:
            print(f"[dry-run] Would delete {path}")
        return

    if Image is not None:
        _split_with_pillow(
            path,
            out_dir,
            overlap,
            side,
            auto_gutter,
            search_margin,
            analysis_width,
            smooth_window,
            blur_radius,
        )
        if delete_original:
            path.unlink(missing_ok=False)
        return

    if auto_gutter:
        raise RuntimeError("--auto-gutter requires Pillow to be installed.")

    split_x = _identify_size(path)[0] // 2
    _split_with_imagemagick(path, out_dir, overlap, side, split_x)
    if delete_original:
        path.unlink(missing_ok=False)


def main() -> None:
    parser = argparse.ArgumentParser(description="Split wide newspaper pages into single pages.")
    parser.add_argument(
        "root",
        nargs="?",
        default=Path.cwd(),
        type=Path,
        help="Directory to scan for images (defaults to current directory).",
    )
    parser.add_argument(
        "--glob",
        default="*_0002*_pub.jpg",
        help="Glob pattern (relative to each directory) selecting files to split.",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=None,
        help="Optional base directory for the split images (defaults to alongside originals).",
    )
    parser.add_argument(
        "--overlap",
        type=int,
        default=0,
        help="Pixel overlap to include on both halves to avoid losing content.",
    )
    parser.add_argument(
        "--side",
        choices=("left", "right", "both"),
        default="both",
        help="Which half to save (default: both).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print actions without writing files.",
    )
    parser.add_argument(
        "--auto-gutter",
        action="store_true",
        help="Try to detect the optimal split column (requires Pillow).",
    )
    parser.add_argument(
        "--search-margin",
        type=float,
        default=0.12,
        help="Fraction of width excluded from the auto gutter search at both edges.",
    )
    parser.add_argument(
        "--analysis-width",
        type=int,
        default=512,
        help="Width in pixels to downsample to when analysing for the gutter.",
    )
    parser.add_argument(
        "--smooth-window",
        type=int,
        default=9,
        help="Odd window size for smoothing column scores during auto gutter detection.",
    )
    parser.add_argument(
        "--blur-radius",
        type=float,
        default=1.5,
        help="Gaussian blur radius applied before gutter analysis to reduce noise.",
    )
    parser.add_argument(
        "--delete-original",
        action="store_true",
        help="Remove the source image after successful splitting.",
    )

    args = parser.parse_args()

    root = args.root.expanduser().resolve()
    if not root.exists():
        parser.error(f"Directory not found: {root}")

    selected_files = sorted(root.rglob(args.glob))
    if not selected_files:
        print(f"No files matching pattern {args.glob!r} inside {root}")
        return

    for path in selected_files:
        rel_parent = path.parent.relative_to(root) if path.parent != root else Path()
        out_dir = (args.output_dir / rel_parent) if args.output_dir else path.parent
        out_dir.mkdir(parents=True, exist_ok=True)
        try:
            split_image(
                path,
                out_dir,
                max(args.overlap, 0),
                args.side,
                args.dry_run,
                args.auto_gutter,
                max(min(args.search_margin, 0.49), 0.0),
                max(16, args.analysis_width),
                max(1, args.smooth_window | 1),
                max(0.0, args.blur_radius),
                args.delete_original,
            )
        except Exception as exc:  # pragma: no cover - just surface errors to the user
            print(f"Failed to process {path}: {exc}", file=sys.stderr)


if __name__ == "__main__":
    main()
