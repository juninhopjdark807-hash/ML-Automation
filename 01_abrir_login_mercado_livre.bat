@echo off
setlocal
cd /d "%~dp0"

set "CHROME=%ProgramFiles%\Google\Chrome\Application\chrome.exe"
if not exist "%CHROME%" set "CHROME=%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe"
if not exist "%CHROME%" set "CHROME=%LocalAppData%\Google\Chrome\Application\chrome.exe"

if not exist "%CHROME%" (
    echo ERRO: Google Chrome nao foi encontrado.
    pause
    exit /b 1
)

if not exist "data\chrome_login_profile" mkdir "data\chrome_login_profile"

set "PORT=9222"
set "PROFILE=%CD%\data\chrome_login_profile"

start "Mercado Livre - Login" "%CHROME%" --user-data-dir="%PROFILE%" --remote-debugging-port=%PORT% --no-first-run --no-default-browser-check "https://www.mercadolivre.com.br/afiliados/hub?is_affiliate=true#menu-user"

echo.
echo Chrome normal foi iniciado com um perfil EXCLUSIVO da aplicacao.
echo.
echo 1. Faca o login normalmente.
echo 2. Resolva o CAPTCHA normalmente, se aparecer.
echo 3. Entre no Hub de Afiliados e confirme que o catalogo esta visivel.
echo 4. NAO feche o Chrome.
echo.
echo Depois execute:
echo    02_salvar_sessao_mercado_livre.bat

echo.
pause
