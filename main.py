#!/usr/bin/env python3
"""Desktop application and headless demonstration entry point."""
import argparse
import json
from pathlib import Path
import sys
import signal
import threading

from agency.engine import ROOT, Orchestrator, default_config, write_json


def main():
    parser = argparse.ArgumentParser(description='Искусственный программист — локальная команда ИИ')
    parser.add_argument('--open-run', type=Path, help='Show an existing run in the dialogue')
    parser.add_argument('--cli', action='store_true')
    parser.add_argument('--task', type=Path, help='UTF-8 request file')
    parser.add_argument('--example', choices=['csv_sensors', 'text_stats', 'fixed_plot', 'function_plot'])
    parser.add_argument('--config', type=Path, default=ROOT / 'config.json')
    parser.add_argument('--model', help='Override the model for all roles')
    parser.add_argument('--inject-fault', action='store_true', help='Explicitly introduce a teaching fault in v1')
    parser.add_argument('--output', type=Path, default=ROOT / 'runs')
    args = parser.parse_args()
    config = json.loads(args.config.read_text(encoding='utf-8')) if args.config.exists() else default_config()
    if args.model:
        for role in config['roles'].values():
            role['model'] = args.model
    if args.cli:
        reference = None
        if args.example:
            data = json.loads((ROOT / 'examples' / (args.example + '.json')).read_text(encoding='utf-8'))
            request, reference = data['request'], data['reference_tests']
        elif args.task:
            request = args.task.read_text(encoding='utf-8')
        else:
            parser.error('--cli requires --task or --example')
        def display(e):
            print(f'[{e["stage"]}] v{e["version"]}: {e["message"]}', flush=True)
        cancel = threading.Event()
        signal.signal(signal.SIGINT, lambda *_: cancel.set())
        signal.signal(signal.SIGTERM, lambda *_: cancel.set())
        result = Orchestrator(config, args.output, display, cancel=cancel).run(request, args.inject_fault, reference)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result['status'] == 'accepted' else 1
    from agency.gui import App
    window = App(config, args.config)
    if args.open_run:
        window.after(100, window.load_run, args.open_run)
    window.mainloop()
    return 0


if __name__ == '__main__':
    sys.exit(main())
