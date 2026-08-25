@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo ERRO: ambiente virtual .venv nao encontrado.
    echo Execute primeiro preparar_ambiente.bat.
    pause
    exit /b 1
)

if not exist "data\mercado_livre_storage.json" (
    echo ERRO: sessao do Mercado Livre nao encontrada.
    echo Execute primeiro:
    echo   01_abrir_login_mercado_livre.bat
    echo   02_salvar_sessao_mercado_livre.bat
    pause
    exit /b 1
)

".venv\Scripts\python.exe" mercado_livre_collector.py
pause
