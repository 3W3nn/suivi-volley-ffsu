@echo off
rem Double-clic : telecharge les donnees MySportU, regenere la page et l'ouvre.
chcp 65001 >nul
cd /d "%~dp0"
python volley_dashboard.py
if errorlevel 1 pause
