@echo off
setlocal
cd /d "%~dp0"
echo === PP Security - instalacao ===

where python >nul 2>nul
if errorlevel 1 (
    echo Python nao encontrado. Instale o Python 3.12 64-bit e marque "Add python.exe to PATH".
    pause
    exit /b 1
)

if not exist ".venv" (
    echo Criando ambiente virtual...
    python -m venv .venv || goto :erro
)

echo Instalando dependencias...
".venv\Scripts\python.exe" -m pip install --upgrade pip || goto :erro
".venv\Scripts\python.exe" -m pip install -r requirements.txt || goto :erro

echo.
echo Baixando os modelos de IA (facial, placas, pessoas/veiculos)...
".venv\Scripts\python.exe" -m ppsecurity.ai.models
if errorlevel 1 echo AVISO: algum modelo de IA nao foi baixado. Rode o instalar.bat de novo com internet.

echo.
echo Instalacao concluida.
pause
exit /b 0

:erro
echo.
echo Ocorreu um erro na instalacao. Veja a mensagem acima.
pause
exit /b 1
