"""Tkinter desktop UI. Model calls and execution run outside the UI thread."""
import json
from pathlib import Path
import queue
import subprocess
import threading
import tkinter as tk
import tkinter.font as tkfont
from tkinter import ttk, messagebox, filedialog

from .contracts import ROLES
from .engine import ROOT, Orchestrator, write_json
from .provider import OllamaProvider
from .plots import plot_from_stdout, draw_plot


class App(tk.Tk):
    def __init__(self, config, config_path):
        super().__init__()
        self.tk.call('tk', 'scaling', 1.33)
        # Some X11 setups apply an extra font scale; size from measured line height.
        ratio = 18 / tkfont.Font(family='DejaVu Sans', size=-15).metrics('linespace')
        self.font_size = lambda px: -max(7, round(px * ratio))
        for name in ['TkDefaultFont', 'TkTextFont', 'TkMenuFont', 'TkHeadingFont']:
            tkfont.nametofont(name).configure(size=self.font_size(15))
        self.config_data, self.config_path = config, config_path
        self.title('Искусственный программист · локальная команда ИИ')
        self.geometry('1180x940')
        self.minsize(1100, 860)
        self.configure(bg='#eef2f6')
        self.events = queue.Queue()
        self.cancel = threading.Event()
        self.running = False
        self.last_folder = None
        self.example_request = None
        self.reference_tests = None
        self.role_fields = {}
        self.plot_widgets = []
        style = ttk.Style(self)
        style.theme_use('clam')
        style.configure('TFrame', background='#eef2f6')
        style.configure('TLabel', background='#eef2f6', font=('DejaVu Sans', self.font_size(15)))
        style.configure('TButton', font=('DejaVu Sans', self.font_size(15)), padding=7)
        style.configure('Title.TLabel', font=('DejaVu Sans', self.font_size(28), 'bold'), foreground='#18354a')
        style.configure('Sub.TLabel', foreground='#536b7d')
        header = ttk.Frame(self, padding=(22, 18, 22, 12))
        header.pack(fill='x')
        ttk.Label(header, text='Искусственный программист', style='Title.TLabel').pack(anchor='w')
        ttk.Label(header, text='Заявка → ТЗ → код → рецензия → испытания → приёмка', style='Sub.TLabel').pack(anchor='w', pady=(6, 0))
        self.tabs = ttk.Notebook(self)
        self.tabs.pack(fill='both', expand=True, padx=20, pady=(0, 10))
        self.work_tab = ttk.Frame(self.tabs, padding=14)
        self.settings_tab = ttk.Frame(self.tabs, padding=14)
        self.results_tab = ttk.Frame(self.tabs, padding=14)
        self.tabs.add(self.work_tab, text='  Разработка  ')
        self.tabs.add(self.settings_tab, text='  Команда и настройки  ')
        self.tabs.add(self.results_tab, text='  Результаты  ')
        self.build_work()
        self.build_settings()
        self.build_results()
        self.status = tk.StringVar(value='Готово к работе · модели запускаются локально')
        ttk.Label(self, textvariable=self.status, padding=(22, 6, 22, 12)).pack(side='bottom', fill='x', before=self.tabs)
        self.after(150, self.poll)
        self.protocol('WM_DELETE_WINDOW', self.close)

    def build_work(self):
        ttk.Label(self.work_tab, text='Какую программу нужно создать?').pack(anchor='w')
        self.request_text = tk.Text(self.work_tab, height=4, wrap='word', font=('DejaVu Sans', self.font_size(16)),
                                    relief='flat', padx=12, pady=10, undo=True)
        self.request_text.pack(fill='x', pady=(8, 10))
        buttons = ttk.Frame(self.work_tab)
        buttons.pack(fill='x')
        self.example_buttons = []
        for key, title in [('csv_sensors', 'CSV датчиков'), ('text_stats', 'Числа в тексте'), ('fixed_plot', 'Графики функций'), ('function_plot', 'С вводом границ')]:
            button = ttk.Button(buttons, text=title, command=lambda k=key: self.load_example(k))
            button.pack(side='left', padx=(0, 8))
            self.example_buttons.append(button)
        self.fault = tk.BooleanVar(value=False)
        self.fault_check = ttk.Checkbutton(buttons, text='Учебная ошибка в первой версии', variable=self.fault)
        self.fault_check.pack(side='right')
        actions = ttk.Frame(self.work_tab)
        actions.pack(fill='x', pady=12)
        self.start_button = ttk.Button(actions, text='▶  Создать программу', command=self.start)
        self.start_button.pack(side='left')
        self.stop_button = ttk.Button(actions, text='Остановить', command=self.stop, state='disabled')
        self.stop_button.pack(side='left', padx=8)
        ttk.Label(actions, text='Модель команды').pack(side='left', padx=(14, 6))
        self.team = ttk.Combobox(actions, values=['qwen2.5:1.5b', 'phi3:latest'], state='readonly', width=19)
        self.team.pack(side='left')
        self.team.bind('<<ComboboxSelected>>', self.select_team)
        self.progress = ttk.Progressbar(actions, mode='indeterminate', length=170)
        self.progress.pack(side='right')
        ttk.Label(self.work_tab, text='Диалог с командой · ответы и графики').pack(anchor='w')
        self.log = tk.Text(self.work_tab, height=14, wrap='word', state='disabled',
                           font=('DejaVu Sans Mono', self.font_size(14)), relief='flat', padx=12, pady=10,
                           background='#142a3a', foreground='#e2ecf4')
        self.log.pack(fill='both', expand=True, pady=(8, 0))

    def build_settings(self):
        ttk.Label(self.settings_tab, text='У каждой роли отдельный контекст. Можно выбрать одну модель или разные.').pack(anchor='w')
        grid = ttk.Frame(self.settings_tab)
        grid.pack(fill='x', pady=14)
        for col, label in enumerate(['Роль', 'Поставщик', 'Адрес сервера', 'Модель', 'Температура']):
            ttk.Label(grid, text=label).grid(row=0, column=col, sticky='w', padx=4, pady=6)
        for row, (name, title) in enumerate(ROLES.items(), 1):
            values = self.config_data['roles'][name]
            ttk.Label(grid, text=title).grid(row=row, column=0, sticky='w', padx=4, pady=6)
            fields = {}
            for col, key in enumerate(['provider', 'url', 'model', 'temperature'], 1):
                variable = tk.StringVar(value=str(values[key]))
                fields[key] = variable
                if key == 'provider':
                    widget = ttk.Combobox(grid, textvariable=variable, values=['ollama'], state='readonly', width=9)
                elif key == 'model':
                    widget = ttk.Combobox(grid, textvariable=variable, values=[values[key]], width=25)
                    fields['model_widget'] = widget
                else:
                    widget = ttk.Entry(grid, textvariable=variable, width=29 if key == 'url' else 6)
                widget.grid(row=row, column=col, sticky='ew', padx=4, pady=6)
            self.role_fields[name] = fields
            fields['model'].trace_add('write', self.sync_team)
        self.sync_team()
        grid.columnconfigure(2, weight=1)
        grid.columnconfigure(3, weight=1)
        bar = ttk.Frame(self.settings_tab)
        bar.pack(fill='x', pady=8)
        ttk.Button(bar, text='Найти модели', command=self.discover).pack(side='left')
        ttk.Button(bar, text='Модель аналитика → всем ролям', command=self.copy_model).pack(side='left', padx=8)
        ttk.Button(bar, text='Сохранить настройки', command=self.save_settings).pack(side='left')
        limits = ttk.Frame(self.settings_tab)
        limits.pack(fill='x', pady=16)
        ttk.Label(limits, text='Максимум версий кода:').pack(side='left')
        self.versions = tk.StringVar(value=str(self.config_data['max_versions']))
        ttk.Spinbox(limits, from_=1, to=10, textvariable=self.versions, width=4).pack(side='left', padx=8)
        self.connection = tk.StringVar(value='Подключение ещё не проверено')
        ttk.Label(self.settings_tab, textvariable=self.connection, wraplength=950).pack(anchor='w', pady=8)
        ttk.Label(self.settings_tab, text='Среда: Python 3 · стандартная библиотека · Linux\n'
                  'Испытания: отдельная среда без сети и домашней папки, лимит времени и памяти.\n'
                  'Параметры контекста и таймаута модели доступны в config.json.',
                  style='Sub.TLabel', wraplength=950).pack(anchor='w', pady=14)

    def build_results(self):
        self.result_label = tk.StringVar(value='После разработки здесь появятся отчёт и испытанный код.')
        ttk.Label(self.results_tab, textvariable=self.result_label, wraplength=1000).pack(anchor='w', pady=(0, 8))
        buttons = ttk.Frame(self.results_tab)
        buttons.pack(fill='x', pady=6)
        ttk.Button(buttons, text='Отчёт', command=lambda: self.show_artifact('report.md')).pack(side='left')
        ttk.Button(buttons, text='Принятый код', command=lambda: self.show_artifact('accepted/main.py')).pack(side='left', padx=8)
        ttk.Button(buttons, text='Протокол испытаний', command=lambda: self.show_artifact('accepted/test_results.json')).pack(side='left')
        ttk.Button(buttons, text='Папка результата', command=self.open_folder).pack(side='left', padx=8)
        ttk.Button(buttons, text='Открыть прошлый запуск', command=self.load_run).pack(side='right')
        self.preview = tk.Text(self.results_tab, wrap='word', state='disabled', font=('DejaVu Sans Mono', self.font_size(14)),
                               relief='flat', padx=12, pady=10)
        self.preview.pack(fill='both', expand=True, pady=8)

    def load_example(self, key):
        data = json.loads((ROOT / 'examples' / f'{key}.json').read_text(encoding='utf-8'))
        self.request_text.delete('1.0', 'end')
        self.request_text.insert('1.0', data['request'])
        self.example_request, self.reference_tests = data['request'], data['reference_tests']

    def sync_team(self, *_):
        models = {fields['model'].get() for fields in self.role_fields.values()}
        self.team.set(next(iter(models)) if len(models) == 1 else 'По ролям')

    def select_team(self, *_):
        model = self.team.get()
        for fields in self.role_fields.values():
            fields['model'].set(model)

    def collect_settings(self):
        config = json.loads(json.dumps(self.config_data))
        for name, fields in self.role_fields.items():
            for key in ['provider', 'url', 'model', 'temperature']:
                config['roles'][name][key] = fields[key].get().strip()
            temp = float(config['roles'][name]['temperature'])
            if not 0 <= temp <= 2:
                raise ValueError('Температура должна быть от 0 до 2.')
            config['roles'][name]['temperature'] = temp
            if not config['roles'][name]['model']:
                raise ValueError('Укажите модель для каждой роли.')
        config['max_versions'] = int(self.versions.get())
        if not 1 <= config['max_versions'] <= 10:
            raise ValueError('Максимум версий должен быть от 1 до 10.')
        return config

    def save_settings(self):
        try:
            self.config_data = self.collect_settings()
            write_json(self.config_path, self.config_data)
            self.connection.set('Настройки сохранены.')
        except Exception as error:
            messagebox.showerror('Настройки', str(error), parent=self)

    def copy_model(self):
        source = self.role_fields['analyst']
        for fields in self.role_fields.values():
            for key in ['provider', 'url', 'model']:
                fields[key].set(source[key].get())

    def discover(self):
        urls = {name: fields['url'].get() for name, fields in self.role_fields.items()}
        self.connection.set('Подключаюсь к Ollama…')
        def worker():
            try:
                provider = OllamaProvider()
                found = {url: provider.models(url) for url in set(urls.values())}
                self.events.put({'ui': 'models', 'found': found, 'urls': urls})
            except Exception as error:
                self.events.put({'ui': 'connection_error', 'message': str(error)})
        threading.Thread(target=worker, daemon=True).start()

    def start(self):
        if self.running:
            return
        request = self.request_text.get('1.0', 'end').strip()
        if not request:
            messagebox.showinfo('Заявка', 'Опишите программу или выберите пример.', parent=self)
            return
        try:
            config = self.collect_settings()
        except Exception as error:
            messagebox.showerror('Настройки', str(error), parent=self)
            return
        references = self.reference_tests if request == self.example_request else None
        fault = self.fault.get()
        self.cancel = threading.Event()
        self.running = True
        self.team.configure(state='disabled')
        self.start_button.configure(state='disabled')
        self.stop_button.configure(state='normal')
        self.request_text.configure(state='disabled')
        self.fault_check.configure(state='disabled')
        for button in self.example_buttons:
            button.configure(state='disabled')
        self.progress.start(12)
        self.set_text(self.log, 'Вы: ' + request + '\n\n')
        for widget in self.plot_widgets:
            widget.destroy()
        self.plot_widgets.clear()
        def worker():
            try:
                Orchestrator(config, event=self.events.put, cancel=self.cancel).run(request, fault, references)
            except Exception as error:
                self.events.put({'ui': 'worker_error', 'message': str(error)})
        threading.Thread(target=worker, daemon=True).start()

    def stop(self):
        self.cancel.set()
        self.status.set('Остановка: текущий запрос модели может завершаться до своего таймаута.')

    def finish_ui(self):
        self.running = False
        self.progress.stop()
        self.team.configure(state='readonly')
        self.start_button.configure(state='normal')
        self.stop_button.configure(state='disabled')
        self.request_text.configure(state='normal')
        self.fault_check.configure(state='normal')
        for button in self.example_buttons:
            button.configure(state='normal')

    def poll(self):
        try:
            while True:
                event = self.events.get_nowait()
                ui = event.get('ui')
                if ui == 'models':
                    for name, url in event['urls'].items():
                        self.role_fields[name]['model_widget']['values'] = event['found'][url]
                    self.connection.set('Доступные модели: ' + ', '.join(sorted({m for ms in event['found'].values() for m in ms})))
                elif ui in {'connection_error', 'worker_error'}:
                    self.connection.set(event['message'])
                    if ui == 'worker_error':
                        self.finish_ui()
                        self.status.set(event['message'])
                else:
                    line = f'v{event["version"]} · {event["message"]}\n'
                    if event.get('issues'):
                        line += '\n'.join('  ' + str(x)[:1500] for x in event['issues']) + '\n'
                    self.log.configure(state='normal')
                    self.log.insert('end', line)
                    self.log.see('end')
                    self.log.configure(state='disabled')
                    self.status.set(event['message'][:160])
                    if event['stage'] == 'finished':
                        self.finish_ui()
                        self.last_folder = Path(event['result']['folder'])
                        self.result_label.set(('Программа принята. ' if event['result']['status'] == 'accepted'
                                               else 'Работа остановлена; готовой программы пока нет. ') + str(self.last_folder))
                        self.show_artifact('report.md')
                        self.show_inline_plot()
        except queue.Empty:
            pass
        self.after(150, self.poll)

    @staticmethod
    def set_text(widget, text):
        widget.configure(state='normal')
        widget.delete('1.0', 'end')
        widget.insert('1.0', text)
        widget.configure(state='disabled')

    def show_artifact(self, relative):
        if not self.last_folder:
            return
        target = self.last_folder / relative
        text = target.read_text(encoding='utf-8') if target.exists() else 'Этот материал отсутствует: программа ещё не прошла приёмку.'
        self.set_text(self.preview, text)

    def open_folder(self):
        if self.last_folder:
            subprocess.Popen(['xdg-open', str(self.last_folder)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def load_run(self, folder=None):
        if self.running:
            self.status.set('Дождитесь окончания текущей разработки.')
            return
        folder = folder or filedialog.askdirectory(initialdir=str(ROOT / 'runs'), title='Выберите папку запуска', parent=self)
        if folder:
            self.last_folder = Path(folder)
            history = self.last_folder / 'events.jsonl'
            request = self.last_folder / 'request.txt'
            if history.is_file() and request.is_file():
                original = request.read_text(encoding='utf-8')
                if not self.request_text.get('1.0', 'end').strip():
                    self.request_text.insert('1.0', original)
                messages = ['Вы: ' + original]
                for line in history.read_text(encoding='utf-8').splitlines():
                    try:
                        messages.append(json.loads(line)['message'])
                    except (ValueError, KeyError, TypeError):
                        continue
                for widget in self.plot_widgets:
                    widget.destroy()
                self.plot_widgets.clear()
                self.set_text(self.log, '\n'.join(messages) + '\n')
                self.status.set('Открыт сохранённый запуск ' + self.last_folder.name)
            self.result_label.set(folder)
            self.show_artifact('report.md')
            self.show_inline_plot()

    def show_inline_plot(self):
        if not self.last_folder:
            return
        source = self.last_folder / 'accepted/test_results.json'
        if not source.exists():
            return
        results = json.loads(source.read_text(encoding='utf-8'))
        # Prefer the default range over the first arbitrary test interval.
        for result in sorted(results, key=lambda row: bool(row.get('input', {}).get('stdin'))):
            if not result.get('passed'):
                continue
            try:
                plot = plot_from_stdout(result.get('stdout', ''))
                if plot is None:
                    continue
                widget = draw_plot(self.log, plot, self.font_size)
                self.plot_widgets.append(widget)
                self.log.configure(state='normal')
                self.log.insert('end', '\nКоманда: программа прошла приёмку. График её результата:\n')
                self.log.window_create('end', window=widget)
                self.log.insert('end', '\n')
                self.log.configure(state='disabled')
                self.tabs.select(self.work_tab)
                self.after_idle(lambda: self.log.see('end'))
                break
            except (ValueError, SyntaxError) as error:
                self.status.set('Ошибка отображения графика: ' + str(error))

    def close(self):
        if self.running:
            self.stop()
            self.status.set('Дождитесь остановки: сохраняю протокол. Затем окно можно закрыть.')
        else:
            self.destroy()
