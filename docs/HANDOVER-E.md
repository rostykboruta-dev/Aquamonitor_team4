# Handover Document — Role E (CLI & Infrastructure)

---

## Тиждень 1
**Date:** 2026-10-12  
**Author:** Казбан Сергій

## 1. Зроблено
* Створено модуль `src/aquamonitor/cli.py` із використанням стандартного модуля `argparse`.
* Реалізовано структурований інтерфейс командного рядка з підкомандами `fetch`, `forecast` та `report`, а також обов'язковими й додатковими аргументами (`--input`, `--sensor`, `--window`, `--config`).
* Реалізовано функцію `load_config(config_path)`, яка підтримує парсинг файлів конфігурації у форматах `.json` та `.ini`.
* Написано та успішно запущено юніт-тести в `tests/test_cli.py`.
## 2. Не зроблено
* Декоратор заміру часу виконання `@timed` у `src/aquamonitor/infra.py`.
* Функція налаштування логування `setup_logging()`.
* Підключення бізнес-логіки обробки даних із модулів `dataio.py`, `core.py` та `analytics.py` до команд CLI (наразі виводяться інформаційні повідомлення).

## 3. Ухвалені рішення
* Шлях до файлу конфігурації за замовчуванням встановлено як `config.json`.
* Якщо файл конфігурації відсутній, програма виводить попередження та повертає порожній словник `{}` замість аварійного завершення.
* Для непідтримуваних розширень файлів конфігурації викидається `ValueError`.

## 4. Проблеми
* При поверненні порожнього словника конфігурації інші модулі повинні мати значення за замовчуванням для всіх критичних параметрів.

## 5. Далі
* Зв'язати команди CLI (`fetch`, `forecast`, `report`) із реальним функціоналом завантаження даних, аналізу та створення звітів.
* Реалізувати модулі `timed` та `setup_logging` у `infra.py`.

## 6. Обережно
* Під час розширення CLI зберігайте структуру підкоманд відповідно до `spec.md`.
* Під час тестування CLI через `unittest` ізолюйте `sys.argv` за допомогою `patch("sys.argv", ...)` для уникнення конфліктів із параметрами запускника тестів.

## 7. Як запустити
1. Переконайтеся, що ви перебуваєте в корені репозиторію та активовано віртуальне середовище (`.venv`).
2. Запустіть тести CLI через `unittest` у **Git Bash**:
   ```bash
   PYTHONPATH=src python -m unittest tests/test_cli.py
   ```

---

# Тиждень 2
**Date:** 2026-10-20  
**Author:** Бачинський Олег  

## 1. Зроблено
* **CLI інтеграція з модулями**:
  * Реалізовано команду `fetch --site --period --out`.
  * Реалізовано команду `report --input [--sensor] [--group-by]`.
  * Реалізовано команду `forecast --input [--sensor] [--horizon]` (горизонт у годинах).
* **Обробка помилок та логування (`infra.py`)**:
  * Помилки дають `Error: ...` і код `1` без трейсбека.
  * Реалізовано декоратори `@timed`, `@log_call` (помилка з трейсбеком) та функцію `setup_logging` у файл `aquamonitor.log`.
* **Робота з конфігурацією**:
  * Конфіг реально використовується (period, group_by, horizon), аргумент має пріоритет.
  * `load_config` перенесено в `try`. INI читається із секції `[aquamonitor]`. JSON, що не є об'єктом, дає `ValueError`.
* **Тестування**:
  * Переписано `test_cli.py`, додано новий `test_infra.py`; усього 134, усі зелені.

## 2. Не зроблено
* Декоратори `@retry`, `@cached`.
* `level_range` з конфігу.

## 3. Проблеми
* `matplotlib` є в `requirements.txt`, але не в `dependencies` у `pyproject.toml`.
* `setup_logging` налаштовує кореневий логер.
* Декоратори без `ParamSpec`, тому сигнатури втрачаються для `mypy`.

## 4. Обережно
* У тестах патчіть `aquamonitor.cli.setup_logging`, інакше з'явиться `aquamonitor.log`.

## 5. Як запустити
1. Переконайтеся, що ви перебуваєте в корені репозиторію та активовано віртуальне середовище (`.venv`).
2. Встановіть пакет у режимі розробки:
```bash
   pip install -e . && python -m unittest discover -s tests && aquamonitor report --input tests/data/usgs_sample.json
   ```

---

## Тиждень 3
**Date:** 2026-11-01
**Author:** Антоняк Констянтин

