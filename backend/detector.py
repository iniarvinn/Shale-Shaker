import os
from pathlib import Path
from threading import Lock
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
# Load .env from backend directory or project root
load_dotenv(BASE_DIR / ".env")
load_dotenv(BASE_DIR.parent / ".env")


class DetectorError(RuntimeError):
    pass


class StoneDetector:
    _model = None
    _lock = Lock()

    def __init__(self):
        self.model_path = self._find_model()

    @staticmethod
    def _find_model():
        configured = os.getenv("SHALE_SHAKER_MODEL")
        if configured:
            path = Path(configured)
            if path.is_file():
                return path

        # Check local backend model directory
        local_model = BASE_DIR / "model" / "best.pt"
        if local_model.is_file():
            return local_model

        # Check trained models under AI/runs/segment
        ai_runs = BASE_DIR.parent / "AI" / "runs" / "segment"
        candidates = list(ai_runs.glob("*/weights/best.pt"))
        if candidates:
            return max(candidates, key=lambda p: p.stat().st_mtime)

        # Check weights/ directory at project root
        root_weights = list((BASE_DIR.parent / "weights").glob("*.pt"))
        if root_weights:
            return root_weights[0]

        raise DetectorError(
            "No trained model found. Set SHALE_SHAKER_MODEL or place best.pt under backend/model/ or AI/runs/segment/*/weights."
        )

    def _get_model(self):
        if self._model is None:
            with self._lock:
                if self._model is None:
                    try:
                        from ultralytics import YOLO
                    except ImportError as error:
                        raise DetectorError(
                            "ultralytics is not installed; install it before processing videos"
                        ) from error
                    self._model = YOLO(str(self.model_path))
        return self._model

    @staticmethod
    def _roi(width, height):
        """SHALE_SHAKER_ROI="x1,y1,x2,y2" as fractions (0-1) of the frame -> pixel box, or None."""
        raw = os.getenv("SHALE_SHAKER_ROI", "").strip()
        if not raw:
            return None
        try:
            x1, y1, x2, y2 = (float(v) for v in raw.split(","))
        except ValueError as error:
            raise DetectorError(f"SHALE_SHAKER_ROI must be 'x1,y1,x2,y2' fractions, got {raw!r}") from error
        if not (0 <= x1 < x2 <= 1 and 0 <= y1 < y2 <= 1):
            raise DetectorError(f"SHALE_SHAKER_ROI must satisfy 0 <= x1 < x2 <= 1 and 0 <= y1 < y2 <= 1, got {raw!r}")
        return int(x1 * width), int(y1 * height), int(x2 * width), int(y2 * height)

    def predict(self, frame):
        conf_thresh = float(os.getenv("SHALE_SHAKER_CONF", "0.08"))
        kwargs = {"conf": conf_thresh, "verbose": False, "retina_masks": True}
        # set to the imgsz the model was trained at (e.g. 1024); unset = Ultralytics default (640)
        imgsz = os.getenv("SHALE_SHAKER_IMGSZ")
        if imgsz:
            kwargs["imgsz"] = int(imgsz)
        return self._get_model()(frame, **kwargs)[0]

    def detect(self, frame):
        """Run the model (optionally only on the SHALE_SHAKER_ROI crop) and return
        (count, coverage_pct, polygons) in full-frame coordinates.
        coverage_pct is relative to the full frame, as before."""
        height, width = frame.shape[:2]
        roi = self._roi(width, height)
        x1, y1 = (roi[0], roi[1]) if roi else (0, 0)
        crop = frame[roi[1]:roi[3], roi[0]:roi[2]] if roi else frame
        result = self.predict(crop)
        count = len(result.boxes) if result.boxes is not None else 0
        coverage, polygons = 0.0, []
        if result.masks is not None:
            union = result.masks.data.any(dim=0)
            coverage = float(union.sum()) / (height * width) * 100
            offset = [x1, y1]
            polygons = [(p + offset).astype("int32") for p in result.masks.xy if len(p) >= 3]
        return count, coverage, polygons
