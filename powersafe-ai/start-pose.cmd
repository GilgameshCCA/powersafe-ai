@echo off
setlocal EnableExtensions DisableDelayedExpansion
cd /d "%~dp0" || exit /b 1
if /i not "%PROCESSOR_ARCHITECTURE%"=="AMD64" if /i not "%PROCESSOR_ARCHITEW6432%"=="AMD64" goto unsupported

set "POSE_RUNTIME=%CD%\.runtime"
set "POSE_ENV=%POSE_RUNTIME%\portable-env"
set "POSE_PYTHON=%POSE_ENV%\Scripts\python.exe"
set "PPE_ENV=%POSE_RUNTIME%\ppe-env"
set "PPE_PYTHON=%PPE_ENV%\Scripts\python.exe"
set "MPLCONFIGDIR=%POSE_RUNTIME%\matplotlib"
set "YOLO_CONFIG_DIR=%POSE_RUNTIME%\ultralytics"
set "UV_CACHE_DIR=%POSE_RUNTIME%\uv-cache"
set "UV_PYTHON_INSTALL_DIR=%POSE_RUNTIME%\cpython"
set "UV_PYTHON_BIN_DIR=%POSE_RUNTIME%\python-bin"
set "UV_NO_CONFIG=1"
set "TEMP=%POSE_RUNTIME%\tmp"
set "TMP=%TEMP%"
if not exist "%TEMP%" mkdir "%TEMP%" || goto failed
if not exist "%MPLCONFIGDIR%" mkdir "%MPLCONFIGDIR%" || goto failed

if not exist "%POSE_PYTHON%" goto setup_pose
if exist "%POSE_ENV%\.ready" goto setup_ppe

:setup_pose
call :get_uv || goto failed
echo Setting up Python and MediaPipe inside this project...
if not exist "%POSE_PYTHON%" (
    "%POSE_UV%" venv --python 3.12 --managed-python "%POSE_ENV%" || goto failed
)
"%POSE_UV%" pip install --python "%POSE_PYTHON%" --only-binary :all: --requirement requirements-pose.txt || goto failed
"%POSE_PYTHON%" -IB -c "from mediapipe.tasks.python.vision import PoseLandmarker" || goto failed
type nul > "%POSE_ENV%\.ready" || goto failed

:setup_ppe
if defined POWERSAFE_PPE_PYTHON goto models
call :prepare_ppe
if errorlevel 1 (
    echo PPE setup incomplete. Playback and pose are available. Restart with internet access to retry PPE setup.
) else (
    set "POWERSAFE_PPE_PYTHON=%PPE_PYTHON%"
)

:models
if defined POWERSAFE_PPE_PYTHON (
    "%POWERSAFE_PPE_PYTHON%" -EBs fetch-ppe-models.py
    if errorlevel 1 echo Some PPE models are unavailable. See models/README.md and restart after restoring them.
)

:run
if "%~1"=="" (
    "%POSE_PYTHON%" -EBs pose_server.py --open
) else (
    "%POSE_PYTHON%" -EBs pose_server.py %*
)
if errorlevel 1 goto failed
exit /b 0

:prepare_ppe
if exist "%PPE_PYTHON%" if exist "%PPE_ENV%\.ready" (
    fc.exe /b "requirements-ppe.txt" "%PPE_ENV%\.ready" >nul 2>nul
    if not errorlevel 1 exit /b 0
)
echo Setting up Python and the PPE dependencies inside this project...
call :get_uv || exit /b 1
if not exist "%PPE_PYTHON%" (
    "%POSE_UV%" venv --python 3.12 --managed-python "%PPE_ENV%" || exit /b 1
)
"%POSE_UV%" pip install --python "%PPE_PYTHON%" --only-binary :all: ^
    --find-links https://download.pytorch.org/whl/cpu/torch/ ^
    --find-links https://download.pytorch.org/whl/cpu/torchvision/ ^
    --requirement requirements-ppe.txt || exit /b 1
"%PPE_PYTHON%" -IB -c "import cv2; import torch; import torchvision; from ultralytics import YOLO" || exit /b 1
copy /y /b "requirements-ppe.txt" "%PPE_ENV%\.ready" >nul || exit /b 1
exit /b 0

:get_uv
set "POSE_UV_DIR=%POSE_RUNTIME%\uv-x86_64-pc-windows-msvc"
set "POSE_UV=%POSE_UV_DIR%\uv.exe"
if exist "%POSE_UV%" exit /b 0
if not exist "%POSE_UV_DIR%" mkdir "%POSE_UV_DIR%" || exit /b 1
set "POSE_ARCHIVE=%TEMP%\uv-x86_64-pc-windows-msvc.zip"
echo Downloading the local setup tool...
curl.exe --fail --location --retry 2 --connect-timeout 15 --max-time 180 "https://github.com/astral-sh/uv/releases/download/0.11.8/uv-x86_64-pc-windows-msvc.zip" --output "%POSE_ARCHIVE%" || exit /b 1
tar.exe -xf "%POSE_ARCHIVE%" -C "%POSE_UV_DIR%" || exit /b 1
if not exist "%POSE_UV%" if exist "%POSE_UV_DIR%\uv-x86_64-pc-windows-msvc\uv.exe" move /y "%POSE_UV_DIR%\uv-x86_64-pc-windows-msvc\uv.exe" "%POSE_UV%" >nul
if not exist "%POSE_UV%" exit /b 1
del /q "%POSE_ARCHIVE%"
exit /b 0

:unsupported
echo This launcher supports Windows 10 or 11 on x64 PCs.
pause
exit /b 1

:failed
echo PowerSafe AI could not start. Check the error above.
echo First-time setup needs access to GitHub, PyPI, and download.pytorch.org.
pause
exit /b 1
