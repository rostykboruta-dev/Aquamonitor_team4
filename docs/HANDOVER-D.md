# Handover Document — Role D (Analytics & Reporting)

---

## Тиждень 1
**Date:** 2026-10-12  
**Author:** Казбан Сергій

## 1. Зроблено
* Реалізовано функцію `aggregate_by_period(series: Series, period: Literal["day", "week", "month"])` у модулі `src/aquamonitor/analytics.py`. Функція здійснює групування спостережень за добою (`YYYY-MM-DD`), тижнем (`YYYY-Www`) або місяцем (`YYYY-MM`).
* Для кожного періоду обчислюються статистичні агрегати: мінімум (`min`), максимум (`max`), середнє (`avg`), загальна кількість записів (`count`) та кількість пропусків (`missing_count`).
* Реалізовано функцію `generate_console_report(series, period)`, яка формує та виводить у консоль відформатовану таблицю зведеного звіту.
* Написано та успішно запущено юніт-тести в `tests/test_analytics.py`.

## 2. Не зроблено
* Побудова та збереження лінійного графіка залежності рівня від часу в PNG-файл (`build_time_series_plot` згідно з `spec.md`).
* Збереження текстового або CSV-звіту у файл при передачі шляху збереження.

## 3. Ухвалені рішення
* Формування ключа тижня здійснюється за стандартом ISO `obs.timestamp.isocalendar()` у форматі `YYYY-Www`.
* Для доступу до списку спостережень використовується приватний атрибут `_observations` класу `Series`.
* Усі значення агрегатів (`min`, `max`, `avg`) заокруглюються до 2 знаків після коми (`round(..., 2)`).
* Якщо для періоду всі дані відсутні (`None`), повертаються значення `0.0` для `min`, `max` та `avg`.

## 4. Проблеми
* Пряме використання приватного поля `series._observations` є доступом до внутрішніх деталей класу `Series` (у майбутньому доцільно додати публічний getter або підтримку ітератора у `domain.py`).

## 5. Далі
* Реалізувати функцію побудови та збереження графіків `build_time_series_plot(series, output_path)` за допомогою бібліотеки `matplotlib`.
* Інтегрувати зводку з CLI-підкомандою `aquamonitor report`.

## 6. Обережно
* Параметр `period` у `aggregate_by_period` приймає суворо значення `"day"`, `"week"` або `"month"`. Передача будь-яких інших значень (наприклад, `"year"`) викликає `ValueError`.
* Переконуйтеся, що об'єкти `Observation` у `Series` містять часову зону (`tzinfo`), як того вимагає модель `domain.py`.

## 7. Як запустити
1. Переконайтеся, що ви перебуваєте в корені репозиторію та активовано віртуальне середовище (`.venv`).
2. Запустіть тести аналітики через `unittest`:
   ```bash
   PYTHONPATH=src python -m unittest tests/test_analytics.py
   ```

---
# Тиждень 2
**Date:** 2026-11-01  
**Author:** Бачинський Олег  

## 1. Зроблено
* `aggregate_by_period` ітерує `for obs in series` замість `series._observations`.
* Період без значень дає `None` для `min/max/avg`, а не `0.0`; у звіті такий рядок показано як `-` (раніше `report` падав із `TypeError`).
* `generate_console_report` повертає рядок, друкує CLI.
* `period` перевіряється до циклу, тож і на порожньому ряду.
* `tests/test_analytics.py`: 16 тестів (ISO-тиждень на межі року, місяці, округлення, порожній ряд, `None`).

## 2. Рефакторинг
* `if/elif` для ключа періоду замінено словником `_PERIOD_KEYS`, щоб перевіряти період одним `in`. Сигнатури ті самі.

## 3. Не зроблено
* `build_time_series_plot` і гістограма рівнів (пункт 2), збереження звіту у файл.

## 4. Обережно
* `min/max/avg` можуть бути `None`; групування за датою в UTC.

