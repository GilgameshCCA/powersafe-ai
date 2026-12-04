"""Restore the exact public PPE checkpoints used by this release."""

from hashlib import file_digest, sha256
from http.client import HTTPException
from pathlib import Path
import sys
from tempfile import NamedTemporaryFile
from urllib.request import urlopen

from ppe_worker import GLOVE_MODEL, GLOVE_ONLY_MODEL, HELMET_MODEL, MODELS, PERSON_MODEL


# Upstream revisions and file sizes match the checkpoints checked by ppe_worker.py.
DOWNLOADS = (
    (PERSON_MODEL, 5_613_764,
     "https://huggingface.co/Ultralytics/YOLO11/resolve/8b8ac7d1fae7468f85dbf89670dd66f41f485aab/yolo11n.pt"),
    (HELMET_MODEL, 5_246_331,
     "https://huggingface.co/wesjos/Yolo-hard-hat-safety-vest/resolve/44b1c59aa64f4039ef732c82563a9b30abdc991a/yolo11n_safety.pt"),
    (GLOVE_MODEL, 22_500_088,
     "https://huggingface.co/keremberke/yolov8s-protective-equipment-detection/resolve/5ebd5522500921d7dcf61e95d3b953b2b5ecf0c5/best.pt"),
)


def matches(path: Path, expected_hash: str) -> bool:
    if not path.is_file():
        return False
    with path.open("rb") as checkpoint:
        return file_digest(checkpoint, "sha256").hexdigest() == expected_hash


def fetch(path: Path, expected_hash: str, size: int, url: str) -> None:
    if matches(path, expected_hash):
        return
    print(f"Downloading {path.name}...", flush=True)
    with urlopen(url + "?download=true", timeout=25) as response:
        payload = response.read(size + 1)
    if len(payload) != size or sha256(payload).hexdigest() != expected_hash:
        raise ValueError("download failed SHA-256 or size verification")

    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = NamedTemporaryFile(dir=path.parent, suffix=".part", delete=False)
    temp_path = Path(temporary.name)
    try:
        with temporary:
            temporary.write(payload)
        temp_path.replace(path)
    finally:
        temp_path.unlink(missing_ok=True)
    print(f"Verified {path.name}.", flush=True)


def main() -> int:
    failed = False
    for (name, expected_hash), size, url in DOWNLOADS:
        try:
            fetch(MODELS / name, expected_hash, size, url)
        except (OSError, ValueError, HTTPException) as error:
            print(f"{name}: {error}", file=sys.stderr, flush=True)
            failed = True

    name, expected_hash = GLOVE_ONLY_MODEL
    try:
        if not matches(MODELS / name, expected_hash):
            print(f"Glove-only detection requires the project copy of models/{name}.",
                  file=sys.stderr, flush=True)
            failed = True
    except OSError as error:
        print(f"{name}: {error}", file=sys.stderr, flush=True)
        failed = True

    if not failed:
        print("All four PPE checkpoints verified.", flush=True)
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
