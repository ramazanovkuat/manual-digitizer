# Ручная оцифровка ГИС

Локальный редактор каротажных планшетов. Поддерживает разметку кривых, смену шкал, текстовые пометки, указание направления, проверку скважины и экспорт.

## Запуск

Python 3.11 или новее. Текущая структура проекта предполагает расположение папок следующим образом.

```text
projects/
  wells-editor/
    manual-digitizer/
    .venv-pylog/
  digitalization/
    скважины_25/
      Пример 1/
        1 (1).jpg
```

Сканирование каталога использует папки скважин, названия которых заканчиваются на « 1». Поддерживаются JPG, JPEG, PNG, TIF и TIFF. Путь к сканам задан переменной SOURCE в server.py.

Из папки manual-digitizer выполните следующие команды.

```sh
python3 -m venv ../.venv-pylog
../.venv-pylog/bin/python -m pip install -r requirements.txt
../.venv-pylog/bin/python server.py
```

Откройте http://127.0.0.1:8784/. На macOS для последующих запусков доступен файл «Запустить.command».

## Состав

- index.html содержит интерфейс редактора.
- server.py обслуживает запросы и хранение проектов.
- well_review.py, well-review.html и well-review.js реализуют проверку скважины.
- review.html и review-plot.js показывают результаты оцифровки.
- export-center.html содержит интерфейс экспорта.
- curve-interpolation.js содержит интерполяцию.
- continuation.py и ensemble_trace.py содержат вспомогательную трассировку.

## Локальные данные и модели

Репозиторий содержит исходный код редактора. Сканы находятся в каталоге digitalization. Разметка хранится в projects/, выровненные изображения в rectified/, состояние проверки в well-review-state/. Эти каталоги и deleted-sheets.json исключены из Git.

Автоматическая трассировка имеет дополнительные зависимости. pyLogDigitizer используется из соседней папки external/pyLogDigitizer и должен быть установлен в окружение. Исходный проект доступен по адресу https://github.com/GeoLarryLai/pyLogDigitizer.

Режимы нейросетевой трассировки используют веса в experiments/pylogdigitizer, а ансамбли ROGII используют модули из соседних src/ и experiments/. Для этих режимов нужны соответствующие локальные модули и модели. В этот репозиторий включён код интеграции с ними.

## Проверка

```sh
../.venv-pylog/bin/python -m unittest test_well_review.py
```
