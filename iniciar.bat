@echo off
rem Doble clic para actualizar y arrancar el agente de trading
cd /d "%~dp0"
echo === Actualizando el codigo ===
git pull
echo === Instalando dependencias ===
python -m pip install -q -r requirements.txt
echo === Revisando la configuracion (.env) ===
python -m agente.preparar_env
echo === Arrancando el agente (no cierres esta ventana) ===
echo Cuando veas "Uvicorn running", el panel estara en http://localhost:8000
rem Abre el navegador a los 15 segundos, cuando el servidor ya ha cargado los precios
start "" /b cmd /c "timeout /t 15 /nobreak >nul & start http://localhost:8000"
python -m uvicorn app.server:app
pause
