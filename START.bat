@echo off
chcp 65001 >nul
cd /d "%~dp0"
where py >nul 2>nul && (set PY=py -3) || (set PY=python)
%PY% --version >nul 2>nul
if errorlevel 1 (
  echo Chua tim thay Python 3. Cai tu https://www.python.org/downloads/windows/ va chon "Add Python to PATH".
  pause & exit /b 1
)
if not exist .venv (
  echo Tao moi truong ao va cai thu vien...
  %PY% -m venv .venv || (pause & exit /b 1)
  .venv\Scripts\python -m pip install -q -r requirements.txt || (pause & exit /b 1)
)
if not exist .env (
  echo Lan dau chay: tao file .env voi khoa ngau nhien.
  copy .env.example .env >nul
)
.venv\Scripts\python -c "from studio import config; config.ensure_local_env()"
findstr /b /c:"ADMIN_PASSWORD=" .env | findstr /v /c:"ADMIN_PASSWORD=$" >nul
if errorlevel 1 (
  echo.
  echo Hay mo file .env va dien ADMIN_PASSWORD (it nhat 8 ky tu), sau do chay lai START.bat.
  notepad .env
  pause & exit /b 1
)
start "" http://localhost:8765
.venv\Scripts\python -m studio
pause
