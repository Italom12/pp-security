@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo Rode primeiro o instalar.bat.
    pause
    exit /b 1
)
echo === PP Security - testes automaticos ===
".venv\Scripts\python.exe" -m unittest discover -s tests -t . -v
if errorlevel 1 (
    echo.
    echo ALGUM TESTE FALHOU. Copie as mensagens acima e envie para analise.
) else (
    echo.
    echo Todos os testes passaram.
)
pause
