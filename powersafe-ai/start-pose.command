#!/bin/zsh
set -eu
cd -- "${0:A:h}"

pose_runtime="$PWD/.runtime"
mkdir -p "$pose_runtime/tmp" "$pose_runtime/matplotlib"
export TMPDIR="$pose_runtime/tmp"
export MPLCONFIGDIR="$pose_runtime/matplotlib"
export XDG_CACHE_HOME="$pose_runtime"
export UV_CACHE_DIR="$pose_runtime/uv-cache"
export UV_PYTHON_INSTALL_DIR="$pose_runtime/cpython"
export UV_PYTHON_BIN_DIR="$pose_runtime/python-bin"
export UV_NO_CONFIG=1
export YOLO_CONFIG_DIR="$pose_runtime/ultralytics"

get_uv() {
  if [[ -n "${pose_uv:-}" && -x "$pose_uv" ]]; then
    return 0
  fi
  if pose_uv=$(command -v uv); then
    return 0
  fi
  case "$(uname -m)" in
    arm64) pose_arch="aarch64-apple-darwin" ;;
    x86_64) pose_arch="x86_64-apple-darwin" ;;
    *) print -u2 "Unsupported Mac architecture."; return 1 ;;
  esac
  pose_uv="$pose_runtime/uv-$pose_arch/uv"
  if [[ ! -x "$pose_uv" ]]; then
    print "Downloading the local setup tool..."
    pose_archive="$pose_runtime/uv-$pose_arch.tar.gz"
    curl --fail --location --retry 2 --connect-timeout 15 --max-time 180 \
      "https://github.com/astral-sh/uv/releases/download/0.11.8/uv-$pose_arch.tar.gz" \
      --output "$pose_archive" || return 1
    tar -xzf "$pose_archive" -C "$pose_runtime" || return 1
    rm -f -- "$pose_archive" || return 1
  fi
  [[ -x "$pose_uv" ]]
}

pose_python="$pose_runtime/pose-python/bin/python3"
if [[ ! -x "$pose_python" ]]; then
  pose_env="$pose_runtime/portable-env"
  pose_python="$pose_env/bin/python3"
  if [[ ! -x "$pose_python" || ! -f "$pose_env/.ready" ]]; then
    get_uv
    print "Setting up Python and MediaPipe inside this project..."
    if [[ ! -x "$pose_python" ]]; then
      "$pose_uv" venv --python 3.12 --managed-python "$pose_env"
    fi
    "$pose_uv" pip install --python "$pose_python" --only-binary :all: --requirement requirements-pose.txt
    "$pose_python" -IB -c 'from mediapipe.tasks.python.vision import PoseLandmarker'
    touch "$pose_env/.ready"
  fi
fi

prepare_ppe() {
  if [[ -x "$ppe_python" ]] && cmp -s requirements-ppe.txt "$ppe_env/.ready"; then
    return 0
  fi
  print "Setting up Python and the PPE dependencies inside this project..."
  get_uv || return 1
  if [[ ! -x "$ppe_python" ]]; then
    "$pose_uv" venv --python 3.12 --managed-python "$ppe_env" || return 1
  fi
  "$pose_uv" pip install --python "$ppe_python" --only-binary :all: --requirement requirements-ppe.txt || return 1
  "$ppe_python" -IB -c 'import cv2; import torch; import torchvision; from ultralytics import YOLO' || return 1
  cp -- requirements-ppe.txt "$ppe_env/.ready"
}

if [[ -z "${POWERSAFE_PPE_PYTHON:-}" && "$(uname -m)" == "arm64" ]]; then
  ppe_env="$pose_runtime/ppe-env"
  ppe_python="$ppe_env/bin/python"
  if prepare_ppe; then
    export POWERSAFE_PPE_PYTHON="$ppe_python"
  else
    print -u2 "PPE setup incomplete. Playback and pose are available. Restart with internet access to retry PPE setup."
  fi
fi

if [[ -n "${POWERSAFE_PPE_PYTHON:-}" ]]; then
  if ! "$POWERSAFE_PPE_PYTHON" -EBs fetch-ppe-models.py; then
    print -u2 "Some PPE models are unavailable. See models/README.md and restart after restoring them."
  fi
fi

if (( $# == 0 )); then
  set -- --open
fi
exec "$pose_python" -EBs pose_server.py "$@"
