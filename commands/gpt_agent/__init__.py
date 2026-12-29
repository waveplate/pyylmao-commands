"""Expose model discovery and task delegation as GPT tools.

Add ``gpt_agent`` to the ``enabled`` list in ``config.json``. For an IRC GPT
model with tool support, use ``tools=list_agent_models,spawn_agent`` in the
prompt. Models, the tool allowlist, and limits live under ``commands.gpt_agent``
in KV. See ``README.md`` for the settings.

Python callers that request tools must have a caller identity in an
active ``pyylmao.llm_usage`` scope. Open it with ``begin_scope(..., user=user)``
and close it with ``end_scope(token)`` in a ``finally`` block.
"""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
import math

import llm

from pyylmao.acl import acl_manager
from pyylmao.kv.backends.sqlite import KvContext
from pyylmao.llm_usage import (
    begin_scope, current_scope, end_scope, ensure_budget_available, record_auxiliary_usage,
)

from ..gpt.billing import InvocationBudget, _calculate_billing, check_mtok_price_limit, extract_usages
from ..gpt.common import PyyModel
from ..gpt.tools import get_all_command_tools, get_invocation_limits


def _models():
    configured = KvContext('commands.gpt_agent').get('models', default={}).expect()
    if isinstance(configured, list):
        configured = {model: model for model in configured if isinstance(model, str)}
    if not isinstance(configured, dict):
        raise ValueError('commands.gpt_agent.models must be a map or a list of model IDs')
    models = {}
    for name, spec in configured.items():
        if isinstance(spec, str):
            spec = {'model': spec}
        if (not isinstance(name, str) or not name.strip() or not isinstance(spec, dict)
                or not isinstance(spec.get('model'), str) or not spec['model'].strip()
                or not isinstance(spec.get('options', {}), dict)):
            raise ValueError('Each subagent model needs a name, model ID, and optional options map')
        models[name] = spec
    return models


def list_agent_models() -> str:
    """List configured subagent overrides with their exact model IDs and descriptions.

    Pass a listed name or ID to ``spawn_agent`` to choose a model.
    """
    models = _models()
    if not models:
        return 'No subagent models configured in commands.gpt_agent.models.'
    lines = ['Available subagent models:']
    for name, spec in models.items():
        description = str(spec.get('description', '')).strip()
        lines.append(f"{name}: {spec['model']}" + (f' — {description}' if description else ''))
    return '\n'.join(lines)


def _limit(cfg, name, default, *, integer=True):
    value = cfg.get(name, default=default).expect()
    if (not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value)
            or value < 0 or (integer and not float(value).is_integer())):
        raise ValueError(f'commands.gpt_agent.{name} must be a non-negative number')
    return int(value) if integer else float(value)


def _selected_tools(names, user, cfg):
    if not names:
        return []
    if user is None:
        raise ValueError('Subagent tools require a caller identity from pyylmao.llm_usage.begin_scope')
    if not isinstance(names, list) or not all(isinstance(name, str) and name for name in names):
        raise ValueError('tool_names must be a list of registered tool names')
    allowed = cfg.get('allowed_tools', default=None).expect()
    if allowed is not None and (not isinstance(allowed, list) or not all(isinstance(name, str) for name in allowed)):
        raise ValueError('commands.gpt_agent.allowed_tools must be a list or null')
    registry = get_all_command_tools()
    selected = []
    for name in dict.fromkeys(names):
        tool = registry.get(name)
        if not isinstance(tool, llm.Tool):
            raise ValueError(f'Unknown subagent tool: {name}')
        if (name in ('spawn_agent', 'spawn_agents', 'enable_tools')
                or getattr(tool.implementation, '__module__', '') == __name__):
            raise ValueError(f'Subagents cannot enable or spawn more agents: {name}')
        if allowed is not None and name not in allowed:
            raise ValueError(f'Tool is not configured for subagents: {name}')
        if not acl_manager.is_allowed(user, tool.name, default_allow=True):
            raise ValueError(f'Permission denied for subagent tool: {name}')
        selected.append(tool)
    return selected


