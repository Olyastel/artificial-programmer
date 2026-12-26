import json

plot = {'type': 'function_plot', 'title': 'Сравнение функций', 'x_min': -6.0, 'x_max': 6.0, 'functions': [{'label': 'sin(x)', 'expression': 'sin(x)'}, {'label': 'cos(x)', 'expression': 'cos(x)'}, {'label': 'x/2', 'expression': 'x/2'}]}
print(json.dumps(plot, ensure_ascii=False))
