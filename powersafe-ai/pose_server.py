"""Run the PowerSafe AI interface and MediaPipe on the local computer."""

import argparse
from collections import OrderedDict
from dataclasses import dataclass
from errno import EADDRINUSE
from hashlib import sha256
from http import HTTPStatus
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
import os
from pathlib import Path
from socket import timeout as SocketTimeout
from tempfile import NamedTemporaryFile
import threading
from time import perf_counter
from urllib.parse import urlsplit
from urllib.request import urlopen
from uuid import UUID
import webbrowser

import mediapipe as mp
from mediapipe.tasks.python import BaseOptions
from mediapipe.tasks.python.vision import PoseLandmarker, PoseLandmarkerOptions, RunningMode
import numpy as np

from ppe_runtime import PpeRuntime, PpeTimeout, PpeUnavailable


ROOT = Path(__file__).resolve().parent
MODEL = ROOT / "models/pose_landmarker_full.task"
MODEL_URL = "https://storage.googleapis.com/mediapipe-models/pose_landmarker/pose_landmarker_full/float16/1/pose_landmarker_full.task"
MODEL_SIZE = 9_398_198
# The bundled copy and the public download contain the same TFLite files.
# Their archive hashes differ because the entry timestamps differ.
MODEL_SHA256 = {
    "4eaa5eb7a98365221087693fcc286334cf0858e2eb6e15b506aa4a7ecdcec4ad",
    "5134a3aad27a58b93da0088d431f366da362b44e3ccfbe3462b3827a839011b1",
}
MAX_FRAME_SIDE = 512
MAX_PPE_FRAME_SIDE = 1280
MAX_TRACKER_SESSIONS = 4
MAX_FRAME_COUNTER = (1 << 53) - 1
DEFAULT_PORTS = range(8036, 8041)
POSE_MODE = "video"
PPE_PROTOCOL = "3"
JAVASCRIPT = "text/javascript; charset=utf-8"
ASSETS = {
    "/": ("powersafe-ai.html", "text/html; charset=utf-8"),
    "/powersafe-ai.html": ("powersafe-ai.html", "text/html; charset=utf-8"),
    "/pose.js": ("pose.js", JAVASCRIPT),
    "/ppe.js": ("ppe.js", JAVASCRIPT),
    "/monitoring/pose-monitor.js": ("monitoring/pose-monitor.js", JAVASCRIPT),
    "/monitoring/fall-detector.js": ("monitoring/fall-detector.js", JAVASCRIPT),
}


def ensure_model():
    if MODEL.is_file() and sha256(MODEL.read_bytes()).hexdigest() in MODEL_SHA256:
        return
    print("Downloading the MediaPipe model...", flush=True)
    with urlopen(MODEL_URL, timeout=30) as response:
        payload = response.read(MODEL_SIZE + 1)
    if len(payload) != MODEL_SIZE or sha256(payload).hexdigest() not in MODEL_SHA256:
        raise ValueError("The MediaPipe model download failed verification.")
    MODEL.parent.mkdir(parents=True, exist_ok=True)
    temporary = NamedTemporaryFile(dir=MODEL.parent, suffix=".part", delete=False)
    temp_path = Path(temporary.name)
    try:
        with temporary:
            temporary.write(payload)
        temp_path.replace(MODEL)
    finally:
        temp_path.unlink(missing_ok=True)


def point_data(point):
    values = [point.x, point.y, point.visibility, point.presence, point.z]
    return [value if value is not None and math.isfinite(value) else 0 for value in values]


def create_video_detector():
    return PoseLandmarker.create_from_options(PoseLandmarkerOptions(
        base_options=BaseOptions(model_asset_path=str(MODEL), delegate=BaseOptions.Delegate.CPU),
        running_mode=RunningMode.VIDEO,
        num_poses=3,
    ))


class StalePoseFrame(ValueError):
    pass


@dataclass
class PoseTrack:
    detector: PoseLandmarker
    epoch: int
    last_timestamp_ms: int = -1


class PoseTrackers:
    """Maintain independent MediaPipe state for each page and video timeline."""

    def __init__(self, create_detector):
        self.create_detector = create_detector
        self.tracks = OrderedDict()

    def detect(self, session_id, epoch, timestamp_ms, frame):
        track = self.tracks.get(session_id)
        if track is not None:
            if epoch < track.epoch or (epoch == track.epoch and timestamp_ms <= track.last_timestamp_ms):
                raise StalePoseFrame()
            if epoch > track.epoch:
                self.tracks.pop(session_id).detector.close()
                track = None

        if track is None:
            if len(self.tracks) >= MAX_TRACKER_SESSIONS:
                _, oldest = self.tracks.popitem(last=False)
                oldest.detector.close()
            track = PoseTrack(self.create_detector(), epoch)
            self.tracks[session_id] = track

        self.tracks.move_to_end(session_id)
        track.last_timestamp_ms = timestamp_ms
        return track.detector.detect_for_video(frame, timestamp_ms)

    def close(self):
        while self.tracks:
            _, track = self.tracks.popitem()
            track.detector.close()


