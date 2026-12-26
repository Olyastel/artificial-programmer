"""Explicit, validated artifact contracts shared by isolated agents."""
import json

ROLES = {
    'analyst': 'Аналитик', 'developer': 'Программист', 'reviewer': 'Рецензент',
    'planner': 'Разработчик ПМИ', 'tester': 'Испытатель', 'acceptor': 'Приёмщик',
}


def obj(**properties):
    return {'type': 'object', 'properties': properties, 'required': list(properties),
            'additionalProperties': False}


def arr(item, minimum=0, maximum=30):
    return {'type': 'array', 'items': item, 'minItems': minimum, 'maxItems': maximum}


STR = {'type': 'string'}
BOOL = {'type': 'boolean'}
STRINGS = arr(STR)
VERDICT = obj(approved=BOOL, summary=STR, issues=STRINGS)
TEST = obj(id=STR, category={'type': 'string', 'enum': ['normal', 'boundary', 'error']},
           purpose=STR, requirement_ids=arr(STR, 1), stdin=STR, args=arr(STR, 0, 10),
           files=arr(obj(path=STR, content=STR), 0, 8),
           comparison={'type': 'string', 'enum': ['exact', 'json']},
           expected_stdout=STR, expected_stderr=STR,
           expected_exit={'type': 'integer', 'minimum': 0, 'maximum': 255})
SCHEMAS = {
    'analyst': obj(title=STR, requirements=arr(obj(id=STR, description=STR), 1, 15),
                   input_format=STR, output_format=STR, error_behavior=STR,
                   assumptions=STRINGS),
    'developer': obj(code=STR),
    'reviewer': VERDICT,
    'planner': obj(tests=arr(TEST, 3, 3)),
    'tester_predict': obj(predictions=arr(obj(test_id=STR, predicted_outcome=STR), 3, 20)),
    'tester_assess': VERDICT,
    'acceptor': VERDICT,
}

# Only these artifact keys may enter each role. No shared chat history exists.
ALLOWED = {
    'analyst': {'request'},
    'developer': {'specification', 'previous_code', 'feedback'},
    'reviewer': {'specification', 'code'},
    'planner': {'specification'},
    'tester_predict': {'specification', 'code', 'plan'},
    'tester_assess': {'specification', 'plan', 'predictions', 'test_results'},
    'acceptor': {'specification', 'code', 'review', 'plan', 'test_results', 'assessment'},
}


def validate(value, schema, path='$'):
    kind = schema['type']
    correct = {'object': isinstance(value, dict), 'array': isinstance(value, list),
               'string': isinstance(value, str), 'boolean': type(value) is bool,
               'integer': type(value) is int}[kind]
    if not correct:
        raise ValueError(f'{path}: expected {kind}')
    if 'enum' in schema and value not in schema['enum']:
        raise ValueError(f'{path}: invalid enum value')
    if kind == 'object':
        missing = set(schema['required']) - value.keys()
        extra = value.keys() - schema['properties'].keys()
        if missing or extra:
            raise ValueError(f'{path}: missing={sorted(missing)}, unexpected={sorted(extra)}')
        for key, child in schema['properties'].items():
            validate(value[key], child, f'{path}.{key}')
    elif kind == 'array':
        if not schema.get('minItems', 0) <= len(value) <= schema.get('maxItems', 100):
            raise ValueError(f'{path}: wrong item count')
        for i, item in enumerate(value):
            validate(item, schema['items'], f'{path}[{i}]')
    elif kind == 'integer':
        if not schema.get('minimum', -10**9) <= value <= schema.get('maximum', 10**9):
            raise ValueError(f'{path}: out of range')


def parse_response(raw, schema):
    text = raw.strip()
    if text.startswith('```'):
        text = '\n'.join(text.splitlines()[1:-1])
    result = json.loads(text)
    validate(result, schema)
    return result


def parse_code(raw):
    text = raw.strip()
    if text.startswith('```') and text.endswith('```'):
        text = '\n'.join(text.splitlines()[1:-1])
    if text.startswith('{'):
        try:
            value = json.loads(text)
            validate(value, SCHEMAS['developer'])
            return value
        except (ValueError, KeyError):
            pass
    return {'code': text}


def validate_plan(plan, spec):
    tests = plan['tests']
    if len({t['id'] for t in tests}) != len(tests):
        raise ValueError('Duplicate test IDs')
    if {t['category'] for t in tests} != {'normal', 'boundary', 'error'}:
        raise ValueError('PMI must cover normal, boundary and error inputs')
    required = {r['id'] for r in spec['requirements']}
    covered = {rid for t in tests for rid in t['requirement_ids']}
    if required != covered:
        missing = {r['id']: r['description'] for r in spec['requirements'] if r['id'] not in covered}
        raise ValueError('Fix requirement_ids: add missing requirement IDs to tests that cover them. '
                         f'Missing: {missing}. Remove unknown IDs: {sorted(covered - required)}. '
                         f'The complete set of IDs is {sorted(required)}.')
    for test in tests:
        if test['comparison'] == 'json':
            json.loads(test['expected_stdout'])
