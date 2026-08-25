@echo off
setlocal EnableExtensions
title ML Automation - Painel Desktop
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo ERRO: ambiente virtual .venv nao encontrado.
    echo Execute primeiro preparar_ambiente.bat.
    echo.
    pause
    exit /b 1
)

".venv\Scripts\python.exe" automation_desktop.py

if errorlevel 1 (
    echo.
    echo A interface foi encerrada com erro.
    pause
)