class DemoServer(ThreadingHTTPServer):
    allow_reuse_address = os.name != "nt"

    def __init__(self, address):
        self.pose_lock = threading.Lock()
        self.pose_tracks = PoseTrackers(create_video_detector)
        super().__init__(address, DemoRequest)
        self.ppe = PpeRuntime(ROOT)
        self.last_pose_log = 0.0
        self.host = f"127.0.0.1:{self.server_port}"
        self.origin = f"http://{self.host}"

    def server_close(self):
        super().server_close()
        if hasattr(self, "ppe"):
            self.ppe.close()
        with self.pose_lock:
            if self.pose_tracks is not None:
                self.pose_tracks.close()
                self.pose_tracks = None


class DemoRequest(BaseHTTPRequestHandler):
    def respond(self, data, content_type, status=HTTPStatus.OK):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Pose-Mode", POSE_MODE)
        self.send_header("X-Ppe-Protocol", PPE_PROTOCOL)
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def respond_json(self, data, status=HTTPStatus.OK):
        payload = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        self.respond(payload.encode(), "application/json; charset=utf-8", status)

    def do_GET(self):
        if self.headers.get("Host") != self.server.host:
            self.send_error(HTTPStatus.BAD_REQUEST)
            return
        asset = ASSETS.get(urlsplit(self.path).path)
        if asset is None:
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        filename, content_type = asset
        self.respond((ROOT / filename).read_bytes(), content_type)

    def do_POST(self):
        if self.path not in ("/api/pose", "/api/ppe/prepare", "/api/ppe/frame"):
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        if self.headers.get("Host") != self.server.host or self.headers.get("Origin") != self.server.origin:
            self.send_error(HTTPStatus.FORBIDDEN)
            return
        if self.path.startswith("/api/ppe/"):
            self.handle_ppe()
            return
        if self.headers.get("Content-Type") != "application/octet-stream":
            self.send_error(HTTPStatus.UNSUPPORTED_MEDIA_TYPE)
            return
        try:
            width = int(self.headers.get("X-Frame-Width", ""))
            height = int(self.headers.get("X-Frame-Height", ""))
            length = int(self.headers.get("Content-Length", ""))
            session_id = UUID(self.headers.get("X-Pose-Session", ""))
            epoch = int(self.headers.get("X-Pose-Epoch", ""))
            timestamp_ms = int(self.headers.get("X-Pose-Timestamp-Ms", ""))
            if not (1 <= width <= MAX_FRAME_SIDE and 1 <= height <= MAX_FRAME_SIDE
                    and length == width * height * 4
                    and 0 <= epoch <= MAX_FRAME_COUNTER and 0 <= timestamp_ms <= MAX_FRAME_COUNTER):
                raise ValueError("Invalid frame metadata")
        except ValueError:
            self.send_error(HTTPStatus.BAD_REQUEST)
            return

        self.connection.settimeout(5)
        try:
            raw = self.rfile.read(length)
        except (TimeoutError, SocketTimeout, ConnectionResetError):
            return
        if len(raw) != length:
            self.send_error(HTTPStatus.BAD_REQUEST)
            return

        rgba = np.frombuffer(raw, dtype=np.uint8).reshape(height, width, 4)
        frame = mp.Image(image_format=mp.ImageFormat.SRGB, data=np.ascontiguousarray(rgba[:, :, :3]))
        try:
            with self.server.pose_lock:
                tracker = self.server.pose_tracks
                if tracker is None:
                    self.send_error(HTTPStatus.SERVICE_UNAVAILABLE)
                    return
                start = perf_counter()
                result = tracker.detect(session_id, epoch, timestamp_ms, frame)
                inference_ms = (perf_counter() - start) * 1000
                poses = [[point_data(point) for point in pose] for pose in result.pose_landmarks]
                if start - self.server.last_pose_log >= 1:
                    self.server.last_pose_log = start
                    print(f"[MediaPipe video] people={len(poses)} frame={width}x{height} inference={inference_ms:.1f} ms", flush=True)
        except StalePoseFrame:
            self.send_error(HTTPStatus.CONFLICT)
            return
        data = {"poses": poses, "inferenceMs": round(inference_ms, 1)}
        self.respond(json.dumps(data, allow_nan=False, separators=(",", ":")).encode(), "application/json")

    def handle_ppe(self):
        prepare = self.path == "/api/ppe/prepare"
        content_type = "application/json" if prepare else "application/octet-stream"
        if self.headers.get_content_type() != content_type:
            self.respond_json({"error": "PPE 请求格式有误。"}, HTTPStatus.UNSUPPORTED_MEDIA_TYPE)
            return
        try:
            length = int(self.headers.get("Content-Length", ""))
            if prepare:
                if not 1 <= length <= 256:
                    raise ValueError("Invalid PPE prepare payload size")
            else:
                command = self.ppe_frame_command(length)
        except ValueError:
            self.respond_json({"error": "PPE 请求参数有误。"}, HTTPStatus.BAD_REQUEST)
            return

        ppe = self.server.ppe
        if not ppe.slot.acquire(blocking=False):
            self.respond_json({"error": "PPE 正在处理，请稍后重试。"}, HTTPStatus.TOO_MANY_REQUESTS)
            return
        try:
            self.connection.settimeout(5)
            data = self.rfile.read(length)
            if len(data) != length:
                raise ValueError("Incomplete PPE payload")
            if prepare:
                body = json.loads(data)
                if not isinstance(body, dict) or not isinstance(body.get("equipment"), bool):
                    raise ValueError("Invalid PPE equipment flag")
                mode, person = body.get("mode"), body.get("person", False)
                if mode not in (None, "glove") or (mode == "glove" and not isinstance(person, bool)):
                    raise ValueError("Invalid PPE mode flags")
                command = {"action": "prepare", "equipment": body["equipment"], "mode": mode, "person": person}
            response = ppe.request(command, b"" if prepare else data)
        except (TimeoutError, SocketTimeout, ConnectionResetError):
            return
        except (UnicodeError, ValueError):
            self.respond_json({"error": "PPE 请求参数有误。"}, HTTPStatus.BAD_REQUEST)
            return
        except PpeTimeout as error:
            self.respond_json({"error": str(error)}, HTTPStatus.GATEWAY_TIMEOUT)
            return
        except PpeUnavailable as error:
            self.respond_json({"error": str(error)}, HTTPStatus.SERVICE_UNAVAILABLE)
            return
        finally:
            ppe.slot.release()

        status = HTTPStatus.SERVICE_UNAVAILABLE if "error" in response else HTTPStatus.OK
        self.respond_json(response, status)

    def ppe_frame_command(self, length):
        width = int(self.headers.get("X-Frame-Width", ""))
        height = int(self.headers.get("X-Frame-Height", ""))
        equipment = self.headers.get("X-Ppe-Equipment")
        mode = self.headers.get("X-Ppe-Mode")
        person = self.headers.get("X-Ppe-Person", "0")
        epoch = int(self.headers.get("X-Ppe-Epoch", ""))
        sequence = int(self.headers.get("X-Ppe-Sequence", ""))
        timestamp_ms = int(self.headers.get("X-Ppe-Timestamp-Ms", ""))
        if not (1 <= width <= MAX_PPE_FRAME_SIDE and 1 <= height <= MAX_PPE_FRAME_SIDE
                and length == width * height * 4 and equipment in ("0", "1")
                and mode in (None, "glove") and (mode is None or person in ("0", "1"))
                and all(0 <= number <= MAX_FRAME_COUNTER for number in (epoch, sequence, timestamp_ms))):
            raise ValueError("Invalid PPE frame metadata")
        return {
            "action": "frame", "width": width, "height": height, "equipment": equipment == "1",
            "epoch": epoch, "sequence": sequence, "timestampMs": timestamp_ms, "mode": mode, "person": person == "1",
        }

    def log_request(self, code="-", size="-"):
        # Process frames in memory. Log only HTTP errors, with no image payloads.
        if str(code).startswith(("4", "5")):
            super().log_request(code, size)


