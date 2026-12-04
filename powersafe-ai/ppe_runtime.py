"""Run PPE inference in its own Python environment."""

import json
import os
from pathlib import Path
from queue import Empty, Queue
import struct
import subprocess
import threading


class PpeUnavailable(Exception):
    pass


class PpeTimeout(PpeUnavailable):
    pass


class PpeRuntime:
    def __init__(self, root):
        self.root = root
        self.slot = threading.Lock()
        self.process_lock = threading.Lock()
        self.process = None
        self.closed = False

    def _start(self):
        env = os.environ.copy()
        runtime = self.root / ".runtime"
        default = "Scripts/python.exe" if os.name == "nt" else "bin/python"
        configured_python = env.get("POWERSAFE_PPE_PYTHON")
        python = Path(configured_python) if configured_python else runtime / "ppe-env" / default
        if not python.is_file() or (not configured_python and not (runtime / "ppe-env" / ".ready").is_file()):
            raise PpeUnavailable("PPE 环境未就绪。请联网重新运行项目启动脚本。")

        config = runtime / "ppe-config"
        config.mkdir(parents=True, exist_ok=True)
        env["YOLO_CONFIG_DIR"] = str(config)
        env["MPLCONFIGDIR"] = str(config)
        env["PYTHONIOENCODING"] = "utf-8"
        env.setdefault("OMP_NUM_THREADS", "2")
        env.setdefault("MKL_NUM_THREADS", "2")

        with self.process_lock:
            if self.closed:
                raise PpeUnavailable("PPE 服务正在关闭。")
            if self.process is None or self.process.poll() is not None:
                self.process = subprocess.Popen(
                    [str(python), "-IB", "-u", str(self.root / "ppe_worker.py")],
                    cwd=self.root, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                )
            return self.process

    def _discard(self, process):
        with self.process_lock:
            if self.process is not process:
                return
            self.process = None
        try:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=2)
        except (ProcessLookupError, subprocess.TimeoutExpired):
            pass

    def request(self, command, frame=b""):
        # The HTTP handler holds slot throughout the exchange. A timed-out child
        # is discarded because its next reply could belong to the previous frame.
        try:
            process = self._start()
        except OSError as error:
            raise PpeUnavailable("无法启动 PPE 推理进程，请检查项目运行环境。") from error
        result = Queue(maxsize=1)
        header = json.dumps(command, separators=(",", ":")).encode()

        def exchange():
            try:
                process.stdin.write(struct.pack("!I", len(header)) + header)
                if frame:
                    process.stdin.write(frame)
                process.stdin.flush()
                line = process.stdout.readline(256 * 1024)
                if not line.endswith(b"\n"):
                    raise ValueError("Missing PPE worker response")
                reply = json.loads(line)
                if not isinstance(reply, dict):
                    raise ValueError("Invalid PPE worker response")
                result.put(reply)
            except (OSError, ValueError) as error:
                result.put(error)

        threading.Thread(target=exchange, daemon=True).start()
        try:
            reply = result.get(timeout=50 if command["action"] == "prepare" else 15)
        except Empty:
            self._discard(process)
            raise PpeTimeout("PPE 推理超时，重新开启检测可重试。") from None
        if isinstance(reply, Exception):
            self._discard(process)
            raise PpeUnavailable("PPE 推理进程已退出，请检查启动窗口后重试。") from reply
        return reply

    def close(self):
        with self.process_lock:
            self.closed = True
            process = self.process
        if process is not None:
            self._discard(process)
