import os
import shutil
import subprocess
from pathlib import Path

try:
    from .detector import StoneDetector
except ImportError:
    from detector import StoneDetector


def _find_ffmpeg():
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg:
        return ffmpeg
    # Fallback to common locations
    local = Path(__file__).resolve().parent / "ffmpeg.exe"
    if local.is_file():
        return str(local)
    return None


def _remux_to_browser_friendly(output_path: Path):
    ffmpeg_path = _find_ffmpeg()
    if not ffmpeg_path or not output_path.is_file():
        return
    temp_path = output_path.with_name(f"{output_path.stem}.browser_tmp.mp4")
    try:
        cmd = [
            ffmpeg_path,
            "-y",
            "-i",
            str(output_path),
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "23",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            "-map",
            "0:v:0",
            "-an",
            str(temp_path),
        ]
        result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if result.returncode == 0 and temp_path.is_file() and temp_path.stat().st_size > 0:
            os.replace(temp_path, output_path)
        elif temp_path.is_file():
            try:
                temp_path.unlink()
            except Exception:
                pass
    except Exception:
        if temp_path.is_file():
            try:
                temp_path.unlink()
            except Exception:
                pass


def _draw_masks(cv2, frame, polygons, color=(0, 255, 255), alpha=0.4):
    if not polygons:
        return frame
    out = frame.copy()
    overlay = frame.copy()
    cv2.fillPoly(overlay, polygons, color)
    cv2.addWeighted(overlay, alpha, out, 1 - alpha, 0, out)
    cv2.polylines(out, polygons, True, color, 2)
    return out


def process_video(input_path, output_path, thumbnail_path, on_progress):
    try:
        import cv2
    except ImportError as error:
        raise RuntimeError("opencv-python is not installed; install it before processing videos") from error

    capture = cv2.VideoCapture(str(input_path))
    if not capture.isOpened():
        raise ValueError(f"Unable to open video: {input_path}")

    total_frames = int(capture.get(cv2.CAP_PROP_FRAME_COUNT)) or 0
    fps = capture.get(cv2.CAP_PROP_FPS) or 30.0
    width = int(capture.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(capture.get(cv2.CAP_PROP_FRAME_HEIGHT))
    if width <= 0 or height <= 0:
        capture.release()
        raise ValueError("Video has invalid dimensions")

    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    fourcc = cv2.VideoWriter_fourcc(*"mp4v")
    writer = cv2.VideoWriter(str(output_path), fourcc, fps, (width, height))
    if not writer.isOpened():
        fourcc = cv2.VideoWriter_fourcc(*"avc1")
        writer = cv2.VideoWriter(str(output_path), fourcc, fps, (width, height))

    if not writer.isOpened():
        capture.release()
        raise RuntimeError(f"Unable to create output video: {output_path}")

    detector = StoneDetector()
    processed = frames_with_stone = 0
    coverage_sum = max_coverage = 0.0
    thumbnail_written = False

    # {detik_ke: [total_batu_di_semua_frame, jumlah_frame]}
    per_second = {}

    def build_stats(current_total_frames):
        # jumlah batu terdeteksi (dijumlahkan dari semua frame) untuk setiap detik
        # rata-rata batu per sampel dalam tiap detik, supaya tidak tergantung SHALE_SHAKER_RATE
        means = {sec: s / n for sec, (s, n) in per_second.items() if n}
        values = list(means.values())
        last_second = max(means) if means else 0
        last_sum = round(means.get(last_second, 0), 2)
        return {
            "status": "processing",
            "total_frames": current_total_frames,
            "processed_frames": processed,
            "frames_with_stone": frames_with_stone,
            "stones_per_second": round(sum(values) / len(values)) if values else 0,  # rata-rata keseluruhan
            "current_stones_per_second": last_sum,                                    # detik terakhir
            "max_stones_per_second": max(values) if values else 0,
            "stones_per_second_series": [
                {"second": sec, "stones": round(m, 2)}
                for sec, m in sorted(means.items())
            ],
            "average_coverage": coverage_sum / processed if processed else 0.0,
            "max_coverage": max_coverage,
            "duration_seconds": processed / fps,
        }

    # Seperti script-nestor/count.py: inferensi hanya tiap 1/rate detik (frame penuh, tanpa tile).
    # Frame di antaranya memakai ulang mask sampel terakhir.
    rate = float(os.getenv("SHALE_SHAKER_RATE", "1.0"))
    step = max(1, round(fps / rate)) if rate > 0 else 1
    count, coverage, polygons = 0, 0.0, []

    try:
        while True:
            success, frame = capture.read()
            if not success:
                break
            processed += 1
            sampled = (processed - 1) % step == 0
            if sampled:
                # coverage = gabungan mask (tumpang tindih tidak dihitung dua kali), seperti count.py
                count, coverage, polygons = detector.detect(frame)
            annotated = _draw_masks(cv2, frame, polygons)
            writer.write(annotated)
            frames_with_stone += int(count > 0)
            coverage_sum += coverage
            max_coverage = max(max_coverage, coverage)

            # kelompokkan per detik video (hanya frame yang benar-benar diinferensi)
            if sampled:
                second = int((processed - 1) / fps)
                bucket = per_second.setdefault(second, [0, 0])
                bucket[0] += count
                bucket[1] += 1

            if not thumbnail_written:
                cv2.imwrite(str(thumbnail_path), annotated)
                thumbnail_written = True
            if processed == 1 or processed % 10 == 0:
                progress = int(processed / total_frames * 100) if total_frames else 0
                on_progress(progress, build_stats(total_frames))
    finally:
        capture.release()
        writer.release()

    if processed == 0:
        raise ValueError("Video contains no readable frames")

    _remux_to_browser_friendly(output_path)

    on_progress(100, build_stats(total_frames or processed))
