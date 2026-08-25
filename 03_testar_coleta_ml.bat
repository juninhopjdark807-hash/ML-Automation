@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo ERRO: .venv nao encontrada.
    pause
    exit /b 1
)

if not exist "data\mercado_livre_storage.json" (
    echo ERRO: sessao nao encontrada.
    echo Execute primeiro 01_login_chrome.bat e 02_salvar_sessao.bat
    pause
    exit /b 1
)

.venv\Scripts\python.exe test_coleta_ml.py
pause
