"""Run local person and PPE inference behind the demo server's private pipe."""

from dataclasses import dataclass, field
from hashlib import file_digest
import json
from math import ceil, floor, isfinite
import os
from pathlib import Path
import platform
import struct
import sys
from time import perf_counter
import traceback


ROOT = Path(__file__).resolve().parent
MODELS = ROOT / "models"
PERSON_MODEL = ("yolo11n.pt", "0ebbc80d4a7680d14987a577cd21342b65ecfd94632bd9a8da63ae6417644ee1")
HELMET_MODEL = ("yolo11n-hardhat-wesjos.pt", "93c8ddf095891486590430edd3451525355e9b76b0be73543b5aa87435ce9a6e")
GLOVE_MODEL = ("yolov8s-ppe-keremberke.pt", "60f614bea05e1a4494db5c3f5678d0babbbbf28037c9666f5775dbcf4ba63966")
GLOVE_ONLY_MODEL = ("yolov8m-gloves.pt", "2b33d4d016f9751c5a25f4a72ce050e0a7e4e140b11c1669978d7154003a4f61")
HELMET_CLASSES = {0: "hat", 1: "nohat"}
HELMET_LABELS = {0: "helmet", 1: "no_helmet"}
GLOVE_CLASSES = {0: "glove", 4: "no_glove"}
GLOVE_ONLY_CLASSES = {1: "Gloves", 6: "NO-Gloves"}
GLOVE_ONLY_LABELS = {1: "glove", 6: "no_glove"}
PERSON_CONFIDENCE = 0.35
PPE_CONFIDENCE = 0.25
MISSING_CONFIDENCE = 0.35
PERSON_LIMIT = 16
CROP_BATCH = 8
CROP_MARGIN = 0.10
MAX_HEADER_BYTES = 4096
MAX_FRAME_SIDE = 1280

Box = tuple[float, float, float, float]


class WorkerError(ValueError):
    """An error the demo can display to the user."""


@dataclass
class Equipment:
    kind: str
    box: Box
    confidence: float
    origins: set[int] = field(default_factory=set)
    at_crop_boundary: bool = False


def checked_weight(source):
    filename, expected_hash = source
    path = MODELS / filename
    if not path.is_file():
        raise WorkerError(f"缺少权重文件 {filename}，请检查 models 目录。")
    with path.open("rb") as checkpoint:
        if file_digest(checkpoint, "sha256").hexdigest() != expected_hash:
            raise WorkerError(f"权重文件 {filename} 校验失败，请恢复随包提供的文件。")
    return str(path)


def clipped_box(box, width, height):
    if not all(isfinite(value) for value in box):
        return None
    x1, y1, x2, y2 = box
    result = (max(0.0, x1), max(0.0, y1), min(float(width), x2), min(float(height), y2))
    return result if result[2] > result[0] and result[3] > result[1] else None


def crop_box(box, width, height):
    x1, y1, x2, y2 = box
    pad_x = (x2 - x1) * CROP_MARGIN
    pad_y = (y2 - y1) * CROP_MARGIN
    return (max(0, floor(x1 - pad_x)), max(0, floor(y1 - pad_y)),
            min(width, ceil(x2 + pad_x)), min(height, ceil(y2 + pad_y)))


def normalized_box(box, width, height):
    x1, y1, x2, y2 = box
    return [x1 / width, y1 / height, x2 / width, y2 / height]


def equipment_data(entry, width, height):
    return {"kind": entry.kind, "confidence": entry.confidence,
            "box": normalized_box(entry.box, width, height)}


def box_detections(result):
    boxes = result.boxes
    if boxes is not None:
        for box, confidence, category in zip(boxes.xyxy.cpu().tolist(), boxes.conf.cpu().tolist(),
                                             boxes.cls.cpu().tolist()):
            if isfinite(confidence) and isfinite(category):
                yield box, confidence, int(category)


