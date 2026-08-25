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
    echo AVISO: nao foi possivel instalar o Chromium automaticamente.
    echo O aplicativo principal continuara disponivel, mas os testes Playwright exigirao uma instalacao posterior.
)
if errorlevel 1 (
    echo.
    echo ERRO: falha ao instalar as dependencias.
    echo.
    echo Verifique sua conexao com a internet e tente novamente.
    pause
    exit /b 1
)

echo.
echo [5/5] Inicializando banco de dados...
".venv\Scripts\python.exe" -c "from src.database import init_db; init_db(); print('Banco inicializado com sucesso.')"
if errorlevel 1 (
    echo.
    echo AVISO: nao foi possivel inicializar o banco automaticamente.
    echo O aplicativo tentara inicializa-lo ao iniciar.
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
echo Para iniciar a aplicacao, execute:
echo.
echo     iniciar.bat
echo.
echo Este script nao requer privilegios de administrador.
echo.
pause
exit /b 0
