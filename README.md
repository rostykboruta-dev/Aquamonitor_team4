# АкваМонітор

Моніторинг і короткостроковий прогноз рівня води в річці.
Дані — USGS Water Data API (пост 01646500, Потомак), рівень у метрах.

## Склад команди і ротація ролей

| № | Студент | Тиж. 1 | Тиж. 2 | Тиж. 3 | Тиж. 4 | Тиж. 5 | Тиж. 6 | Тиж. 7 | Тиж. 8 |
|:-:|:--------|:------:|:------:|:------:|:------:|:------:|:------:|:------:|:------:|
| 1 | Борута Ростислав   | A   | B   | C   | D+E | A    | B    | C    | D, E |
| 2 | Антоняк Констянтин | B   | C   | D+E | A   | B    | C    | D, E | A    |
| 3 | Бачинський Олег    | C   | D+E | A   | B   | C    | D, E | A    | B    |
| 4 | Казбан Сергій      | D+E | A   | B   | C   | D, E | A    | B    | C    |

Нас четверо, тому на тижнях 1–4 ролі D і E були об'єднані (D+E). На тижнях 5–8 вони окремі —
зі своїми пунктами переліку й HANDOVER-файлами, — але щотижня обидві тримає одна людина (D, E).
Коло лишається тим самим, тож на тижнях 5–8 кожен побуває в усіх ролях і один раз тримає D і E.

## Встановлення (Python 3.11+)

```bash
python -m venv .venv
```

Активація: PowerShell — `.venv\Scripts\Activate.ps1`, Git Bash — `source .venv/Scripts/activate`, Linux і macOS — `source .venv/bin/activate`.

Одна команда ставить пакет разом із numpy, pandas і matplotlib:

```bash
pip install .
```

Для розробки — ті самі версії, з якими проходять тести й CI, і пакет у режимі редагування:

```bash
pip install -r requirements.txt
pip install -e .
```

## Як запустити демонстрацію

Потрібні Windows, Python 3.11+ і доступ до інтернету для встановлення залежностей
та завантаження даних USGS. У PowerShell відкрий папку проєкту й виконай:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install .
aquamonitor-gui
```

Після першого встановлення команда `aquamonitor-gui` відкриває вікно з активованого
середовища.

1. Вибери станцію `01646500` (Потомак) і залиш стандартний період або вкажи свої дати.
2. Натисни **Load** й дочекайся графіка рівня води.
3. Вибери горизонт, наприклад 12 годин, і натисни **Forecast**. На графіку з'явиться
   прогноз, а за наявності обох меж — довірча смуга.

## Тести

```bash
python run_tests.py
```

Або стандартно: `python -m unittest discover -s tests`.

## Jupyter-звіт

Встановіть пакет (`pip install -e .`) та JupyterLab (`pip install jupyterlab`),
запустіть `jupyter lab` із кореня проєкту й відкрийте `notebooks/report.ipynb`.
Звіт використовує локальний зразок USGS і не потребує мережі для отримання даних.
Експортовані таблиці точності моделей і часу ковзних статистик зберігаються в
`notebooks/output/`; каталог можна змінити змінною `AQUAMONITOR_REPORT_DIR`.

## Команди

```bash
aquamonitor fetch --site 01646500 --period P2D --out data.json
aquamonitor report --input data.json --group-by day --plot levels.png
aquamonitor forecast --input data.json --horizon 12 --plot forecast.png
```

- `fetch` — завантажує рівень води з USGS у JSON-файл;
- `report` — очищує дані й друкує зведення за добу, тиждень чи місяць; `--plot` зберігає гістограму рівнів;
- `forecast` — заповнює пропуски й будує наївний прогноз на `--horizon` годин; `--plot` зберігає графік «факт + прогноз».

Без інтернету можна взяти зразок з репозиторію: `--input tests/data/usgs_sample.json`.
Помилки (немає файлу, зіпсований JSON, неправильний горизонт) дають повідомлення `Error: ...` і код 1. Журнал — `aquamonitor.log`.


## Архітектура

Пакет побудований за шарами з односпрямованими залежностями зверху вниз (перевіряється тестами через `ast`):

- **presentation** (`cli.py`, `ui.py`, `notebooks/report.ipynb`) — CLI, вікно та Jupyter-звіт;
- **application** (`services.py`) — наскрізні сценарії (`load_series`, `fetch_to_file`, `run_forecast`, `build_report`), спільні для CLI, GUI та Jupyter-звіту;
- **logic** (`dataio.py`, `core.py`, `analytics.py`) — завантаження й очищення даних, інтерполяція, прогноз і агрегації;
- **model** (`domain.py`) — сутності предметної області (`Observation`, `Series`, `Sensor`, `ForecastResult`) та ієрархія винятків `HydroError`;
- **cross-cutting** (`infra.py`) — конфігурація `AppConfig`, логування й декоратори `@log_call`, `@timed` (не імпортує жодного модуля пакета).


## Структура

```
src/aquamonitor/  domain.py dataio.py core.py analytics.py services.py cli.py ui.py infra.py __main__.py
data/             приклади даних для роботи без мережі
notebooks/        Jupyter-звіт
tests/            test_<модуль>.py, data/ — зразок відповіді USGS
docs/             spec.md (інтерфейси), HANDOVER-A..E.md (журнали передачі)
run_tests.py      запуск усіх тестів
```