def same_region(left, right):
    overlap_x = min(left[2], right[2]) - max(left[0], right[0])
    overlap_y = min(left[3], right[3]) - max(left[1], right[1])
    if overlap_x <= 0 or overlap_y <= 0:
        return False
    left_area = (left[2] - left[0]) * (left[3] - left[1])
    right_area = (right[2] - right[0]) * (right[3] - right[1])
    return overlap_x * overlap_y >= 0.65 * min(left_area, right_area)


def assign_equipment(candidates, people, crops):
    """Combine repeated detections, then require a clear geometric owner."""
    unique = []
    # Keep the more complete helmet when an overlapping crop cuts off one side.
    for candidate in sorted(candidates, key=lambda entry: (entry.at_crop_boundary, -entry.confidence)):
        duplicate = next((entry for entry in unique if entry.kind == candidate.kind
                          and same_region(entry.box, candidate.box)), None)
        if duplicate is None:
            unique.append(candidate)
        else:
            duplicate.origins.update(candidate.origins)

    assignments = [[] for _ in people]
    for candidate in unique:
        center_x = (candidate.box[0] + candidate.box[2]) * 0.5
        center_y = (candidate.box[1] + candidate.box[3]) * 0.5
        possible_owners = []
        for index, ((box, _), crop) in enumerate(zip(people, crops)):
            if not (crop[0] <= center_x <= crop[2] and crop[1] <= center_y <= crop[3]):
                continue
            x1, y1, x2, y2 = box
            rel_x = (center_x - x1) / (x2 - x1)
            rel_y = (center_y - y1) / (y2 - y1)
            if candidate.kind in {"helmet", "no_helmet"} and x2 - x1 <= 1.10 * (y2 - y1):
                # Upright people have their head near the top of the detected box.
                if rel_y > 0.48:
                    continue
                score = 1.0 - 0.50 * abs(rel_x - 0.5) - 0.85 * abs(rel_y - 0.10)
            else:
                score = 0.8 if 0 <= rel_x <= 1 and 0 <= rel_y <= 1 else 0.45
            possible_owners.append((score, index))

        possible_owners.sort(reverse=True)
        if not possible_owners:
            continue
        best_score, owner = possible_owners[0]
        if owner not in candidate.origins:
            continue
        if len(possible_owners) > 1 and best_score - possible_owners[1][0] < 0.18:
            continue
        assignments[owner].append(candidate)
    return assignments


def unambiguous_hands(hands):
    return [entry for entry in hands if not any(
        other.kind != entry.kind and same_region(entry.box, other.box) for other in hands
    )]


def equipment_state(items):
    helmets = [entry for entry in items if entry.kind in {"helmet", "no_helmet"}]
    matching_hands = unambiguous_hands([entry for entry in items if entry.kind in {"glove", "no_glove"}])
    if len({entry.kind for entry in helmets}) != 1:
        return "unknown", matching_hands
    helmet = max(helmets, key=lambda entry: entry.confidence)
    return ("worn" if helmet.kind == "helmet" else "missing"), [helmet, *matching_hands]


