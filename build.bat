@echo off
cd /d %~dp0
pip install -r requirements.txt pyinstaller
pyinstaller --onefile --windowed --name 地積測量図XMLメーカー --add-data "chiseki\xsd;xsd" --collect-all ezdxf --collect-all pymupdf chiseki\app.py
pause
