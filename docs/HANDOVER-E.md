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

---

## Тиждень 5
**Date:** 2026-12-11
**Author:** Казбан Сергій

## 1. Зроблено
* Закрито пункт 1 спринту 2 ролі E — вікно tkinter у `ui.py` за схемою MVP (PR #36): `MainWindow` (вибір поста, дати «From» / «To», повзунок горизонту 1–48 год, кнопки «Load» і «Forecast», рядок стану, поле з результатом) і `MainPresenter`, який не знає tkinter, перевіряє введення (`parse_inputs`), завантажує дані через `services` у фоновому потоці й показує прогноз. Перевірено на живих даних USGS (2017 точок за 7 днів, прогноз на 12 год з метриками).
* Запуск вікна: команда `aquamonitor-gui` (`[project.gui-scripts]`), а `python -m aquamonitor` без аргументів відкриває вікно, з аргументами — CLI (PR #36).
* Залежності numpy, pandas і matplotlib у `pyproject.toml`, тож `pip install .` ставить усе однією командою; README оновлено (PR #34).
* Перевірка типів mypy: налаштування в `pyproject.toml` і крок у CI (PR #35).
* Таблиця ротації ролей на тижні 5–8 у README (PR #31).
* 9 нових тестів у `tests/test_ui.py` (без екрана, з `FakeView`), зокрема на погані дані введення й помилку мережі.

## 2. Рефакторинг
* Щоб mypy проходив без винятків, виправлено типи в чужих модулях без зміни логіки (PR #35): у `core.py` — функція `_value_at` для значень відомих точок в інтерполяції і власна медіана кроку в `_median_step` (`statistics.median` за типами не приймає `timedelta`, результат той самий); у `dataio.py` — `_find_spikes` зберігає пари (індекс, значення). Навіщо: перевірка типів — бонусний пункт курсу, а без цих правок CI був би червоним. Власники модулів (Бачинський, Антоняк) — рецензенти PR.
* `__main__.py` тепер вибирає вікно або CLI й імпортує tkinter лише для вікна.

## 3. Не зроблено
* Графік у вікні й панель рівня тривоги — пункт 2 спринту 2 (картка тижня 6).
* Борги спринту 1: `@retry(n)`, `@cached`, `level_range` з конфігурації; заміна тимчасового `_read_observations` у `services.py` після злиття `dataio.read_observations` (PR #37) — окрема картка тижня 6.

## 4. Проблеми
* tkinter можна викликати лише з потоку вікна: перший варіант (`root.after` з фонового потоку) падав з «main thread is not in main loop». Тепер фоновий потік кладе результат у чергу, а вікно перевіряє її через `root.after` (`thread_runner`).
* `Series.__getitem__` повертає `Observation | Series`, тож для mypy зручніше брати `list(series)[-1]`.

## 5. Далі
* Тиждень 6 (роль E): вбудувати графік «факт + прогноз» через `FigureCanvasTkAgg` і `analytics.make_time_series_figure` і додати панель рівня тривоги з кольоровим підсвічуванням на основі `Threshold` з ролі A (картка A тижня 6).
* Борги ролі E — окрема картка тижня 6.

## 6. Обережно
* `MainPresenter` не повинен імпортувати чи викликати tkinter — тоді тести працюють без екрана й у CI. Усе, що малює, — лише в `MainWindow`; `messagebox` теж тільки там.
* У тестах передавайте `run_in_background=run_now` (або залиште за замовчуванням) і фейковий `api`, щоб не ходити в мережу.
* Завантажений JSON пишеться в тимчасову теку (`aquamonitor_<site>.json`).

## 7. Як запустити
```powershell
python -m pip install -e .
python -m aquamonitor
python -m unittest tests.test_ui -v
```

---

## Тиждень 6
**Date:** 2026-12-11
**Author:** Бачинський Олег
 
## 1. Зроблено
* **Картка T6 «Борги ролі E: @retry, @cached, level_range»** (PR #49):
  * `@retry(attempts, *, delay, exceptions)` у `infra.py` — повторює виклик лише для вказаних винятків, між спробами пише попередження в лог і чекає `delay` секунд; некоректні `attempts`/`delay` дають `ValueError`.
  * `@cached` — кеш у пам'яті за позиційними й іменованими аргументами, `cache_clear()`; з нехешованими аргументами функція просто викликається без кешу. Обидва декоратори типізовані через `ParamSpec`.
  * `level_range` в `AppConfig` (JSON `[0.5, 4]` або INI `0.5, 4`); `services.make_level_gauge` створює `LevelGauge` з цим діапазоном.
  * Тимчасовий `_read_observations` у `services.py` замінено на `dataio.read_observations` (PR #37).
* **Картка T6 «Графік у вікні і панель рівня тривоги»**:
  * Праворуч від кнопок у вікні — графік `analytics.make_time_series_figure` через `FigureCanvasTkAgg`: після «Load» лише факт, після «Forecast» — факт і пунктир прогнозу.
  * Панель «Alarm level» із трьома індикаторами з кольоровим підсвічуванням (сірий — невідомо, зелений `NORMAL`, жовтий `WATCH`, помаранчевий `WARNING`, червоний `DANGER`): «Now» — рівень останнього відомого значення, «Forecast peak» — найвищої точки прогнозу, «Period» — найвищий рівень епізодів `Threshold.evaluate(series)`.
  * `AppConfig.alert_thresholds` — межі `(watch, warning, danger)` у метрах: JSON `[1.5, 2.5, 3.5]` або INI `1.5, 2.5, 3.5`. `ui.main` будує з них `Threshold`; без них панель показує значення сірим.
* Оновлено `docs/spec.md` (опис `AppConfig` і вікна); 21 новий тест у `tests/test_infra.py`, `tests/test_services.py` і `tests/test_ui.py`.
 
## 2. Рефакторинг
* Розбір `level_range` і `alert_thresholds` зведено в одну функцію `_parse_growing_numbers` у `infra.py`: обидва — списки зростаючих скінченних чисел, тож одна перевірка замість двох однакових.
 
## 3. Не зроблено
* Справжніх меж тривоги для поста 01646500 немає — їх треба взяти з офіційного джерела (наприклад, рівні затоплення NWS) і записати в `config.json`.
* `make_level_gauge` ще ніде не викликається.
* `services.check_alerts(series, threshold)` зі spec — панелі він не потрібен, тож не додавався.
* `@timed` і `@log_call` досі без `ParamSpec`.
 
## 4. Проблеми
* Якщо перевести `@timed`/`@log_call` на `ParamSpec`, mypy знаходить, що `cli.py` передає `group_by: str` у `build_report`, який чекає `Period`. Виправляти разом із перевіркою `group_by` на `"day"`/`"week"`/`"month"`.
* Пороги порівнюються з даними в метрах: `dataio` переводить фути USGS у метри, тож у конфігурації межі теж у метрах.
 
## 5. Обережно
* `@retry` за замовчуванням повторює будь-який `Exception` — для мережі передавайте `exceptions=(ParseError,)` або вужчі типи.
* Порожнє `level_range =` чи `alert_thresholds =` в INI дає `ValueError`; щоб значення не було, просто не пишіть ключ.
* Логіка панелі — у функції `alert_indicators`, без tkinter; `MainWindow` лише малює. Нові методи вигляду `show_chart` і `show_alerts` має і `FakeView` у тестах.
* `FigureCanvasTkAgg` імпортується всередині `MainWindow.show_chart`, щоб тести presenter не потребували tkinter-бекенда matplotlib.
 
## 6. Як запустити
```powershell
python run_tests.py
mypy
python -m aquamonitor
```