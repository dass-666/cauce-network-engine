@echo off
rem Cauce E14: abre el panel (una ventana, sin terminal). Si no hay pythonw, usa python.
setlocal
cd /d "%~dp0"
where pyw >nul 2>nul && (start "" pyw -3 cauce_panel.pyw & exit /b 0)
where pythonw >nul 2>nul && (start "" pythonw cauce_panel.pyw & exit /b 0)
python cauce_panel.pyw
