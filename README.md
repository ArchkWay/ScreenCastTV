# ScreenCastTV

Трансляция экрана Windows на Android TV / Google TV по Wi‑Fi и копирование файлов на телевизор.

Две части:

- приложение на ТВ (`com.screencast.tv`)
- программа на Windows (`windows-sender`)

Личных данных и домашних IP в коде нет. Адрес телевизора находится в сети или вводится вручную и хранится только на компьютере пользователя (`%LOCALAPPDATA%\ScreenCastTV`).

## Что умеет

- трансляция рабочего стола на ТВ, звук компьютера
- широкий монитор без растягивания (чёрные полосы)
- установка APK на ТВ через ADB
- копирование файлов с ПК (кнопка или перетаскивание)
- просмотр видео / фото / музыки на ТВ
- удаление файлов на ТВ
- показ свободного места на телевизоре

## Готовый файл Windows

Соберите один `ScreenCastTV.exe` (внутри уже есть APK):

```bat
windows-sender\build_exe.bat
```

Результат: `сборки\Windows\ScreenCastTV.exe`.

FFmpeg и ADB при первом запуске скачиваются в `%LOCALAPPDATA%\ScreenCastTV`.

Или без сборки exe:

```bat
windows-sender\start.bat
```

Нужны Python 3, пакеты из `windows-sender\requirements.txt`, на ТВ — отладка по сети.

## Сборка APK

Android Studio / Gradle, JDK 17:

```bat
gradlew.bat assembleRelease
```

APK: `app\build\outputs\apk\release\app-release.apk`

## Порты

| Назначение | Порт |
|---|---|
| Видеопоток MPEG-TS | 4789 |
| Поиск ТВ | 4791 |
| Звук loopback → FFmpeg | 4792 |
| ADB | 5555 |
