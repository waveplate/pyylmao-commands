"""Typed decision models for commands and LLM tools."""

import llm

from .client import _number, request_decisions, request_decisions_sync


def format_decisions(response):
    lines = [f"Decisions by {response['model']}:"]
    for name, answer in response['answers'].items():
        kind = answer['type']
        if kind == 'refusal':
            value = 'Not answered (provider refusal)'
        elif kind == 'noul':
            value = f"Yes probability: {answer['noul']:.1%}"
        elif kind == 'choice':
            value = f"Choice: {answer['choice']}"
        elif kind == 'score':
            value = f"Score: {answer['score']:.3g}"
        else:
            value = 'Bounding box: ' + ', '.join(f'{key}={value:.3g}' for key, value in answer['box'].items())
        if kind != 'refusal' and 'confidence' in answer:
            value += f"; confidence {answer['confidence']:.1%}"
        lines.append(f'{name}: {value}')
        if answer.get('probabilities'):
            lines.append('  Probabilities: ' + ', '.join(f'{key} {value:.1%}' for key, value in answer['probabilities'].items()))
    usage = response['usage']
    cost = usage.get('cost')
    cost_text = f'${cost:.8f}' if _number(cost) else 'cost unavailable'
    lines.append(f"Usage: {usage.get('input_tokens', '?')} input, {usage.get('output_tokens', '?')} output; {cost_text}")
    return '\n'.join(lines)


def make_decisions(state: str | dict | list, questions: dict, model: str = '') -> str:
    """Get typed decisions with a small model and return answers with usage.

    Each named question needs type and instructions. Use noul for a yes
    probability with optional true/false descriptions, choice with option names
    mapped to descriptions, score with ordered descriptions (zero-based), or box
    for image coordinates on supported models. state can contain image_url parts.
    An empty model uses commands.decisions.model. Request logging follows
    commands.decisions.request_log.
    """
    return format_decisions(request_decisions_sync(state, questions, model=model or None))


class DecisionTools(llm.Toolbox):
    """Reusable decision tools without an IRC command trigger."""

    make_decisions = staticmethod(make_decisions)


def register_tools(register):
    register(DecisionTools().make_decisions, 'make_decisions')
