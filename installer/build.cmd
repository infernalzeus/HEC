@echo off
rem Makes dist\HEC\HEC.exe. Needs: pip install pyinstaller openpyxl
cd /d "%~dp0.."
python -m PyInstaller --noconfirm --clean --windowed --name HEC --icon "%cd%\installer\HEC.ico" --workpath build --specpath build ^
  --add-data "%cd%\index.html;." --add-data "%cd%\icon.svg;." --add-data "%cd%\fonts;fonts" shelf.py