class PPEWorker:
    def __init__(self):
        self.person = None
        self.helmet = None
        self.gloves = None
        self.glove_only = None
        self.device = "cpu"
        self.yolo = None
        self.np = None

    def prepare(self, equipment, mode=None, person=False):
        if self.yolo is None:
            os.environ.setdefault("YOLO_CONFIG_DIR", str(ROOT / ".runtime" / "ultralytics"))
            os.environ["YOLO_AUTOINSTALL"] = "false"
            os.environ["YOLO_OFFLINE"] = "true"
            os.environ["ULTRALYTICS_SAFE_LOAD"] = "true"
            try:
                import numpy as np
                import torch
                from ultralytics import YOLO
            except (ImportError, OSError) as error:
                raise WorkerError("PPE 推理依赖未就绪，请重新运行项目启动脚本。") from error
            self.np = np
            torch.set_num_threads(min(4, torch.get_num_threads()))
            if (os.environ.get("PPE_MODEL_DEVICE", "auto").lower() != "cpu"
                    and sys.platform == "darwin" and platform.machine() == "arm64"
                    and torch.backends.mps.is_available()):
                self.device = "mps"
            self.yolo = YOLO
        glove_only = mode == "glove"
        if glove_only and self.glove_only is None:
            self.glove_only = self.load_detector(GLOVE_ONLY_MODEL, GLOVE_ONLY_CLASSES)
        if (not glove_only or person or equipment) and self.person is None:
            self.person = self.load_detector(PERSON_MODEL, {0: "person"})
        if equipment and self.helmet is None:
            self.helmet = self.load_detector(HELMET_MODEL, HELMET_CLASSES)
        if equipment and not glove_only and self.gloves is None:
            self.gloves = self.load_detector(GLOVE_MODEL, GLOVE_CLASSES)
        if glove_only:
            return {"device": self.device, "mode": mode}
        return {"device": self.device}

    def load_detector(self, checkpoint, classes):
        model = self.yolo(checked_weight(checkpoint), task="detect")
        if any(model.names.get(category) != name for category, name in classes.items()):
            raise WorkerError(f"模型 {checkpoint[0]} 的类别表与预期不符。")
        # Initialize the inference backend while the browser shows model loading.
        blank = self.np.zeros((640, 640, 3), dtype=self.np.uint8)
        self.predict(model, blank, 0.99, list(classes), 1)
        return model

    def predict(self, model, images, confidence, classes, max_det):
        options = dict(imgsz=640, conf=confidence, classes=classes, max_det=max_det,
                       verbose=False, save=False)
        try:
            return model.predict(source=images, device=self.device, **options)
        except (RuntimeError, NotImplementedError) as error:
            if self.device != "mps":
                raise
            print(f"[PPE] MPS inference failed; switched to CPU: {error}", file=sys.stderr)
            self.device = "cpu"
            # Include the current model, which may still be warming up.
            for loaded in {model, self.person, self.helmet, self.gloves, self.glove_only}:
                if loaded is not None:
                    loaded.to("cpu")
                    loaded.predictor = None
            return model.predict(source=images, device=self.device, **options)

    def detect(self, command, raw):
        equipment = command["equipment"]
        mode, person = command.get("mode"), command.get("person", False)
        glove_only = mode == "glove"
        self.prepare(equipment, mode, person)
        width, height = command["width"], command["height"]
        rgba = self.np.frombuffer(raw, dtype=self.np.uint8).reshape(height, width, 4)
        # Ultralytics expects NumPy images in BGR order.
        image = self.np.ascontiguousarray(rgba[:, :, 2::-1])
        start = perf_counter()
        people = []
        if not glove_only or equipment or person:
            people = self.detect_people(image, equipment, use_default_gloves=not glove_only)
        response = {"epoch": command["epoch"], "sequence": command["sequence"],
                    "timestampMs": command["timestampMs"], "people": people}
        if glove_only:
            response.update(mode=mode, gloves=self.detect_gloves(image))
        response.update(inferenceMs=round((perf_counter() - start) * 1000, 1), device=self.device)
        return response

    def detect_people(self, image, equipment, use_default_gloves):
        height, width = image.shape[:2]
        person_result, = self.predict(self.person, image, PERSON_CONFIDENCE, [0], PERSON_LIMIT)
        people = []
        for box, confidence, _ in box_detections(person_result):
            box = clipped_box(box, width, height)
            if box is not None:
                people.append((box, confidence))
        assignments = (
            self.detect_equipment(image, people, use_default_gloves)
            if equipment and people else [[] for _ in people]
        )

        results = []
        for (box, confidence), items in zip(people, assignments):
            helmet, items = equipment_state(items)
            results.append({
                "box": normalized_box(box, width, height),
                "confidence": confidence,
                "helmet": helmet,
                "equipment": [equipment_data(entry, width, height) for entry in items],
            })
        return results

    def detect_gloves(self, image):
        height, width = image.shape[:2]
        result, = self.predict(self.glove_only, image, PPE_CONFIDENCE, list(GLOVE_ONLY_LABELS), 2 * PERSON_LIMIT)
        hands = []
        for coords, confidence, category in box_detections(result):
            kind = GLOVE_ONLY_LABELS.get(category)
            if kind is None or (kind == "no_glove" and confidence < MISSING_CONFIDENCE):
                continue
            box = clipped_box(coords, width, height)
            if box is not None:
                hands.append(Equipment(kind, box, confidence))
        return [equipment_data(entry, width, height) for entry in unambiguous_hands(hands)]

    def detect_equipment(self, image, people, use_default_gloves):
        height, width = image.shape[:2]
        crops = [crop_box(box, width, height) for box, _ in people]
        images = [image[top:bottom, left:right] for left, top, right, bottom in crops]
        candidates = []
        detectors = [(self.helmet, HELMET_LABELS)]
        if use_default_gloves:
            detectors.append((self.gloves, GLOVE_CLASSES))
        for offset in range(0, len(images), CROP_BATCH):
            batch_images = images[offset:offset + CROP_BATCH]
            for model, labels in detectors:
                batch = self.predict(model, batch_images, PPE_CONFIDENCE, list(labels), 20)
                for index, result in enumerate(batch, start=offset):
                    left, top, right, bottom = crops[index]
                    for coords, confidence, category in box_detections(result):
                        kind = labels.get(category)
                        if kind is None or (kind.startswith("no_") and confidence < MISSING_CONFIDENCE):
                            continue
                        box = clipped_box(coords, right - left, bottom - top)
                        if box is not None:
                            x1, y1, x2, y2 = box
                            at_crop_boundary = model is self.helmet and (
                                (left > 0 and x1 <= 2) or (top > 0 and y1 <= 2)
                                or (right < width and x2 >= right - left - 2)
                                or (bottom < height and y2 >= bottom - top - 2)
                            )
                            candidates.append(Equipment(kind, (x1 + left, y1 + top, x2 + left, y2 + top),
                                                        confidence, {index}, at_crop_boundary))
        return assign_equipment(candidates, people, crops)


