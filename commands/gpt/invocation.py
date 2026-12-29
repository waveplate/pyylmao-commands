"""Prepare an IRC request and manage its usage and response lifecycle."""

import logging
import re
import time
import uuid

import llm
from pyylmao.acl import acl_manager
from pyylmao.chat_history import get_chat_history_store
from pyylmao.llm_usage import (
    begin_scope,
    calc_remaining_quota,
    current_scope,
    end_scope,
    ensure_budget_available,
    get_spend_limits,
)

from . import injection
from .billing import (
    InvocationBudget,
    budget_text,
    check_mtok_price_limit,
    print_billing_summary,
)
from .chain import ResponseChain
from .common import (
    PyyChatLog,
    PyyChatMsg,
    PyyModel,
    extract_responses_uris,
    irc_print,
    mk_download_link,
    mk_system_message,
    parse_args,
    pop_expect,
    prepare_attachments,
    save_responses_uris_as_files,
)
from .media import request_error_message
from .tools import ToolSession, get_invocation_limits, get_tools_config, prepare_tools

logger = logging.getLogger(__name__)


def _chat_message(event, model, message, *, user=None):
    from pyylmao.adapters.irc import get_current_user_prefix

    if user is None:
        user = acl_manager.authenticate_irc(
            event.nickname, event.username, event.hostname
        )
    return PyyChatMsg(
        ts=time.time(),
        role="user",
        message=message,
        model=model.get_fqn(),
        channel=event.channel,
        nickname=event.nickname,
        username=event.username,
        hostname=event.hostname,
        msg_id=event.msg_id,
        prefix=get_current_user_prefix(event.channel, event.nickname),
        user_role=user.role,
    )


def _print_artifacts(responses) -> bool:
    artifacts = save_responses_uris_as_files(extract_responses_uris(responses))
    for artifact in artifacts:
        size_kb = round(artifact["filesize"] / 1024, 2)
        link = mk_download_link(artifact["filename"])
        irc_print(f"New artifact ({artifact['mimetype']}, {size_kb} KB): {link}")
    return bool(artifacts)


def _print_billing(model, responses, options, started):
    if not responses and not current_scope().entries:
        return
    try:
        summary = print_billing_summary(
            model,
            responses,
            hyperparams=options,
            gpt_elapsed=time.monotonic() - started,
        )
        if summary:
            irc_print(summary, _wrap_width=200)
    except Exception:
        logger.exception("Error generating billing data")
        irc_print("Error generating billing data", colour="04")


async def run_command(event, args):
    started = time.monotonic()
    max_spend, _, period = get_spend_limits()
    if max_spend > 0 and calc_remaining_quota() <= 0:
        irc_print(f"API spending limit exceeded ({period})", colour="04")
        return

    explicit, arg_model, message, options = parse_args(args)
    if not message:
        return
    try:
        model = PyyModel(arg_model)
        conversation = llm.Conversation(model.model())
    except Exception as error:
        if explicit:
            logger.exception("Error setting up conversation")
            irc_print(f"Error setting up convo: {error}", colour="04")
        return

    allowed, reason = check_mtok_price_limit(model)
    if not allowed:
        irc_print(f"mtok price limit exceeded: {reason}", colour="04")
        return
    if event.msg_id:
        get_chat_history_store().mark_invocation(
            event.msg_id, event.channel, ts=int(time.time())
        )
    state_keys = injection.model_state_keys(arg_model, model)
    active_session = injection.active_session_for(state_keys, event.nickname)
    if active_session:
        prompt = _chat_message(event, model, message)
        if injection.enqueue(active_session, prompt):
            prompt.commit()
            irc_print("Queued for the active tool chain.", colour="14")
            return

    session_id = str(uuid.uuid4())
    responses = []
    usage_token = None
    try:
        decision_prompt = message
        attachments, message = await prepare_attachments(message, model.model())
        tool_list = pop_expect(options, "^tools$", "", str)
        system = pop_expect(options, "^sys", None, str) or mk_system_message(
            model.trigger
        )
        chain_limit = pop_expect(options, "^max_?(?:chain|c)$", None, int)
        if chain_limit is None:
            chain_limit = get_tools_config()["max_chain"]
        history_len = pop_expect(options, "^(max_?h|hist)", None, int)
        debug = pop_expect(options, "^debug$", False, bool)
        show_tools = pop_expect(options, "^show_?tools$", False, bool)
        requested_limits = {
            name: options.pop(name, None)
            for name in ("max_input", "max_completion", "max_spend")
        }
        budget = InvocationBudget(
            model.pricing, get_invocation_limits(), requested_limits
        )
        usage_token = begin_scope(
            "gpt",
            budget=budget,
            invocation_id=session_id,
            owner_id=event.nickname,
            event=event,
        )
        current_scope().model = model
        session = ToolSession(owner_id=injection.owner_id(event.nickname))
        tools = None
        if model.supports_tools:
            tools = await prepare_tools(
                session, event, decision_prompt, tool_list, debug=debug
            )
        ensure_budget_available()
        budget.cap_completion(options, model=conversation.model)
        if show_tools or debug:
            names = ", ".join(tool.name for tool in tools or [])
            irc_print(f"Enabled tools: {names or 'none'}", colour="14")
        if debug and re.search(
            r"(?<!\S)(?:debug=true|\+debug)(?!\S)", args[2] or "", re.I
        ):
            irc_print(
                f"[prof {time.monotonic() - started:.3f}s] request prepared",
                colour="14",
            )

        prompt = _chat_message(event, model, message, user=session.user)
        context = PyyChatLog(
            channel=event.channel, current_prompt_id=prompt.msg_id, n=history_len
        ).context(prompt, commit=True)
        logger.info("Context:\n%s", context)
        chain = conversation.chain(
            prompt=context,
            system=f"{system}\n\n{budget_text(budget)}",
            attachments=attachments,
            tools=tools,
            chain_limit=chain_limit,
            before_call=session.before_call,
            after_call=session.after_call,
            stream=True,
            options=options,
        )
        await ResponseChain(
            chain, model, budget, session, prompt, session_id, state_keys, responses
        ).run(chain_limit)
        has_artifacts = _print_artifacts(responses)
        if responses and not has_artifacts:
            last_response = responses[-1]
            if not last_response.text().strip() and not last_response.tool_calls():
                irc_print(f"{model.trigger} returned an empty reply.", colour="04")
    except Exception as error:
        logger.exception("GPT invocation failed")
        irc_print(request_error_message(error), colour="04")
    finally:
        try:
            injection.clear_active(session_id)
            if usage_token is not None:
                _print_billing(model, responses, options, started)
        finally:
            if usage_token is not None:
                end_scope(usage_token)
