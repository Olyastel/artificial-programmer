import json
plot = {'type': 'function_plot', 'title': 'sin(x) и x²', 'x_min': -3, 'x_max': 3, 'functions': [{'label': 'sin(x)', 'expression': 'sin(x)'}, {'label': 'x²', 'expression': 'x**2'}]}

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