def running_demo_matches(port):
    connection = HTTPConnection("127.0.0.1", port, timeout=1)
    try:
        for route, (filename, _) in ASSETS.items():
            if route == "/powersafe-ai.html":
                continue
            expected = (ROOT / filename).read_bytes()
            connection.request("GET", route)
            response = connection.getresponse()
            if (response.status != HTTPStatus.OK or response.getheader("X-Pose-Mode") != POSE_MODE
                    or response.getheader("X-Ppe-Protocol") != PPE_PROTOCOL
                    or response.read(len(expected) + 1) != expected):
                return False
        return True
    except (OSError, HTTPException):
        return False
    finally:
        connection.close()


def open_running_demo(port):
    if not running_demo_matches(port):
        return False
    url = f"http://127.0.0.1:{port}/"
    print(f"电安智瞳已在运行 · {url}", flush=True)
    webbrowser.open(url)
    return True


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, help="Listen on a fixed port instead of trying 8036–8040")
    parser.add_argument("--open", action="store_true", help="Open the default browser after startup")
    args = parser.parse_args()

    ports = (args.port,) if args.port is not None else DEFAULT_PORTS
    if args.open and any(open_running_demo(port) for port in ports):
        return

    for port in ports:
        try:
            server = DemoServer(("127.0.0.1", port))
            break
        except OSError as error:
            if not (error.errno == EADDRINUSE or getattr(error, "winerror", None) == 10048):
                parser.exit(1, f"无法启动电安智瞳（端口 {port}）：{error}\n")
            # The service may have started in another window after the first probe.
            if args.open and open_running_demo(port):
                return
    else:
        occupied = f"端口 {args.port} 已被占用" if args.port is not None else "端口 8036–8040 均被占用"
        parser.exit(1, f"{occupied}。请关闭旧服务，或用 --port 指定其他端口。\n")

    with server:
        try:
            ensure_model()
        except (OSError, ValueError) as error:
            parser.exit(1, f"Model unavailable: {error}\nDownload {MODEL_URL}\nand save it to {MODEL}.\n")

        print(f"电安智瞳 · {server.origin}/", flush=True)
        print("按 Control + C 停止。", flush=True)
        if args.open:
            webbrowser.open(server.origin + "/")
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
