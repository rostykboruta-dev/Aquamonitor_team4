"""The tkinter window of AquaMonitor, built as Model-View-Presenter.

MainWindow (the view) only creates widgets and shows what it is told. MainPresenter
checks the input, calls `services` and tells the view what to show: the text, the
chart "observed + forecast" as a matplotlib `Figure` and the alarm indicators. It does
not know tkinter, so the tests drive it with a fake view. The download runs in a
background thread, and its result comes back to the tkinter thread through `root.after`.
"""
import os
import queue
import re
import tempfile
import threading
import tkinter as tk
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, timedelta
from tkinter import messagebox, ttk
from typing import TYPE_CHECKING, Any, Protocol

from aquamonitor import services
from aquamonitor.analytics import format_metrics_table, make_time_series_figure
from aquamonitor.domain import AlertLevel, ForecastResult, HydroError, Series, Threshold
from aquamonitor.infra import AppConfig, load_config, logger, setup_logging

if TYPE_CHECKING:  # only for annotations: matplotlib is imported when a chart is built
    from matplotlib.figure import Figure

# Gauges offered in the list; any other USGS site number can be typed in.
STATIONS = {
    "01646500": "Potomac River near Washington, DC (Little Falls)",
}
MAX_DAYS = 366  # a longer period means a very long download
HORIZON_HOURS = (1, 48)  # range of the horizon slider

# Background of an alarm indicator; None means the level is unknown (no data or no thresholds).
ALERT_COLORS: dict[AlertLevel | None, str] = {
    None: "#e0e0e0",
    AlertLevel.NORMAL: "#c8e6c9",
    AlertLevel.WATCH: "#fff59d",
    AlertLevel.WARNING: "#ffcc80",
    AlertLevel.DANGER: "#ef9a9a",
}


# --- Input check (no tkinter) ---

def parse_inputs(site: str, start: str, end: str, horizon: float,
                 today: date | None = None) -> tuple[str, str, float]:
    """Check the window input and return (site, USGS period, horizon in hours).

    Args:
        site: USGS site number, 8 to 15 digits; text after it (the station name) is ignored.
        start, end: Dates "YYYY-MM-DD"; the period is from start up to end.
        horizon: Forecast horizon in hours.
        today: The current date (for tests); end may not be later than it.

    Raises:
        ValueError: With a message that can be shown to the user.
    """
    code = site.strip().split(" ")[0]
    if not re.fullmatch(r"\d{8,15}", code):
        raise ValueError("Station code must be 8 to 15 digits, e.g. 01646500.")
    try:
        first, last = date.fromisoformat(start.strip()), date.fromisoformat(end.strip())
    except ValueError:
        raise ValueError("Dates must look like 2026-12-01.") from None
    if first >= last:
        raise ValueError("The start date must be earlier than the end date.")
    if last > (today or date.today()):
        raise ValueError("The end date cannot be in the future.")
    if (last - first).days > MAX_DAYS:
        raise ValueError(f"The period cannot be longer than {MAX_DAYS} days.")
    if not HORIZON_HOURS[0] <= horizon <= HORIZON_HOURS[1]:
        raise ValueError(f"Horizon must be {HORIZON_HOURS[0]} to {HORIZON_HOURS[1]} hours.")
    return code, f"{first.isoformat()}/{last.isoformat()}", float(horizon)


def describe_forecast(series: Series, result: ForecastResult) -> str:
    """Return the text shown after a forecast: last observation, forecast and its quality."""
    last = list(series)[-1]
    lines = [
        f"Sensor   : {result.sensor_id}   model: {result.model}",
        f"Last data: {last.timestamp:%Y-%m-%d %H:%M} UTC   "
        f"{'-' if last.value is None else f'{last.value:.2f}'} m",
        f"Forecast : {result.values[0]:.2f} m ... {result.values[-1]:.2f} m, "
        f"{len(result.values)} points until {result.timestamps[-1]:%Y-%m-%d %H:%M} UTC",
        "",
    ]
    if result.metrics is None:
        lines.append("Not enough data to check the forecast on the last points.")
    else:
        lines += ["Quality on the held-out last points:", format_metrics_table(result.metrics)]
    return "\n".join(lines)


# --- Alarm indicators (no tkinter) ---

@dataclass(frozen=True)
class Indicator:
    """One line of the alarm panel: its text and the level that sets its color (None: unknown)."""

    text: str
    level: AlertLevel | None


