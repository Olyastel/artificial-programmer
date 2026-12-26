"""Deterministic orchestration, bounded repair loops and audit artifacts."""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import threading
import time
import uuid

from .contracts import ALLOWED, ROLES, SCHEMAS, parse_response, parse_code, validate_plan
from .provider import OllamaProvider
from .sandbox import Sandbox
from .plots import plot_from_stdout
from .static_plot import plot_workflow, RangePlot

ROOT = Path(__file__).resolve().parent.parent


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')


def concise(test):
    """Bound diagnostics fed back into a small model. Disk logs stay complete."""
    result = {k:v for k,v in test.items() if k not in {'input','code_sha256','seconds'}}
    for key in ('stdout', 'stderr'):
        text = result.get(key, '')
        if len(text) > 480:
            result[key] = text[:200] + '…' + text[-240:]
    return result


def default_config():
    role = {'provider': 'ollama', 'url': 'http://127.0.0.1:11434', 'model': 'qwen2.5:1.5b',
            'temperature': 0, 'num_ctx': 4096, 'num_predict': 2048, 'timeout_seconds': 600}
    return {'roles': {name: dict(role) for name in ROLES}, 'max_versions': 3,
            'format_attempts': 2, 'test_timeout': 6,
            'environment': {'python': 'Python 3.10+', 'os': 'Linux',
                'libraries': 'Python standard library only',
                'input': 'stdin and optional read-only UTF-8 fixtures; command line arguments',
                'output': 'stdout; exact text or JSON specified in the request',
                'limits': 'One main.py; no network, no home, read-only /app; /tmp is temporary; 256 MiB RAM; 4 CPU seconds; 6 wall seconds per test'}}


class Cancelled(Exception):
    pass


