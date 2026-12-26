"""Bounded math interpreter and inline Tk chart; never executes model source."""
import ast
import json
import math
import operator

FUNCTIONS = {name: getattr(math, name) for name in ('sin', 'cos', 'tan', 'sqrt', 'exp', 'log', 'log10', 'sinh', 'cosh', 'tanh')}
FUNCTIONS['abs'] = abs
OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv, ast.Pow: operator.pow}


def expression(source):
    if not isinstance(source, str) or len(source) > 160:
        raise ValueError('Выражение должно содержать не более 160 символов')
    tree = ast.parse(source, mode='eval')
    if len(list(ast.walk(tree))) > 60:
        raise ValueError('Слишком сложное выражение')
    def visit(node, x, validate=False):
        if isinstance(node, ast.Constant) and type(node.value) in (int, float):
            value = float(node.value)
        elif isinstance(node, ast.Name) and node.id in ('x', 'pi', 'e'):
            value = {'x': x, 'pi': math.pi, 'e': math.e}[node.id]
        elif isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
            value = visit(node.operand, x, validate) * (-1 if isinstance(node.op, ast.USub) else 1)
        elif isinstance(node, ast.BinOp) and type(node.op) in OPS:
            a, b = visit(node.left, x, validate), visit(node.right, x, validate)
            if validate:
                return 1.0
            if isinstance(node.op, ast.Pow) and abs(b) > 100:
                raise ValueError('Слишком большая степень')
            value = OPS[type(node.op)](a, b)
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in FUNCTIONS and len(node.args) == 1 and not node.keywords:
            a = visit(node.args[0], x, validate)
            value = 1.0 if validate else FUNCTIONS[node.func.id](a)
        else:
            raise ValueError('Разрешены только x, pi, e, арифметика и математические функции')
        if not isinstance(value, (int, float)) or not math.isfinite(value) or abs(value) > 1e100:
            raise ValueError('Значение вне допустимого диапазона')
        return value
    visit(tree.body, 1.0, True)
    return lambda x: visit(tree.body, x)


def prepare_plot(payload):
    if not isinstance(payload, dict) or payload.get('type') != 'function_plot':
        raise ValueError('Ожидается function_plot')
    lo, hi = payload.get('x_min'), payload.get('x_max')
    if any(type(v) not in (int, float) or not math.isfinite(v) or abs(v) > 1e6 for v in (lo, hi)) or not lo < hi:
        raise ValueError('Границы должны быть конечными числами: x_min < x_max, |x| ≤ 1000000')
    functions = payload.get('functions')
    if not isinstance(functions, list) or not 1 <= len(functions) <= 6:
        raise ValueError('Нужно от 1 до 6 функций')
    title = payload.get('title', 'График функций')
    if not isinstance(title, str) or len(title) > 120:
        raise ValueError('Некорректный заголовок')
    curves = []
    for item in functions:
        if not isinstance(item, dict) or not isinstance(item.get('label'), str) or len(item['label']) > 80:
            raise ValueError('Некорректная подпись функции')
        evaluate = expression(item.get('expression'))
        points = []
        for i in range(401):
            x = lo + (hi - lo) * i / 400
            try:
                y = evaluate(x)
            except (ArithmeticError, ValueError):
                y = None
            points.append((x, y))
        if not any(y is not None for _, y in points):
            raise ValueError('Функция не определена на выбранном интервале')
        curves.append((item['label'], points))
    return {'title': title, 'x_min': lo, 'x_max': hi, 'curves': curves}


def plot_from_stdout(stdout):
    try:
        payload = json.loads(stdout)
    except (ValueError, TypeError):
        return None
    if isinstance(payload, dict) and payload.get('type') == 'function_plot':
        return prepare_plot(payload)
    return None


def draw_plot(parent, plot, font_size=lambda x: -x):
    import tkinter as tk
    canvas = tk.Canvas(parent, width=860, height=355, bg='#ffffff', highlightthickness=0)
    left, top, width, height = 65, 48, 760, 240
    values = sorted(y for _, points in plot['curves'] for _, y in points if y is not None)
    # Clip extreme tails (e.g. poles); label the visible y range on the axes.
    low, high = min(0, values[len(values)//100]), max(0, values[-1-len(values)//100])
    span = high - low or 2
    low, high = low - span * .07, high + span * .07
    xmin, xmax = plot['x_min'], plot['x_max']
    px = lambda x: left + (x-xmin)/(xmax-xmin)*width
    py = lambda y: top + height - (y-low)/(high-low)*height
    font = ('DejaVu Sans', font_size(13))
    canvas.create_text(left, 22, text=plot['title'], anchor='w', font=('DejaVu Sans', font_size(17), 'bold'), fill='#18354a')
    for i in range(6):
        x = xmin + (xmax-xmin)*i/5
        y = low + (high-low)*i/5
        canvas.create_line(px(x), top, px(x), top+height, fill='#e3eaf0')
        canvas.create_line(left, py(y), left+width, py(y), fill='#e3eaf0')
        canvas.create_text(px(x), top+height+14, text=f'{x:.3g}', font=font)
        canvas.create_text(left-8, py(y), text=f'{y:.3g}', anchor='e', font=font)
    if xmin <= 0 <= xmax:
        canvas.create_line(px(0), top, px(0), top+height, fill='#6b8090')
    canvas.create_line(left, py(0), left+width, py(0), fill='#6b8090')
    canvas.create_text(left+width+14, top+height, text='x', font=font)
    canvas.create_text(left, top-13, text='y', font=font)
    colors = ['#1768c4', '#d14742', '#208451', '#8646bc', '#b77600', '#00949e']
    for index, (label, points) in enumerate(plot['curves']):
        prev = None
        for x, y in points:
            current = (px(x), py(y)) if y is not None and low <= y <= high else None
            if prev and current and abs(prev[1]-current[1]) < height * .45:
                canvas.create_line(*prev, *current, fill=colors[index], width=2)
            prev = current
        canvas.create_text(left+index%3*250, 325+index//3*18, text='━ '+label, anchor='w', fill=colors[index], font=font)
    return canvas