def alert_indicators(series: Series, threshold: Threshold | None,
                     forecast: ForecastResult | None = None) -> list[Indicator]:
    """Return the three indicators of the alarm panel: now, forecast peak and the period.

    "Now" is the level of the last known value, "Forecast" the level of the highest
    forecast value, "Period" the highest level of the episodes of `threshold.evaluate`.
    Without thresholds the values are shown, but their level is unknown.
    """
    known = [obs for obs in series if obs.value is not None]
    if not known:
        now = Indicator("Now: no data", None)
    else:
        last = known[-1]
        now = _indicator(f"Now: {last.value:.2f} m at {last.timestamp:%Y-%m-%d %H:%M} UTC",
                         last.value, threshold)
    if forecast is None or not forecast.values:
        peak = Indicator("Forecast: press Forecast", None)
    else:
        value, moment = max(zip(forecast.values, forecast.timestamps))
        peak = _indicator(f"Forecast peak: {value:.2f} m at {moment:%Y-%m-%d %H:%M} UTC",
                          value, threshold)
    if threshold is None:
        period = Indicator("Period: alarm thresholds are not set in the configuration", None)
    else:
        events = threshold.evaluate(series)
        if events:
            highest = max(event.level for event in events)
            period = Indicator(f"Period: {len(events)} episode(s) at WATCH or higher, "
                               f"highest {highest.name}", highest)
        else:
            period = Indicator("Period: no alarms", AlertLevel.NORMAL)
    return [now, peak, period]


def _indicator(text: str, value: float | None, threshold: Threshold | None) -> Indicator:
    """Add the alarm level of the value to the text, if thresholds are known."""
    if threshold is None:
        return Indicator(text, None)
    level = threshold.level_of(value)
    return Indicator(f"{text} - {level.name}", level)


# --- Presenter (no tkinter) ---

class View(Protocol):
    """What the presenter needs from a window; MainWindow and the test FakeView have it."""

    def get_inputs(self) -> tuple[str, str, str, float]: ...
    def set_busy(self, busy: bool) -> None: ...
    def show_status(self, text: str) -> None: ...
    def show_result(self, text: str) -> None: ...
    def show_error(self, text: str) -> None: ...
    def show_chart(self, figure: "Figure") -> None: ...
    def show_alerts(self, indicators: list[Indicator]) -> None: ...
    def clear_data(self) -> None: ...


# job, then on_done(result) or on_error(exception), both called in the window thread
Runner = Callable[[Callable[[], Any], Callable[[Any], None], Callable[[Exception], None]], None]


def run_now(job: Callable[[], Any], on_done: Callable[[Any], None],
            on_error: Callable[[Exception], None]) -> None:
    """Runner that does the job at once, in the same thread (for tests)."""
    try:
        result = job()
    except Exception as exc:  # the presenter decides what to show
        on_error(exc)
        return
    on_done(result)


class MainPresenter:
    """Reacts to the buttons of the window.

    Args:
        view: The window (or a fake one in tests).
        run_in_background: How to run the download; `run_now` in tests.
        api: The scenarios to call; the `services` module, or a fake one in tests.
        data_dir: Folder for the downloaded JSON file.
        threshold: Alarm thresholds from the configuration; None if they are not set.
    """

    def __init__(self, view: View, run_in_background: Runner = run_now,
                 api: Any = services, data_dir: str | None = None,
                 threshold: Threshold | None = None) -> None:
        self.view = view
        self.run_in_background = run_in_background
        self.api = api
        self.data_dir = data_dir or tempfile.gettempdir()
        self.threshold = threshold
        self.series: Series | None = None
        self._revision = 0
        self._busy = False

    def on_inputs_changed(self) -> None:
        """Discard data for the previous station or dates, including pending results."""
        self._revision += 1
        self.series = None
        self.view.clear_data()
        self.view.show_status("Inputs changed. Load data again.")

    def on_load(self) -> None:
        """Download the chosen period of the station and load it as a series."""
        if self._busy:
            return
        try:
            site, period, _ = parse_inputs(*self.view.get_inputs())
        except ValueError as exc:
            self.view.show_error(str(exc))
            return
        path = os.path.join(self.data_dir, f"aquamonitor_{site}.json")
        self.on_inputs_changed()
        revision = self._revision

        def job() -> Any:
            self.api.fetch_to_file(site, period, path)
            return self.api.load_series(path)

        self._busy = True
        self.view.set_busy(True)
        self.view.show_status(f"Loading {site} for {period} ...")
        def done(loaded: Any) -> None:
            self._busy = False
            if revision != self._revision:
                self.view.set_busy(False)
                return
            self._loaded(loaded)

        def failed(exc: Exception) -> None:
            self._busy = False
            if revision != self._revision:
                self.view.set_busy(False)
                return
            self._failed(exc)

        self.run_in_background(job, done, failed)

    def _loaded(self, loaded: Any) -> None:
        self.series = loaded.series
        series = loaded.series
        self.view.set_busy(False)
        self.view.show_status(
            f"Loaded {len(series)} points of {series.sensor_id}: "
            f"{series.count_missing()} missing, {len(loaded.rejected)} rejected while cleaning."
        )
        try:
            self._show_series(series)
        except HydroError as exc:
            self.view.show_error(str(exc))

    def _failed(self, exc: Exception) -> None:
        self.view.set_busy(False)
        if isinstance(exc, (HydroError, ValueError, OSError)):
            self.view.show_error(str(exc))
        else:
            logger.exception("unexpected error in the window", exc_info=exc)
            self.view.show_error(f"Unexpected error: {exc}")
        self.view.show_status("Data is not loaded.")

    def on_forecast(self) -> None:
        """Forecast the loaded series for the horizon of the slider."""
        if self.series is None:
            self.view.show_error("Load data first.")
            return
        try:
            _, _, horizon = parse_inputs(*self.view.get_inputs())
            result = self.api.run_forecast(self.series, horizon)
        except (HydroError, ValueError) as exc:
            self.view.show_error(str(exc))
            return
        try:
            self._show_series(self.series, result)
            self.view.show_result(describe_forecast(self.series, result))
            self.view.show_status(f"Forecast for {horizon:g} h is ready.")
        except HydroError as exc:
            self.view.show_error(str(exc))

    def _show_series(self, series: Series, result: ForecastResult | None = None) -> None:
        """Show the alarm indicators and the chart of the series (and of the forecast)."""
        self.view.show_alerts(alert_indicators(series, self.threshold, result))
        forecast = list(zip(result.timestamps, result.values)) if result is not None else None
        try:
            self.view.show_chart(make_time_series_figure(series, forecast))
        except ValueError as exc:  # a series without known values has nothing to draw
            self.view.show_error(str(exc))