class Orchestrator:
    def __init__(self, config, output_root=None, event=None, cancel=None, provider=None, sandbox=None):
        self.config = json.loads(json.dumps(config))
        self.output_root = Path(output_root or ROOT / 'runs')
        self.event_callback = event or (lambda event: None)
        self.cancel = cancel or threading.Event()
        self.provider = provider or OllamaProvider()
        self.sandbox = sandbox or Sandbox(config.get('test_timeout', 6))
        self.version = 0
        self.calls = 0
        self.events = []
        self.folder = None
        self.plot_flow = None

    def check_cancel(self):
        if self.cancel.is_set():
            raise Cancelled('Остановлено пользователем.')

    def emit(self, stage, message, **extra):
        entry = {'time': datetime.now(timezone.utc).isoformat(), 'stage': stage,
                 'message': message, 'version': self.version, **extra}
        self.events.append(entry)
        if self.folder:
            with (self.folder / 'events.jsonl').open('a', encoding='utf-8') as stream:
                stream.write(json.dumps(entry, ensure_ascii=False) + '\n')
        self.event_callback(entry)

    def ask(self, stage, artifacts, check=None):
        self.check_cancel()
        if set(artifacts) != ALLOWED[stage]:
            raise ValueError(f'Artifact boundary violation: {stage}: {set(artifacts)}')
        role = 'tester' if stage.startswith('tester_') else stage
        settings = self.config['roles'][role]
        prompt = (ROOT / 'prompts' / f'{stage}.txt').read_text(encoding='utf-8')
        common = (ROOT / 'prompts' / 'common.txt').read_text(encoding='utf-8')
        schema = SCHEMAS[stage]
        output_instruction = ('Return only complete Python source, no JSON wrapper or explanations.'
                              if stage == 'developer' else 'Return only a JSON object. JSON schema:\n' + json.dumps(schema))
        base = {'environment': self.config['environment'], 'artifacts': artifacts}
        raw_code = stage == 'developer' and not self.plot_flow
        if self.plot_flow:
            common, output_instruction = '', ''
            prompt, schema = self.plot_flow.contract(stage)
            compact = dict(artifacts)
            if 'plan' in compact:
                compact['plan'] = [{k:t[k] for k in ('id','stdin','expected_stdout')} for t in artifacts['plan']['tests']]
            if 'test_results' in compact:
                compact['test_results'] = [dict(id=t['id'],passed=True,exit_code=t['exit_code'])
                                           if t['passed'] else t for t in artifacts['test_results']]
                prompt += ' passed=true means stdout matches expected JSON, stderr empty, exit 0.'
            base = {'artifacts': compact}
        error = None
        previous_response = None
        for attempt in range(1, self.config.get('format_attempts', 2) + 1):
            self.check_cancel()
            messages = [
                {'role': 'system', 'content': common + '\n' + prompt + '\n' + output_instruction},
                {'role': 'user', 'content': json.dumps(base, ensure_ascii=False) +
                 ('\nCorrect YOUR previous response below. Preserve valid content; fix the listed contract error. '
                   + ('Return corrected Python source only.\n' if raw_code else 'Return the complete corrected JSON object.\n') + json.dumps({
                      'contract_error': error, 'your_previous_response': previous_response}, ensure_ascii=False)
                  if error else '')},
            ]
            self.calls += 1
            record = {'call': self.calls, 'stage': stage, 'role': role, 'settings': settings,
                      'version': self.version, 'attempt': attempt, 'input': messages,
                      'artifact_keys': sorted(artifacts), 'timestamp': datetime.now(timezone.utc).isoformat()}
            name = self.folder / 'calls' / f'{self.calls:03d}_{stage}.json'
            record['state'] = 'started'
            write_json(name, record)
            self.emit(stage, f'{ROLES[role]} · {settings["model"]}' + (f' · повтор формата {attempt}' if attempt > 1 else ''))
            start = time.monotonic()
            try:
                raw, metrics = self.provider.complete(settings, messages, None if raw_code else schema)
                record['output'] = raw
                previous_response = raw
                record['metrics'] = metrics
                result = parse_code(raw) if raw_code else parse_response(raw, schema)
                if self.plot_flow:
                    result = self.plot_flow.expand(stage, result)
                    record['expanded'] = result
                if 'approved' in result and result['approved'] and result['issues']:
                    raise ValueError('approved=true requires an empty issues list')
                if check:
                    check(result)
                record['valid'] = True
                if stage == 'analyst':
                    answer = result['title'] + '\n' + '\n'.join(item['id'] + ': ' + item['description'] for item in result['requirements'])
                elif stage == 'developer':
                    answer = 'Подготовлен исходный код (' + str(len(result['code'].splitlines())) + ' строк).'
                elif stage == 'planner':
                    answer = '\n'.join(item['id'] + ': ' + item['purpose'] for item in result['tests'])
                elif stage == 'tester_predict':
                    answer = '\n'.join(item['test_id'] + ': ' + item['predicted_outcome'] for item in result['predictions'])
                else:
                    answer = result['summary']
                self.emit('reply', ROLES[role] + ': ' + answer)
                return result
            except (ValueError, KeyError) as exc:
                error = str(exc)
                record['valid'] = False
                record['error'] = error
                self.emit(stage, f'Уточняю ответ: {error}')
            except Exception as exc:
                record['error'] = str(exc)
                raise
            finally:
                record['state'] = 'finished'
                record['seconds'] = round(time.monotonic() - start, 3)
                write_json(name, record)
                self.check_cancel()
        raise ValueError(f'{ROLES[role]}: ответ не соответствует формату после повторов: {error}')

    def run(self, request, inject_fault=False, reference_tests=None):
        if not request.strip() or len(request) > 16000:
            raise ValueError('Заявка должна содержать от 1 до 16000 символов.')
        if not 1 <= int(self.config['max_versions']) <= 10:
            raise ValueError('Лимит версий: от 1 до 10.')
        self.folder = self.output_root / (datetime.now().strftime('%Y%m%d_%H%M%S') + '_' + uuid.uuid4().hex[:6])
        self.folder.mkdir(parents=True)
        (self.folder / 'calls').mkdir()
        (self.folder / 'versions').mkdir()
        write_json(self.folder / 'config.json', self.config)
        (self.folder / 'request.txt').write_text(request, encoding='utf-8')
        if reference_tests:
            write_json(self.folder / 'reference_tests.json', reference_tests)
        status, reason = 'failed', 'Не завершено'
        code = ''
        feedback = []
        plan = None
        final_tests = []
        acceptance = None
        try:
            self.emit('preflight', 'Проверяю изолированный запуск Python')
            self.sandbox.preflight()
            self.plot_flow = plot_workflow(request, reference_tests)
            if self.plot_flow:
                mode = 'График с вводом границ' if isinstance(self.plot_flow, RangePlot) else 'График без ввода'
                self.emit('plot', mode + '. Проверяю формулы и собираю программу вывода JSON.')
            specification = self.ask('analyst', {'request': request}, self.check_spec)
            # Original request is included in the normative specification, never silently replaced.
            specification['original_request'] = request
            write_json(self.folder / 'specification.json', specification)
            for version in range(1, self.config['max_versions'] + 1):
                self.check_cancel()
                self.version = version
                target = self.folder / 'versions' / f'v{version:02d}'
                target.mkdir()
                draft = self.ask('developer', {'specification': specification,
                    'previous_code': code, 'feedback': feedback})
                code = draft['code']
                if len(code) > 60000 or not code.strip():
                    raise ValueError('Код пустой или превышает ограничение MVP: 60000 символов.')
                if inject_fault and version == 1:
                    (target / 'before_demo_fault.py').write_text(code, encoding='utf-8')
                    code += '\nraise RuntimeError("DEMO_INJECTED_FAULT: remove this intentional teaching fault")\n'
                    self.emit('demo_fault', 'В первую версию намеренно внесён учебный дефект; исходник сохранён.')
                (target / 'main.py').write_text(code, encoding='utf-8')
                digest = hashlib.sha256(code.encode()).hexdigest()
                write_json(target / 'source.json', {'sha256': digest, 'demo_fault': inject_fault and version == 1})
                try:
                    compile(code, 'main.py', 'exec')
                except SyntaxError as exc:
                    feedback = [f'Syntax error line {exc.lineno}: {exc.msg}']
                    write_json(target / 'syntax_error.json', feedback)
                    self.emit('repair', 'Синтаксическая ошибка → доработка', issues=feedback)
                    continue
                if 'function_plot' in request and not self.plot_flow:
                    import ast
                    imports = [node for node in ast.walk(ast.parse(code)) if isinstance(node, (ast.Import, ast.ImportFrom))]
                    modules = [name.name for node in imports for name in node.names]
                    modules.extend(node.module or '' for node in imports if isinstance(node, ast.ImportFrom))
                    if any(m.split('.')[0] in ('matplotlib', 'tkinter', 'numpy', 'pylab') for m in modules):
                        feedback = ['Only print JSON with type function_plot using json.dumps. The UI plots it. Remove GUI and third-party imports.']
                        self.emit('repair', 'График рисует интерфейс. Возвращаю код на доработку.', issues=feedback)
                        continue
                review = self.ask('reviewer', {'specification': specification, 'code': code})
                write_json(target / 'review.json', review)
                if not review['approved']:
                    feedback = review['issues'] or [review['summary']]
                    self.emit('repair', 'Замечания рецензента → доработка', issues=feedback)
                    continue
                if plan is None:
                    plan = self.ask('planner', {'specification': specification},
                                    lambda value: validate_plan(value, specification))
                    write_json(self.folder / 'plan.json', plan)
                effective_plan = {'tests': plan['tests'] + (reference_tests or [])}
                write_json(target / 'plan.json', effective_plan)
                prediction = self.ask('tester_predict', {'specification': specification,
                    'code': code, 'plan': effective_plan}, lambda value: self.check_prediction(value, effective_plan))
                write_json(target / 'prediction.json', prediction)
                self.emit('execution', f'Запускаю {len(effective_plan["tests"])} испытаний в изоляции')
                results = []
                for case in effective_plan['tests']:
                    self.check_cancel()
                    result = self.sandbox.execute(code, case, self.cancel)
                    try:
                        plot_from_stdout(result.get('stdout', ''))
                    except (ValueError, SyntaxError, OverflowError) as error:
                        result['passed'] = False
                        result['render_error'] = str(error)
                    result['code_sha256'] = digest
                    results.append(result)
                    write_json(target / 'test_results.json', results)
                    self.emit('test', ('Пройден: ' if result['passed'] else 'Не пройден: ') + case['id'])
                final_tests = results
                # Inputs and expected values are already in the plan. Avoid duplicating
                # them in a small local model's context; keep the complete disk protocol.
                model_results = [concise(test) for test in results]
                assessment = self.ask('tester_assess', {'specification': specification,
                    'plan': effective_plan, 'predictions': prediction, 'test_results': model_results})
                write_json(target / 'assessment.json', assessment)
                failed = [test for test in results if not test['passed']]
                if failed or not assessment['approved']:
                    feedback = assessment['issues'][:3]
                    for test in failed[:2]:
                        case = test['input']
                        facts = dict(concise(test), stdin=case['stdin'][:200],
                                     expected_stdout=case['expected_stdout'][:400],
                                     expected_exit=case['expected_exit'])
                        feedback.append(json.dumps(facts, ensure_ascii=False))
                    if not feedback:
                        feedback = [assessment['summary']]
                    self.emit('repair', 'Испытания выявили замечания → доработка', issues=feedback)
                    continue
                acceptance = self.ask('acceptor', {'specification': specification, 'code': code,
                    'review': review, 'plan': effective_plan, 'test_results': model_results, 'assessment': assessment})
                write_json(target / 'acceptance.json', acceptance)
                if not acceptance['approved']:
                    feedback = acceptance['issues'] or [acceptance['summary']]
                    self.emit('repair', 'Замечания приёмщика → доработка', issues=feedback)
                    continue
                accepted = self.folder / 'accepted'
                accepted.mkdir()
                (accepted / 'main.py').write_text(code, encoding='utf-8')
                write_json(accepted / 'test_results.json', results)
                write_json(accepted / 'acceptance.json', acceptance)
                (accepted / 'RUN.txt').write_text('Python 3, только стандартная библиотека.\n'
                    'Запуск: python3 main.py\nФормат ввода: ' + specification['input_format'] +
                    '\nФормат вывода: ' + specification['output_format'] + '\n', encoding='utf-8')
                status, reason = 'accepted', acceptance['summary']
                self.emit('accepted', 'Программа принята. Код и протокол сохранены.', sha256=digest)
                break
            else:
                status, reason = 'iteration_limit', 'Лимит версий исчерпан. ' + '\n'.join(feedback)
        except Cancelled as exc:
            status, reason = 'cancelled', str(exc)
            self.emit('cancelled', reason)
        except Exception as exc:
            status, reason = 'error', f'{type(exc).__name__}: {exc}'
            self.emit('error', reason)
        summary = {'status': status, 'reason': reason, 'versions': self.version,
                   'calls': self.calls, 'folder': str(self.folder), 'demo_fault': inject_fault,
                   'tests_in_last_execution': len(final_tests),
                   'tests_passed_in_last_execution': sum(x['passed'] for x in final_tests),
                   'accepted_code': str(self.folder / 'accepted' / 'main.py') if status == 'accepted' else None}
        write_json(self.folder / 'summary.json', summary)
        self.report(summary)
        self.emit('finished', 'Работа завершена: ' + status, result=summary)
        return summary

    @staticmethod
    def check_spec(value):
        ids = [r['id'] for r in value['requirements']]
        if len(set(ids)) != len(ids):
            raise ValueError('Requirement IDs must be unique')

    @staticmethod
    def check_prediction(value, plan):
        ids = [p['test_id'] for p in value['predictions']]
        if len(set(ids)) != len(ids) or set(ids) != {t['id'] for t in plan['tests']}:
            raise ValueError('Return one prediction per PMI test ID')

    def report(self, summary):
        labels = {'accepted': 'ПРИНЯТО', 'iteration_limit': 'ЛИМИТ ДОРАБОТОК',
                  'error': 'ОШИБКА СИСТЕМЫ', 'cancelled': 'ОСТАНОВЛЕНО', 'failed': 'НЕ ЗАВЕРШЕНО'}
        lines = ['# Отчёт о разработке', '', f'**Результат: {labels[summary["status"]]}**', '',
                 summary['reason'], '', f'Версий: {self.version}. Вызовов моделей: {self.calls}.',
                 f'Последние натурные испытания: {summary["tests_passed_in_last_execution"]}/{summary["tests_in_last_execution"]}.', '',
                 '## Исполнители', '']
        lines += [f'- {ROLES[k]}: {v["provider"]} / {v["model"]}, температура {v["temperature"]}.'
                  for k, v in self.config['roles'].items()]
        lines += ['', '## Ход работы', '']
        lines += [f'- v{e["version"]}: {e["message"]}' for e in self.events]
        lines += ['', '## Материалы', '', '- `calls/`: точные запросы и ответы; отдельная история каждого вызова.',
                  '- `versions/`: все версии, рецензии, прогнозы, ПМИ и фактические результаты.',
                  '- `specification.json`, `plan.json`: ТЗ и неизменная между доработками ПМИ.',
                  '- `events.jsonl`: переходы и причины возвратов.', '']
        if summary['status'] == 'accepted':
            lines += ['Готовая испытанная версия находится в `accepted/main.py`. Инструкция — `accepted/RUN.txt`.']
        else:
            lines += ['Готовая версия не выдавалась. Черновики в `versions/` не прошли полный цикл приёмки.']
        if summary['demo_fault']:
            lines += ['', 'В первой версии намеренно внесён учебный дефект; это отмечено в журнале.']
        lines += ['', 'Прохождение выбранных тестов не доказывает корректность на всех возможных входах.']
        (self.folder / 'report.md').write_text('\n'.join(lines) + '\n', encoding='utf-8')
