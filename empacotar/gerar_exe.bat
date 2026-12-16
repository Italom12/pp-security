@echo off
setlocal
rem Gera o programa (.exe) e, se o Inno Setup 6 estiver instalado, o instalador.
rem Precisa do instalar.bat rodado antes (cria a .venv e baixa os modelos de IA).
cd /d "%~dp0.."
set PY=.venv\Scripts\python.exe
if not "%PPSEC_PY%"=="" set PY=%PPSEC_PY%
if not exist "%PY%" (
    echo Rode primeiro o instalar.bat.
    pause
    exit /b 1
)

rem "gerar_exe.bat sem_licenca": edição com tudo liberado, sem pedir licença.
set PPSEC_SEM_LICENCA=
set ISS_EDICAO=
if /i "%~1"=="sem_licenca" (
    set PPSEC_SEM_LICENCA=1
    set ISS_EDICAO=/DSemLicenca
    echo *** Edicao SEM LICENCA: tudo liberado ***
)

echo === Preparando ===
"%PY%" -m pip install --quiet pyinstaller pefile || goto :erro
"%PY%" empacotar\gerar_icone.py || goto :erro
rem Garante os modelos de placa no cache (o instalador leva uma copia).
"%PY%" -c "from ppsecurity.ai import plates; plates.shared()" || echo AVISO: modelos de placa nao carregados.

echo === Gerando o programa ===
"%PY%" -m PyInstaller --noconfirm --clean --distpath empacotar\dist --workpath empacotar\build empacotar\pp_security.spec || goto :erro

echo === Ponte para Windows 10 antigo (1507-1607) ===
"%PY%" empacotar\ponte\aplicar_ponte.py "empacotar\dist\PP Security\_internal" || goto :erro

echo === Conferindo compatibilidade com Windows 10/11 ===
"%PY%" empacotar\conferir_windows10.py "empacotar\dist\PP Security" || goto :erro

echo === Copiando modelos de IA ===
set DEST=empacotar\dist\PP Security\models
if not exist "%DEST%" mkdir "%DEST%"
copy /y models\*.onnx "%DEST%\" >nul
copy /y models\*.json "%DEST%\" >nul
copy /y models\*.md "%DEST%\" >nul
if exist "%USERPROFILE%\.cache\fast-plate-ocr" xcopy /e /i /y /q "%USERPROFILE%\.cache\fast-plate-ocr" "%DEST%\alpr\fast-plate-ocr" >nul
if exist "%USERPROFILE%\.cache\open-image-models" xcopy /e /i /y /q "%USERPROFILE%\.cache\open-image-models" "%DEST%\alpr\open-image-models" >nul

for /f "usebackq delims=" %%v in (`call "%PY%" -c "import ppsecurity; print(ppsecurity.__version__)"`) do set VER=%%v
set ISCC=
if exist "%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe" set ISCC=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe
if exist "%ProgramFiles%\Inno Setup 6\ISCC.exe" set ISCC=%ProgramFiles%\Inno Setup 6\ISCC.exe
if exist "%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe" set ISCC=%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe
if "%ISCC%"=="" (
    echo.
    echo Programa gerado em empacotar\dist\PP Security\PP Security.exe
    echo Inno Setup 6 nao encontrado: o instalador .exe nao foi gerado.
    echo Para levar a outro PC, copie a pasta "empacotar\dist\PP Security" inteira.
    pause
    exit /b 0
)
echo === Gerando o instalador ===
"%ISCC%" /DAppVersion=%VER% %ISS_EDICAO% empacotar\instalador.iss || goto :erro
echo.
echo Instalador gerado em empacotar\saida
pause
exit /b 0

:erro
echo.
echo Ocorreu um erro. Veja a mensagem acima.
pause
exit /b 1