# --- View (tkinter) ---

class MainWindow:
    """The widgets of the window; it has no logic of its own."""

    def __init__(self, root: tk.Tk, config: AppConfig) -> None:
        self.root = root
        root.title("AquaMonitor")
        frame = ttk.Frame(root, padding=10)
        frame.grid(sticky="nsew")

        today = date.today()
        self.station = ttk.Combobox(frame, width=55,
                                    values=[f"{code} {name}" for code, name in STATIONS.items()])
        self.station.current(0)
        self.start = ttk.Entry(frame, width=12)
        self.start.insert(0, (today - timedelta(days=7)).isoformat())
        self.end = ttk.Entry(frame, width=12)
        self.end.insert(0, today.isoformat())
        self._input_vars = [tk.StringVar(value=widget.get())
                            for widget in (self.station, self.start, self.end)]
        for widget, variable in zip((self.station, self.start, self.end), self._input_vars):
            widget.configure(textvariable=variable)
        self.horizon = tk.Scale(frame, from_=HORIZON_HOURS[0], to=HORIZON_HOURS[1],
                                orient=tk.HORIZONTAL, length=300, label="Horizon, hours")
        self.horizon.set(min(max(config.horizon, HORIZON_HOURS[0]), HORIZON_HOURS[1]))
        self.load_button = ttk.Button(frame, text="Load")
        self.forecast_button = ttk.Button(frame, text="Forecast")
        self.status = ttk.Label(frame, text="Choose a station and a period, then press Load.")
        self.result = tk.Text(frame, width=70, height=14, font=("Consolas", 10), state=tk.DISABLED)
        alarm = ttk.LabelFrame(frame, text="Alarm level", padding=4)
        placeholders = ("Now: load data first", "Forecast: press Forecast", "Period: -")
        self.alerts = [tk.Label(alarm, text=text, anchor="w", padx=6, pady=3,
                                bg=ALERT_COLORS[None])
                       for text in placeholders]
        for row, label in enumerate(self.alerts):
            label.grid(row=row, column=0, sticky="we", pady=1)
        alarm.columnconfigure(0, weight=1)
        self.chart = ttk.Frame(frame)
        self.chart_widget: tk.Widget = ttk.Label(self.chart, text="Load data to see the chart.")
        self.chart_widget.grid(sticky="nsew")
        self.chart.rowconfigure(0, weight=1)
        self.chart.columnconfigure(0, weight=1)

        ttk.Label(frame, text="Station").grid(row=0, column=0, sticky="w")
        self.station.grid(row=0, column=1, columnspan=3, sticky="we", pady=2)
        ttk.Label(frame, text="From").grid(row=1, column=0, sticky="w")
        self.start.grid(row=1, column=1, sticky="w", pady=2)
        ttk.Label(frame, text="To").grid(row=1, column=2, sticky="e")
        self.end.grid(row=1, column=3, sticky="w", pady=2)
        self.horizon.grid(row=2, column=0, columnspan=4, sticky="we")
        self.load_button.grid(row=3, column=1, sticky="we", pady=6)
        self.forecast_button.grid(row=3, column=3, sticky="we", pady=6)
        self.status.grid(row=4, column=0, columnspan=4, sticky="w")
        self.result.grid(row=5, column=0, columnspan=4, sticky="nsew", pady=(6, 0))
        alarm.grid(row=6, column=0, columnspan=4, sticky="we", pady=(6, 0))
        self.chart.grid(row=0, column=4, rowspan=7, sticky="nsew", padx=(10, 0))
        root.columnconfigure(0, weight=1)
        root.rowconfigure(0, weight=1)
        frame.columnconfigure(4, weight=1)
        frame.rowconfigure(5, weight=1)

    def bind(self, on_load: Callable[[], None], on_forecast: Callable[[], None],
             on_inputs_changed: Callable[[], None]) -> None:
        """Connect the buttons to the presenter."""
        self.load_button.configure(command=on_load)
        self.forecast_button.configure(command=on_forecast)
        self.root.bind("<Return>", lambda event: on_load())
        for variable in self._input_vars:
            variable.trace_add("write", lambda *_args: on_inputs_changed())

    def clear_data(self) -> None:
        """Clear results, alarms and chart when their input no longer matches."""
        self.show_result("")
        self.show_alerts([Indicator("Now: load data first", None),
                          Indicator("Forecast: press Forecast", None),
                          Indicator("Period: -", None)])
        self.chart_widget.destroy()
        self.chart_widget = ttk.Label(self.chart, text="Load data to see the chart.")
        self.chart_widget.grid(sticky="nsew")

    def get_inputs(self) -> tuple[str, str, str, float]:
        return self.station.get(), self.start.get(), self.end.get(), float(self.horizon.get())

    def set_busy(self, busy: bool) -> None:
        state = ["disabled"] if busy else ["!disabled"]
        self.load_button.state(state)
        self.forecast_button.state(state)

    def show_status(self, text: str) -> None:
        self.status.configure(text=text)

    def show_result(self, text: str) -> None:
        self.result.configure(state=tk.NORMAL)
        self.result.delete("1.0", tk.END)
        self.result.insert("1.0", text)
        self.result.configure(state=tk.DISABLED)

    def show_error(self, text: str) -> None:
        messagebox.showerror("AquaMonitor", text)

    def show_chart(self, figure: "Figure") -> None:
        """Replace the chart with a new figure."""
        from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg

        self.chart_widget.destroy()
        canvas = FigureCanvasTkAgg(figure, master=self.chart)
        canvas.draw()
        self.chart_widget = canvas.get_tk_widget()
        self.chart_widget.grid(sticky="nsew")

    def show_alerts(self, indicators: list[Indicator]) -> None:
        for label, indicator in zip(self.alerts, indicators):
            label.configure(text=indicator.text, bg=ALERT_COLORS[indicator.level])


