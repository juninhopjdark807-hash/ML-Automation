@echo off
setlocal EnableExtensions
title Pinterest Automation

cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo Ambiente virtual nao encontrado.
    echo Execute primeiro o arquivo preparar_ambiente.bat
    echo.
    pause
    exit /b 1
)

echo Iniciando Pinterest Automation...
echo.

".venv\Scripts\python.exe" -m streamlit run app.py

echo.
echo A aplicacao foi encerrada.
pause