def _cap_options(budget, model, options):
    budget.cap_completion(options, model=model)
    fields = getattr(model.Options, 'model_fields', {})
    key = next((key for key in ('max_tokens', 'max_output_tokens', 'num_predict') if key in fields), None)
    scope = current_scope()
    while key and scope:
        ancestor = scope.budget
        if ancestor and ancestor.max_completion:
            remaining = ancestor.max_completion - ancestor.completion_tokens
            options[key] = min(options.get(key, remaining), remaining)
        scope = scope.parent


def _agent_model(cfg, model_name, invoking_model):
    if not model_name and invoking_model is not None:
        return invoking_model.trigger, invoking_model, {}

    models = _models()
    if not models:
        raise ValueError('No subagent models configured in commands.gpt_agent.models')
    model_name = model_name or cfg.get('default_model', default=next(iter(models))).expect(str)
    spec = models.get(model_name)
    if spec is None:
        spec = next((spec for spec in models.values() if spec['model'] == model_name), None)
    if spec is None:
        raise ValueError(f'Model is not configured for subagents: {model_name}; use list_agent_models')
    return model_name, PyyModel(spec['model']), dict(spec.get('options', {}))


def _run_agent(task, model_name, context, tool_names, invoking_model, completion_limit):
    cfg = KvContext('commands.gpt_agent')
    if not isinstance(task, str) or not task.strip() or not isinstance(context, str):
        raise ValueError('Provide a non-empty task and optional context text')
    max_bytes = _limit(cfg, 'max_request_bytes', 128000)
    if not max_bytes or len((task + context).encode('utf-8')) > max_bytes:
        raise ValueError(f'Subagent task and context exceed max_request_bytes ({max_bytes})')
    ensure_budget_available()
    parent = current_scope()
    tools = _selected_tools(tool_names, getattr(parent, 'user', None), cfg)
    model_name, model, options = _agent_model(cfg, model_name, invoking_model)
    allowed, reason = check_mtok_price_limit(model)
    if not allowed:
        raise ValueError(f'Subagent model price limit exceeded: {reason}')
    if tools and not model.supports_tools:
        raise ValueError(f'{model_name} does not support the requested tools')
    max_chain = _limit(cfg, 'max_chain', 8)
    max_output_bytes = _limit(cfg, 'max_output_bytes', 64000)
    if not max_chain or not max_output_bytes:
        raise ValueError('Subagent max_chain and max_output_bytes must be positive')
    defaults = get_invocation_limits()
    defaults['max_tokens'] = min(defaults['max_tokens'], _limit(cfg, 'max_tokens', 2048))
    max_completion = _limit(cfg, 'max_completion', 8192)
    if completion_limit is not None:
        max_completion = min(max_completion or completion_limit, completion_limit)
    budget = InvocationBudget(model.pricing, defaults, {
        'max_input': _limit(cfg, 'max_input', 32768),
        'max_completion': max_completion,
        'max_spend': _limit(cfg, 'max_spend', .25, integer=False),
    })
    system = cfg.get('system', default=(
        'Complete the delegated task using only the supplied context and available tools. '
        'Return a concise, useful result with evidence and any unresolved limitations. '
        'You are reporting to another assistant. Do not assume access to its conversation.'
    )).expect(str)
    prompt = task + (f'\n\nContext supplied by the caller:\n{context}' if context else '')
    token = begin_scope('subagent', budget=budget)
    scope = current_scope()
    output_bytes = 0

    def before_call(tool, call):
        try:
            ensure_budget_available()
        except ValueError as exc:
            raise llm.CancelToolCall(str(exc)) from exc
        if tool and not acl_manager.is_allowed(scope.user, tool.name, default_allow=True):
            raise llm.CancelToolCall(f'Permission denied: {tool.name}')

    def after_call(tool, call, result):
        nonlocal output_bytes
        size = len(str(result.output).encode('utf-8'))
        if output_bytes + size > max_output_bytes:
            result.output = f'Tool output exceeds the subagent limit of {max_output_bytes} bytes.'
            result.attachments = []
        output_bytes += len(str(result.output).encode('utf-8'))

    text = ''
    status = 'Completed'
    try:
        _cap_options(budget, model.model(), options)
        conversation = llm.Conversation(model.model())
        response = conversation.prompt(prompt, system=system, tools=tools, stream=True, options=options)
        for turn in range(max_chain):
            ensure_budget_available()
            try:
                text = response.text()
            except Exception:
                payload = getattr(response, 'response_json', None) or {}
                raw_usage = payload.get('usage', {})
                raw_cost = raw_usage.get('cost') if isinstance(raw_usage, dict) else None
                if isinstance(raw_cost, (int, float)) and not isinstance(raw_cost, bool) and math.isfinite(raw_cost) and raw_cost >= 0:
                    entry = _calculate_billing(model.pricing, {
                        'input': getattr(response, 'input_tokens', None),
                        'output': getattr(response, 'output_tokens', None),
                        'api_usage': raw_usage,
                        'service_tier': payload.get('service_tier'),
                    })
                    entry.update(response_id=payload.get('id') or response.id, model_id=model.resolved)
                else:
                    entry = {'response_id': getattr(response, 'id', None), 'model_id': model.resolved,
                             'billing_status': 'usage_unavailable'}
                record_auxiliary_usage(entry)
                raise
            usage = extract_usages(response)
            entry = _calculate_billing(model.pricing, usage, log=False)
            entry.update(response_id=usage['response_id'], model_id=model.resolved)
            record_auxiliary_usage(entry)
            calls = response.tool_calls()
            if not calls:
                if not text.strip():
                    status = 'Stopped: model returned no text'
                break
            ensure_budget_available()
            if turn + 1 >= max_chain:
                status = f'Stopped: max_chain {max_chain} reached'
                break
            results = response.execute_tool_calls(tools=tools, before_call=before_call, after_call=after_call)
            ensure_budget_available()
            _cap_options(budget, model.model(), options)
            response = response.reply(tool_results=results, options=options, system=system, tools=tools, stream=True)
    except Exception as exc:
        status = f'Stopped: {exc}'
    finally:
        end_scope(token)
    if len(text.encode('utf-8')) > max_output_bytes:
        text = text.encode('utf-8')[:max_output_bytes].decode('utf-8', errors='ignore') + '\n[Result truncated]'
    unknown_cost = any(entry.get('billing_status') == 'usage_unavailable' for entry in scope.entries)
    cost = 'unavailable' if unknown_cost else f'${budget.spend:.8f}'
    result = f'{text}\n' if text.strip() else ''
    return (f'Subagent {scope.invocation_id} ({model_name}; {model.resolved})\n{status}\n'
            f'{result}Usage: {budget.input_tokens} input, {budget.completion_tokens} output; {cost}; '
            f'{len(scope.entries)} provider requests')


