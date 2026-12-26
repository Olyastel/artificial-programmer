"""Compile declarative function plots into console programs."""
import json
import re
from .contracts import obj, STR, VERDICT
from .plots import prepare_plot


def recognize(request):
    text = request.lower().replace('−', '-').replace('²', '**2').replace('^', '**')
    if 'ввод' in text and not re.search(r'ввод(?:а)? не (?:требуется|нужен)|без ввода', text):
        return None
    match = re.search(r'(?:график(?:ов|и|а)?|построй|нарисуй)\s+(?:график(?:ов|и|а)?\s+)?(?:функци[ий]\s+)?(.+?)\s+(?:на (?:интервале|отрезке) )?от ([-+]?\d+(?:\.\d+)?) до ([-+]?\d+(?:\.\d+)?)(?=\s|[.,]|$)', text)
    if not match or re.search(r'stdin|x_min|x_max|в файли?|сохрани|дополнительно', text):
        return None
    title = re.search(r'заголовок\s*[:—-]?\s*[«"]([^»"]+)[»"]', request, re.I)
    if 'заголовок' in text and not title:
        return None
    formulas = [s.replace(' ', '') for s in re.split(r',|\s+и\s+', match[1])]
    data = dict(type='function_plot', title=title[1] if title else 'График функций',
                x_min=float(match[2]), x_max=float(match[3]),
                functions=[dict(label=s, expression=s) for s in formulas])
    try:
        prepare_plot(data)
    except (ValueError, SyntaxError, ArithmeticError):
        return None
    return data


class StaticPlot:
    def __init__(self, data):
        self.data = data
        self.fields = {f'y{i}': f['expression'] for i, f in enumerate(data['functions'], 1)}
        self.tests = {'T1': '', 'T2': '\n', 'T3': 'invalid input'}

    def program_body(self):
        return 'print(json.dumps(plot, ensure_ascii=False))\n'

    def rules(self):
        return 'Fixed plot. No input. Ignore any stdin. Print the same function_plot JSON once, exit 0, empty stderr. The UI draws it. Return JSON only. '

    def contract(self, stage):
        rules = self.rules()
        if stage in ('analyst', 'developer', 'planner'):
            task = dict(analyst='Extract formulas in order from the request.',
                        developer='Implement the plot as expression strings. Python wrapper supplied by engine.',
                        planner='Independently specify expected formulas and a short test purpose for each input: T1 empty, T2 newline, T3 junk.')[stage]
            fields = {k:dict(type='string', enum=list(self.fields.values())) for k in self.fields}
            if stage == 'planner':
                fields.update(dict.fromkeys(self.tests, STR))
            return rules + task + ' Use Python syntax without math. prefix. Ordered formula slots: ' + str(self.fields), obj(**fields)
        if stage == 'tester_predict':
            return rules + 'Predict the result for T1, T2, T3 in a few words each.', obj(**dict.fromkeys(self.tests, STR))
        task = {'reviewer':'Review the Python source against the requested plot.',
                'tester_assess':'Assess actual results. Reject any failed test.',
                'acceptor':'Decide acceptance based on review, actual tests and assessment. Reject any failure.'}[stage]
        return rules + task + ' Give approved boolean, brief summary, issues (empty if approved).', VERDICT

    def expand(self, stage, answer):
        if stage == 'tester_predict':
            return dict(predictions=[dict(test_id=k, predicted_outcome=answer[k]) for k in self.tests])
        if stage not in ('analyst', 'developer', 'planner'):
            return answer
        formulas = [answer[k].strip().replace(' ', '').replace('math.', '').replace('^', '**') for k in self.fields]
        if formulas != list(self.fields.values()):
            raise ValueError('Preserve exact requested formulas in order: ' + str(self.fields))
        payload = dict(self.data, functions=[dict(item, expression=f) for item, f in zip(self.data['functions'], formulas)])
        if stage == 'analyst':
            return dict(title=payload['title'], requirements=[
                dict(id='R1', description='Ввод не требуется. Посторонний ввод игнорируется.'),
                dict(id='R2', description=', '.join(formulas) + f" на [{payload['x_min']:g}, {payload['x_max']:g}]"),
                dict(id='R3', description='Вернуть function_plot для показа в диалоге.')],
                input_format='No input', output_format=json.dumps(payload, ensure_ascii=False),
                error_behavior='Ignore stdin, exit 0, empty stderr', assumptions=['Ignore unsolicited stdin'])
        if stage == 'developer':
            return dict(code=f'import json\nplot = {payload!r}\n' + self.program_body())
        return dict(tests=[dict(id=k, category=cat, purpose=answer[k], requirement_ids=['R1','R2','R3'],
                     stdin=v, args=[], files=[], comparison='json', expected_stdout=json.dumps(payload, ensure_ascii=False),
                     expected_stderr='', expected_exit=0)
                     for (k,v),cat in zip(self.tests.items(), ('normal','boundary','error'))])