def read_command(stream):
    prefix = stream.read(4)
    if not prefix:
        return None
    if len(prefix) != 4:
        raise EOFError("Incomplete command length")
    length, = struct.unpack("!I", prefix)
    if not 1 <= length <= MAX_HEADER_BYTES:
        raise ValueError("Invalid command length")
    header = stream.read(length)
    if len(header) != length:
        raise EOFError("Incomplete command header")
    command = json.loads(header)
    if command["action"] != "frame":
        return command, None
    width, height = command["width"], command["height"]
    if (type(width) is not int or type(height) is not int
            or not (1 <= width <= MAX_FRAME_SIDE and 1 <= height <= MAX_FRAME_SIDE)):
        raise ValueError("Invalid frame dimensions")
    size = width * height * 4
    raw = stream.read(size)
    if len(raw) != size:
        raise EOFError("Incomplete frame data")
    return command, raw


def main():
    # Keep the response pipe separate from native and Python libraries' console output.
    with os.fdopen(os.dup(sys.stdout.fileno()), "wb") as output:
        os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
        sys.stdout = sys.stderr
        worker = PPEWorker()
        while True:
            try:
                request = read_command(sys.stdin.buffer)
            except (EOFError, ValueError, KeyError, TypeError):
                traceback.print_exc()
                return
            if request is None:
                return
            command, raw = request
            try:
                if command["action"] == "prepare":
                    reply = worker.prepare(command["equipment"], command.get("mode"), command.get("person", False))
                elif command["action"] == "frame":
                    reply = worker.detect(command, raw)
                else:
                    raise WorkerError("无法识别的 PPE 请求。")
            except WorkerError as error:
                print(f"[PPE] {error}", file=sys.stderr)
                reply = {"error": str(error)}
            except Exception:
                traceback.print_exc()
                reply = {"error": "PPE 模型运行失败，请查看启动窗口中的错误详情。"}
            output.write(json.dumps(reply, ensure_ascii=False, allow_nan=False).encode("utf-8") + b"\n")
            output.flush()


if __name__ == "__main__":
    main()
