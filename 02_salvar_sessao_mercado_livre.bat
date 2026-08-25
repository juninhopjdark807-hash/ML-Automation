@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo ERRO: ambiente virtual .venv nao encontrado.
    echo Execute primeiro preparar_ambiente.bat.
    pause
    exit /b 1
)

".venv\Scripts\python.exe" mercado_livre_session.py
pause
