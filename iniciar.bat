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
python -m app.lanzar
pause
