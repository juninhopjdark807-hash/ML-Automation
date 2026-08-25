@echo off
setlocal EnableExtensions
title Pinterest Automation - Interface Streamlit Legada

cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo Ambiente virtual nao encontrado.
    echo Execute primeiro o arquivo preparar_ambiente.bat
    echo.
    pause
    exit /b 1
)

if not exist "src\__init__.py" (
    echo INTERFACE INDISPONIVEL: o pacote legado src nao existe neste checkout.
    echo Para a coleta atual, use 03_executar_coletor_mercado_livre.bat.
    echo.
    pause
    exit /b 1
)

echo Iniciando interface Streamlit legada...
echo.

".venv\Scripts\python.exe" -m streamlit run legacy_streamlit_app.py

echo.
echo A aplicacao foi encerrada.
pause
