@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo ERRO: .venv nao encontrada.
    echo Este teste deve ser colocado na raiz do projeto PinterestAutomation.
    pause
    exit /b 1
)

.venv\Scripts\python.exe salvar_sessao_ml.py
pause
