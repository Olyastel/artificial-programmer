import json
import math
from pathlib import Path
import unittest
from agency.plots import expression, prepare_plot, plot_from_stdout
from agency.contracts import parse_code

class PlotTests(unittest.TestCase):
    def payload(self):
        return {'type':'function_plot','title':'Functions','x_min':-3,'x_max':3,
                'functions':[{'label':'sin(x)','expression':'sin(x)'},{'label':'square','expression':'x**2'}]}

    def test_fixed_request(self):
        from agency.static_plot import recognize, StaticPlot
        request = json.loads((Path(__file__).resolve().parents[1]/'examples/fixed_plot.json').read_text())['request']
        data = recognize(request)
        self.assertEqual((data['x_min'],data['x_max']),(-6,6))
        graph = StaticPlot(data)
        self.assertEqual(list(graph.fields.values()), ['sin(x)','cos(x)','x/2'])
        with self.assertRaises(ValueError):
            graph.expand('developer', dict(graph.fields,y1='-sin(x)'))
        self.assertIsNone(recognize(request.replace('Ввод не требуется.', 'Прочитай границы из stdin.')))

    def test_range_program(self):
        from agency.static_plot import plot_workflow, RangePlot
        from agency.sandbox import Sandbox
        data = json.loads((Path(__file__).resolve().parents[1]/'examples/function_plot.json').read_text())
        for refs in (None, data['reference_tests']):
            flow = plot_workflow(data['request'], refs)
            self.assertIsInstance(flow, RangePlot)
            self.assertEqual(len(flow.contract('tester_predict')[1]['required']), 7 if refs else 3)
        code = flow.expand('developer', flow.fields)['code']
        runner = Sandbox()
        for case in data['reference_tests']:
            with self.subTest(case=case['id']):
                self.assertTrue(runner.execute(code, case)['passed'])
        for text in ['[]', 'null', '{"x_min":0,"x_max":Infinity}', '{"x_min":-2,"x_max":1000001}', 'not json']:
            case = dict(data['reference_tests'][-1], stdin=text)
            self.assertTrue(runner.execute(code, case)['passed'])

    def test_short_request(self):
        from agency.static_plot import recognize
        plot = recognize('Построй графики sin(x) и x² от −5 до 5')
        self.assertEqual(plot['functions'][1]['expression'],'x**2')
        self.assertEqual(plot['x_min'],-5)

    def test_curves(self):
        chart = prepare_plot(self.payload())
        self.assertEqual(len(chart['curves']),2)
        self.assertEqual(len(chart['curves'][0][1]),401)
        self.assertAlmostEqual(chart['curves'][0][1][0][1],math.sin(-3))
        self.assertEqual(chart['curves'][1][1][-1][1],9)

    def test_reject_executable_expressions(self):
        for source in ['__import__("os").system("id")','x.real','[x for x in range(10)]','open("file")','lambda: 1','sin(x, 2)','x[0]']:
            with self.subTest(source=source), self.assertRaises((ValueError,SyntaxError)):
                expression(source)

    def test_reject_bounds(self):
        for lo,hi in [(True,3),(3,3),(5,1),(float('nan'),3),(-1,float('inf')),(-1e8,2)]:
            with self.subTest(bounds=(lo,hi)),self.assertRaises(ValueError):
                prepare_plot(dict(self.payload(),x_min=lo,x_max=hi))

    def test_domain_gap(self):
        data=self.payload();data['functions']=[{'label':'pole','expression':'1/x'}]
        points=prepare_plot(data)['curves'][0][1]
        self.assertIsNone(points[200][1])

    def test_bounded_power(self):
        with self.assertRaises(ValueError):
            expression('9**999999999')(0)

    def test_non_plot(self):
        self.assertIsNone(plot_from_stdout('hello'))
        self.assertIsNone(plot_from_stdout('{"sum": 42}'))

    def test_code_formats(self):
        for raw in ['print(1)','```python\nprint(1)\n```','{"code":"print(1)"}']:
            self.assertEqual(parse_code(raw)['code'].strip(),'print(1)')

if __name__=='__main__':
    unittest.main()