def thread_runner(root: tk.Misc, poll_ms: int = 100) -> Runner:
    """Runner that does the job in a background thread while the window stays responsive.

    tkinter may be used only from the window thread, so the worker thread only puts the
    result into a queue, and the window thread checks the queue every `poll_ms` with root.after.
    """
    def run(job: Callable[[], Any], on_done: Callable[[Any], None],
            on_error: Callable[[Exception], None]) -> None:
        results: queue.Queue[tuple[bool, Any]] = queue.Queue()

        def work() -> None:
            try:
                results.put((True, job()))
            except Exception as exc:  # shown by the presenter in the window thread
                results.put((False, exc))

        def check() -> None:
            try:
                if not root.winfo_exists():
                    return
            except tk.TclError:
                return
            try:
                ok, value = results.get_nowait()
            except queue.Empty:
                try:
                    root.after(poll_ms, check)
                except tk.TclError:
                    pass  # the window was closed while polling
                return
            if ok:
                on_done(value)
            else:
                on_error(value)

        threading.Thread(target=work, daemon=True).start()
        root.after(poll_ms, check)
    return run


def main() -> None:
    """Open the window (the `aquamonitor-gui` command, or `python -m aquamonitor`)."""
    setup_logging()
    root = tk.Tk()
    try:
        config = load_config("config.json")
    except (ValueError, OSError) as exc:
        messagebox.showwarning("AquaMonitor", f"Configuration is ignored: {exc}")
        config = AppConfig()
    window = MainWindow(root, config)
    try:
        threshold = Threshold(*config.alert_thresholds) if config.alert_thresholds else None
    except HydroError as exc:
        messagebox.showerror("AquaMonitor", str(exc))
        threshold = None
    presenter = MainPresenter(window, run_in_background=thread_runner(root), threshold=threshold)
    window.bind(presenter.on_load, presenter.on_forecast, presenter.on_inputs_changed)
    root.mainloop()