## 5. Як запустити
1. Переконайтеся, що ви перебуваєте в корені репозиторію та активовано віртуальне середовище (`.venv`).
2. Встановіть пакет і запустіть тести однією командою:
   ```bash
   pip install -e . && python -m unittest tests.test_analytics -v
   ```

---

## Тиждень 3
**Date:** 2026-11-01
**Author:** Антоняк Констянтин

## 1. Зроблено
* Пункт 2 переліку: два графіки matplotlib.
  * `build_time_series_plot(series, output_path, forecast=None, unit="m")` — рівень у часі; пропуски розривають лінію, прогноз малюється червоним пунктиром.
  * `build_level_histogram(series, output_path, bins=20, unit="m")` — розподіл рівнів, пропуски не враховуються.
* Пункт 3 переліку: єдиний стиль — `PLOT_STYLE` і `styled_figure(title, xlabel, ylabel)` (розмір, сітка, кольори, підписи осей з одиницями); обидва графіки його використовують.
* У рядку таблиці звіту довгі f-рядки розбиті до 100 символів.
* Таблиця якості прогнозу `format_metrics_table(metrics, unit="m")`: RMSE і MAE в одиницях ряду, MAPE у відсотках, `NaN` показується як `-`.
* 5 нових тестів у `tests/test_analytics.py`: збереження PNG, гістограма, стиль, таблиця метрик, помилкові дані.

## 2. Ухвалені рішення
* Графіки будуються через `matplotlib.figure.Figure`, без `pyplot`: не потрібне вікно, нічого не змінюється глобально, і така фігура підійде для вікна tkinter у спринті 2.
* `matplotlib` імпортується всередині функцій, тож пакет і команди без `--plot` працюють навіть без нього.

## 3. Не зроблено
* Конвеєр Pandas, зведені таблиці й Jupyter-звіт — спринт 2.

## 4. Обережно
* Для тестів графіків потрібен `matplotlib` з `requirements.txt` (`pip install -r requirements.txt`).

## 5. Як запустити
```bash
python run_tests.py
aquamonitor forecast --input tests/data/usgs_sample.json --horizon 2 --plot forecast.png
```

---

## Тиждень 4
**Date:** 2026-12-11
**Author:** Борута Ростислав

## 1. Зроблено
* Інтегровано аналітичні звіти та графіки (`generate_console_report`, `build_level_histogram`, `build_time_series_plot`, `format_metrics_table`) у новий шар `services.py` та оновлений `cli.py` для наскрізного сценарію Демонстрації 1.
* Підготовлено сценарій `build_report(series, period)` у `services.py`, через який консольний звіт викликатимуть CLI, вікно tkinter і Jupyter-звіт у спринті 2.

## 2. Не зроблено
* Конвеєр Pandas (`resample`, `rolling`, `merge` рівня й опадів, лагова кореляція), зведені таблиці (`groupby`, `pivot_table`), `boxplot`, `heatmap` та `report.ipynb` — це завдання другого спринту (тижні 5–8).

## 3. Ухвалені рішення
* Агрегація та побудова графіків лишилися ізольованими в `analytics.py` без прямого виклику з `services.py` для графіків: `services.py` формує текстовий звіт і `ForecastResult`, а `Figure` і далі будується в `analytics.py` та зберігається на рівні `cli.py` / `ui.py`.

## 4. Проблеми
* У `AppConfig` параметр `group_by` поки перевіряється лише як непорожній рядок (перевірка на `"day"`/`"week"`/`"month"` відкладається до переносу `Period` у `domain.py`, оскільки `infra.py` не імпортує `analytics.py`).

## 5. Далі
* У спринті 2: конвеєр обробки часових рядів на Pandas, об'єднання з опадами NOAA, сезонні профілі, boxplot/heatmap та підсумковий Jupyter-звіт `notebooks/report.ipynb`.

## 6. Обережно
* `build_time_series_plot` і `build_level_histogram` кидають `ValueError`, якщо в серії немає жодного відомого значення (`None` у всіх точках).

## 7. Як запустити
```powershell
python run_tests.py
aquamonitor report --input tests/data/usgs_sample.json --group-by day --plot levels.png
```