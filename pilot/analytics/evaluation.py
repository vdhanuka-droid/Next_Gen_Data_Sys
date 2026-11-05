from __future__ import annotations

import json
import math

INTEGER_FIELDS = {'trips', 'location_id', 'payment_type', 'hour'}


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f'Duplicate JSON key: {key}')
        result[key] = value
    return result


def evaluate(final: str | None, task: dict, expected: dict) -> dict:
    errors = []
    try:
        answer = json.loads(final or '', object_pairs_hook=unique_object, parse_constant=lambda value: (_ for _ in ()).throw(ValueError(value)))
        if not isinstance(answer, dict):
            raise ValueError('Final answer must be a JSON object')
    except (ValueError, TypeError) as error:
        return {'numeric_correct': False, 'both_sections_answered': False,
                'interpretation_present': False, 'errors': [f'Invalid final JSON: {error}']}
    complete = all(section in answer for section in task['output_schema'])
    for section, schema in task['output_schema'].items():
        actual = answer.get(section)
        wanted = expected[section]
        if schema['kind'] == 'object':
            actual, wanted = [actual], [wanted]
        if not isinstance(actual, list) or len(actual) != len(wanted) or any(not isinstance(row, dict) for row in actual):
            errors.append(f'{section}: wrong shape or row count')
            continue
        if not schema['ordered']:
            try:
                actual = sorted(actual, key=lambda r: r[schema['key']])
                wanted = sorted(wanted, key=lambda r: r[schema['key']])
            except (KeyError, TypeError):
                errors.append(f'{section}: missing or invalid group key')
                continue
        for index, (row, ref) in enumerate(zip(actual, wanted)):
            for field in schema['fields']:
                value, expected_value = row.get(field), ref[field]
                if field in INTEGER_FIELDS:
                    correct = type(value) is int and value == expected_value
                elif isinstance(expected_value, str):
                    correct = isinstance(value, str) and value.strip() == expected_value.strip()
                else:
                    correct = (type(value) in (float, int) and math.isfinite(value)
                               and abs(round(value, 6) - round(expected_value, 6)) <= 1.000001e-6)
                if not correct:
                    errors.append(f'{section}[{index}].{field}: expected {expected_value!r}, got {value!r}')
    interpretation = answer.get('interpretation')
    return {'numeric_correct': not errors, 'both_sections_answered': complete,
            'interpretation_present': isinstance(interpretation, str) and bool(interpretation.strip()),
            'errors': errors}


def reviewed_success(trial: dict, review: dict | None, allowed_sources=('human',)) -> bool:
    return bool(trial.get('success_auto') and review and review.get('evidence_ok') is True
                and review.get('interpretation_ok') is True and review.get('label_source') in allowed_sources)
