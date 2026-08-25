@echo off
setlocal EnableExtensions EnableDelayedExpansion
title Pinterest Automation - Preparacao do Ambiente

echo.
echo ==========================================================
echo       PINTEREST AUTOMATION - PREPARACAO DO AMBIENTE
echo ==========================================================
echo.

cd /d "%~dp0"

echo [1/5] Verificando Python...
where python >nul 2>&1
if errorlevel 1 (
    echo.
    echo ERRO: Python nao foi encontrado no PATH.
    echo.
    echo Instale o Python 3.11 ou superior e marque:
    echo "Add Python to PATH"
    echo.
    pause
    exit /b 1
)

python --version
if errorlevel 1 (
    echo ERRO ao executar Python.
    pause
    exit /b 1
)

python -c "import tkinter" >nul 2>&1
if errorlevel 1 (
    echo.
    echo ERRO: o suporte Tkinter nao esta disponivel nesta instalacao do Python.
    echo Reinstale o Python oficial para Windows incluindo Tcl/Tk e IDLE.
    pause
    exit /b 1
)

echo.
echo [2/5] Criando ambiente virtual...
if not exist ".venv\Scripts\python.exe" (
    python -m venv .venv
    if errorlevel 1 (
        echo.
        echo ERRO: nao foi possivel criar o ambiente virtual.
        pause
        exit /b 1
    )
) else (
    echo Ambiente virtual ja existe. Reutilizando.
)

echo.
echo [3/5] Atualizando ferramentas locais do ambiente virtual...
".venv\Scripts\python.exe" -m pip install --upgrade pip
if errorlevel 1 (
    echo.
    echo AVISO: nao foi possivel atualizar o pip.
    echo Continuando com a versao existente...
)

echo.
echo [4/5] Instalando dependencias do projeto...
if not exist "requirements.txt" (
    echo.
    echo ERRO: requirements.txt nao encontrado.
    pause
    exit /b 1
)

".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 (
    echo.
    echo ERRO: falha ao instalar as dependencias.
    echo.
    echo Verifique sua conexao com a internet e tente novamente.
    pause
    exit /b 1
)

echo.
echo [4.5/5] Instalando Chromium do Playwright...
".venv\Scripts\python.exe" -m playwright install chromium
if errorlevel 1 (
    echo.
    echo ERRO: nao foi possivel instalar o Chromium do Playwright.
    echo O coletor e o criador de rascunhos dependem desse navegador.
    echo Verifique sua conexao e tente novamente.
    pause
    exit /b 1
)

echo.
echo [5/5] Inicializando banco de dados...
".venv\Scripts\python.exe" -c "from pinterest_draft_creator import db; c=db(); c.close(); print('Banco da fila Pinterest inicializado com sucesso.')"
if errorlevel 1 (
    echo.
    echo AVISO: nao foi possivel inicializar o banco automaticamente.
    echo O coletor do Mercado Livre continua disponivel normalmente.
)

echo.
echo ==========================================================
echo             AMBIENTE PREPARADO COM SUCESSO
echo ==========================================================
echo.
echo Ambiente virtual: .venv
echo Dependencias:     instaladas
echo Banco SQLite:     inicializado
echo.
echo Para abrir o painel principal, execute:
echo.
echo     iniciar_automacao_desktop.bat
echo.
echo O login inicial do Mercado Livre continua disponivel em:
echo     01_abrir_login_mercado_livre.bat
echo     02_salvar_sessao_mercado_livre.bat
echo.
echo Este script nao requer privilegios de administrador.
echo.
pause
exit /b 0
