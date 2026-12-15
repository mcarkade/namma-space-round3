@echo off
setlocal EnableExtensions DisableDelayedExpansion
set "kit=%~dp0"
set "source=%~f1"
if not defined source set "source=%kit%incoming"
if not "%~2"=="" goto usage
if not exist "%source%\." goto usage
if "%source:~-1%"=="\" set "source=%source:~0,-1%"

echo Namma Space - Prepare a copy of the camera recordings
echo Keep the originals. Only videos directly inside the folder are included.
python -c "import sys,numpy,shutil; sys.exit(0 if sys.version_info>=(3,11) and all(shutil.which(n) for n in ('ffmpeg','ffprobe')) else 1)" >nul 2>&1
if errorlevel 1 (
  echo This shortcut needs Python 3.11 or later, NumPy, FFmpeg and FFprobe on PATH.
  echo Use the prepared laptop or follow Capture SOP page 3.
  goto failed
)
python -c "import hashlib,sys,pathlib; k=pathlib.Path(sys.argv[1]); entries=dict(line.split()[::-1] for line in (k/'SHA256SUMS').read_text().splitlines() if line.strip()); sys.exit(0 if all(hashlib.sha256((k/n).read_bytes()).hexdigest()==entries.get(n) for n in ('code.zip','run_zip.sh')) else 1)" "%kit%."
if errorlevel 1 (
  echo Check code.zip, run_zip.sh and SHA256SUMS. Copy the complete kit together.
  goto failed
)

set "work=%source% - prepared"
set /a n=1
:choose
if not exist "%work%" goto prepare
set /a n+=1
set "work=%source% - prepared %n%"
goto choose

:prepare
echo Working folder: "%work%"
mkdir "%work%" || goto failed
python -m zipfile -e "%kit%code.zip" "%work%" || goto failed
echo.
echo 1. Identify each walk. Enter skip for an unwanted clip.
python "%work%\namma_space\pipeline\ingest.py" "%source%" --field "%work%\field" --guide || goto failed
echo.
echo 2. Reading each accepted video to the end.
python "%work%\namma_space\pipeline\takecheck.py" "%work%\field\videos" --stock --decode || goto failed
echo.
echo 3. Packing the verified copies.
python "%work%\namma_space\setup\prepare_venue.py" "%kit%code.zip" "%work%\field" "%work%\venue.zip" || goto failed
python -c "import hashlib,pathlib,shutil,sys; w=pathlib.Path(sys.argv[1]); shutil.copyfile(sys.argv[2],w/'run_zip.sh'); (w/'venue.sha256').write_text(''.join(hashlib.file_digest((w/n).open('rb'),'sha256').hexdigest()+'  '+n+'\n' for n in ('venue.zip','run_zip.sh')),encoding='ascii',newline='\n')" "%work%" "%kit%run_zip.sh" || goto failed
echo.
echo Saved venue.zip, run_zip.sh and venue.sha256 in:
echo "%work%"
echo This checks files only. Check the map on the GPU and follow the handover instructions.
echo Keep the field folder for review. Nothing was uploaded.
pause
exit /b 0

:usage
echo Copy the original videos into one folder on a laptop or SSD.
echo Drag that folder onto this shortcut, or put the clips in incoming beside it.
echo Allow room for two more copies on the same drive.
:failed
echo Preparation stopped. Do not submit an incomplete folder. Originals are unchanged.
pause
exit /b 1
