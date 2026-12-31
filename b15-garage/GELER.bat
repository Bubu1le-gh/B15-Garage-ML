@echo off
cd /d "%~dp0"
set PY=python
where py >nul 2>nul && set PY=py -3
%PY% run_local.py --freeze
if errorlevel 1 echo Il y a eu un probleme : copiez le texte ci-dessus.
pause