def spawn_agent(
    task: str, model: str = '', context: str = '', tool_names: list[str] | None = None,
    *, llm_tool_call: llm.ToolCall | None = None,
) -> str:
    """Delegate one focused task in a fresh conversation and wait for text and usage.

    Put necessary excerpts from the parent conversation in context. An empty
    model uses the invoking GPT model, or the KV default for standalone calls.
    To override it, choose a name or exact ID from list_agent_models.

    For live prices, pass tool_names=["semantic_search"] to find sources,
    or tool_names=["fetch_url_contents"] to open a known URL. Include both
    when the task needs them. Omitting tool_names runs with zero tools.
    Caller ACLs and the subagent allowlist apply. To run independent tasks
    in parallel, emit several spawn_agent calls in one response.
    """
    scope = current_scope()
    invoking_model = None
    while scope:
        if scope.kind == 'subagent':
            raise ValueError('Subagents cannot spawn more subagents')
        if invoking_model is None:
            invoking_model = getattr(scope, 'model', None)
        scope = scope.parent
    completion_limit = getattr(llm_tool_call, 'completion_limit', None)
    arguments = (task, model, context, tool_names, invoking_model, completion_limit)
    try:
        running_loop = asyncio.get_running_loop()
    except RuntimeError:
        running_loop = None
    if running_loop is None:
        return _run_agent(*arguments)
    caller_context = copy_context()
    with ThreadPoolExecutor(max_workers=1) as executor:
        return executor.submit(caller_context.run, _run_agent, *arguments).result()


class AgentTools(llm.Toolbox):
    """Toolbox for listing available subagent models and delegating tasks."""

    list_agent_models = staticmethod(list_agent_models)
    spawn_agent = staticmethod(spawn_agent)


def register_tools(register):
    """Register model discovery and delegation with the GPT tool registry."""
    tools = AgentTools()
    register(tools.list_agent_models, 'list_agent_models')
    register(tools.spawn_agent, 'spawn_agent')