## 1. Зроблено
* `report --plot FILE` зберігає гістограму рівнів, `forecast --plot FILE` — графік «факт + прогноз»; помилка запису (наприклад, немає папки) дає `Error` і код 1.
* Пункт 3 переліку: скрипт `run_tests.py` запускає всі тести з будь-якої папки й без `pip install -e .`; README з нумерацією студентів, ротацією, встановленням, командами й правилами.
* Тести CLI більше не створюють `aquamonitor.log`: `setup_logging` у `test_cli.py` замінено заглушкою.
* Стиль: довгі рядки в `cli.py`, `test_cli.py`, `test_infra.py` розбиті до 100 символів, у файлах ролі E додано перенос рядка в кінці.
* `forecast` друкує таблицю RMSE/MAE/MAPE/R2: відкладає останні `--horizon` годин і оцінює на них наївний прогноз через `evaluate_forecast` ролі C. Якщо даних не більше, ніж горизонт, прогноз друкується з приміткою, без помилки. Мітки часу прогнозу беруться з `forecast_timestamps`, власний підрахунок кроку прибрано.
* 5 нових тестів CLI (`--plot` для `report` і `forecast`, папка, якої немає, метрики, замалий файл).

## 2. Не зроблено
* `@retry(n)`, `@cached`, `level_range` з конфігурації.

## 3. Проблеми
* `matplotlib` є в `requirements.txt`, але не в `dependencies` у `pyproject.toml`.

## 4. Обережно
* Не прибирайте заглушку `setup_logging` у `test_cli.py`, інакше тести знову створюватимуть `aquamonitor.log` у корені.

## 5. Як запустити
```bash
python run_tests.py
aquamonitor report --input tests/data/usgs_sample.json --plot levels.png
```

---

## Тиждень 4
**Date:** 2026-12-11
**Author:** Борута Ростислав

## 1. Зроблено
* Винесено `AppConfig` (frozen dataclass зі значеннями за замовчуванням і валідацією) та `load_config` у `src/aquamonitor/infra.py`; `cli.py` тепер бере налаштування й значення за замовчуванням у довідці з `AppConfig` (PR #24).
* Створено шар `src/aquamonitor/services.py` зі сценаріями `load_series`, `fetch_to_file`, `run_forecast` (повертає `ForecastResult` із `domain.py`) і `build_report`, перенесено на них декоратори `@log_call` і `@timed` (PR #26).
* Переведено вибір підкоманд у `cli.py` на `set_defaults(handler=...)` замість ланцюжка `if`/`elif`, додано тести в `tests/test_infra.py` та `tests/test_services.py`, оновлено `README.md` описом архітектури.
* Налаштовано захист гілки `main` на GitHub (злиття лише через PR з 1 схваленням і зеленим CI).

## 2. Рефакторинг
* `cli.py` розвантажено від бізнес-логіки та прямих імпортів `core` і `dataio`: усі сценарії перенесено в `services.py`, а `cli.py` відповідає лише за `argparse` і вивід у консоль. Це усуває порушення шарів архітектури для `tests/test_architecture.py` та дозволяє перевикористати сценарії в `ui.py` у спринті 2.

## 3. Не зроблено
* Декоратори `@retry(n)` і `@cached` в `infra.py`.
* Зчитування `level_range` із конфігурації та передача в `LevelGauge`.
* Перевірка `group_by` в `AppConfig` на допустимі значення `"day"`/`"week"`/`"month"` (поки перевіряється як непорожній рядок, бо `infra.py` не може імпортувати `Period` з `analytics.py`).

## 4. Проблеми
* Локальний хелпер читання `.json`/`.log` тимчасово описаний у `services.py` (`_read_observations`), доки не злитий PR ролі B із `dataio.read_observations`. Після його злиття хелпер треба замінити на імпорт із `dataio`.

## 5. Далі
* Після злиття `dataio.read_observations` замінити тимчасовий `_read_observations` у `services.py` на імпорт.
* У спринті 2: графічний інтерфейс `ui.py` на `tkinter` із вибором поста, діапазону дат, повзунком горизонту, вбудованим графіком `FigureCanvasTkAgg` та індикатором рівня тривоги.

## 6. Обережно
* У тестах `cli.py` і `services.py` потрібно вимикати або підміняти логування (`patch("aquamonitor.cli.setup_logging")` або `logging.disable(logging.CRITICAL)`), інакше під час прогону тестів у корені створюється `aquamonitor.log` або з'являються трейсбеки від `@log_call`.

## 7. Як запустити
```powershell
python run_tests.py
aquamonitor forecast --input tests/data/usgs_sample.json --horizon 1 --plot forecast.png
```