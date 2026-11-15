@echo off
chcp 65001 >nul
cd /d "%~dp0"

echo === APK ===
if exist "..\app\build\outputs\apk\release\app-release.apk" (
  copy /Y "..\app\build\outputs\apk\release\app-release.apk" "ScreenCastTV.apk" >nul
) else if exist "..\сборки\ScreenCastTV.apk" (
  copy /Y "..\сборки\ScreenCastTV.apk" "ScreenCastTV.apk" >nul
)

if not exist "ScreenCastTV.apk" (
  echo Нет ScreenCastTV.apk. Сначала соберите APK: gradlew assembleRelease
  pause
  exit /b 1
)

echo === зависимости ===
py -3 -m pip install -q pyinstaller soundcard numpy tkinterdnd2
if errorlevel 1 python -m pip install -q pyinstaller soundcard numpy tkinterdnd2

echo === сборка exe ===
py -3 -m PyInstaller --noconfirm --clean ScreenCastTV.spec
if errorlevel 1 python -m PyInstaller --noconfirm --clean ScreenCastTV.spec
if errorlevel 1 (
  echo Сборка не вышла.
  pause
  exit /b 1
)

if not exist "dist\ScreenCastTV.exe" (
  echo dist\ScreenCastTV.exe не появился.
  pause
  exit /b 1
)

mkdir "..\сборки\Windows" 2>nul
copy /Y "dist\ScreenCastTV.exe" "ScreenCastTV.exe" >nul
copy /Y "dist\ScreenCastTV.exe" "..\сборки\Windows\ScreenCastTV.exe" >nul
copy /Y "dist\ScreenCastTV.exe" "..\сборки\ScreenCastTV.exe" >nul
copy /Y "ScreenCastTV.apk" "..\сборки\ScreenCastTV.apk" >nul
copy /Y "ScreenCastTV.apk" "..\сборки\Windows\ScreenCastTV.apk" >nul

echo.
echo Готово: windows-sender\ScreenCastTV.exe
echo Внутри exe есть APK. FFmpeg скачается сам при первой трансляции.
pause