RANGE_PROGRAM = '''
import sys

def render(raw):
    if not raw.strip():
        return plot
    try:
        data = json.loads(raw)
        lo, hi = data['x_min'], data['x_max']
        if (type(lo) in (float, int) and type(hi) in (float, int)
                and -1000000 <= lo < hi <= 1000000):
            return dict(plot, x_min=lo, x_max=hi)
    except (ValueError, KeyError, TypeError, RecursionError):
        pass
    return {'error': 'invalid_input'}

print(json.dumps(render(sys.stdin.read()), ensure_ascii=False))
'''


class RangePlot(StaticPlot):
    """JSON range input with a default plot and explicit invalid-input result."""
    def program_body(self):
        return RANGE_PROGRAM

    def __init__(self, data, references):
        super().__init__(data)
        self.tests = {'T1': '{"x_min":-1,"x_max":4}', 'T2': '', 'T3': '{'}
        self.ids = list(self.tests) + [case['id'] for case in references or []]

    def rules(self):
        return ('Read JSON stdin. Empty input uses the default plot. Only numeric non-bool '
                 'bounds -1000000 <= x_min < x_max <= 1000000 are valid. Invalid input prints '
                 '{"error":"invalid_input"}. Print JSON once, empty stderr, exit 0. '
                 'The UI draws function_plot. Return JSON only. ')

    def contract(self, stage):
        if stage == 'tester_predict':
            outcome = dict(type='string', enum=['default_plot','custom_plot','invalid_input','exception'])
            return self.rules() + 'Classify predicted program output for each test ID: ' + ', '.join(self.ids), obj(**dict.fromkeys(self.ids, outcome))
        prompt, schema = super().contract(stage)
        return prompt.replace('T1 empty, T2 newline, T3 junk', 'T1 range [-1,4], T2 empty defaults, T3 malformed JSON'), schema

    def expand(self, stage, answer):
        if stage == 'tester_predict':
            labels = dict(default_plot='График с исходными границами', custom_plot='График с заданными границами',
                          invalid_input='Сообщение invalid_input', exception='Исключение при запуске')
            return dict(predictions=[dict(test_id=k, predicted_outcome=labels[answer[k]]) for k in self.ids])
        result = super().expand(stage, answer)
        if stage == 'analyst':
            result['requirements'][0]['description'] = 'Границы из JSON или исходный диапазон при пустом вводе.'
            result.update(input_format='Optional JSON stdin, numeric x_min and x_max, excluding bool',
                          error_behavior='Invalid input or bounds outside -1000000 <= x_min < x_max <= 1000000 print {"error":"invalid_input"}, exit 0',
                          assumptions=[])
        elif stage == 'planner':
            outputs = [dict(self.data,x_min=-1,x_max=4), self.data, {'error':'invalid_input'}]
            for case, expected in zip(result['tests'], outputs):
                case['expected_stdout'] = json.dumps(expected, ensure_ascii=False)
                case['purpose'] = {'T1':'Применить переданные границы от −1 до 4',
                                   'T2':'Использовать исходные границы при пустом вводе',
                                   'T3':'Обработать повреждённый JSON'}[case['id']]
        return result


def plot_workflow(request, references):
    if all(key in request for key in ('stdin','function_plot','invalid_input','1000000','x_min','x_max')):
        for match in re.finditer(r'\{\s*"type"\s*:\s*"function_plot"', request):
            try:
                data, _ = json.JSONDecoder().raw_decode(request[match.start():])
                prepare_plot(data)
                return RangePlot(data, references)
            except (KeyError, ValueError, SyntaxError, ArithmeticError):
                continue
    fixed = recognize(request) if not references else None
    return StaticPlot(fixed) if fixed else None
