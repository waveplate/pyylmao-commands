"""Stream model replies, run tools, and continue the conversation."""

import asyncio
import logging
import time
from dataclasses import dataclass
from itertools import groupby

from llm import CancelToolCall, Tool, ToolCall, ToolResult
from llm.models import Prompt, Response, _chain_for_tool_results
from llm.parts import Message, TextPart
from pyylmao.kv.backends.sqlite import KvContext
from pyylmao.llm_usage import current_scope, ensure_budget_available

from . import injection
from .billing import InvocationBudget, budget_text
from .common import PyyChatMsg, PyyModel, bot_nickname, irc_print
from .mdbuffer import MarkdownOutputBuffer
from .media import filter_tool_attachments, recover_media_prompt, request_error_message
from .tools import ToolSession

logger = logging.getLogger(__name__)
MAX_PARALLEL_AGENTS = 8


@dataclass
class AgentToolCall(ToolCall):
    completion_limit: int | None = None


def next_chain_options(response: Response, budget: InvocationBudget):
    options = dict(response.prompt.options)
    budget.cap_completion(options, model=response.model)
    return response.model.Options(**options)


@dataclass
class ResponseChain:
    chain: object
    model: PyyModel
    budget: InvocationBudget
    session: ToolSession
    prompt: PyyChatMsg
    session_id: str
    state_keys: list[str]
    responses: list[Response]
    active: bool = False
    media_retried: bool = False

    async def run(self, chain_limit):
        response = self._response(self.chain.prompt)
        while response is not None:
            ensure_budget_available()
            response = self._stream(response)
            self.responses.append(response)
            self._commit(response)
            stop_reason = self.budget.record(response, log=True)
            if chain_limit and len(self.responses) >= chain_limit:
                raise ValueError(f"Chain limit of {chain_limit} exceeded.")

            tool_calls = response.tool_calls()
            if stop_reason and tool_calls:
                irc_print(f"Chain stopped: {stop_reason}", colour="14")
                break
            if tool_calls and not self.active:
                self.active = injection.set_active(
                    self.state_keys, self.session_id, self.prompt.nickname
                )

            # Prompt wraps/copies the supplied tools. Share its actual list so
            # enable_tools can add tools to the following request.
            self.session.current_tools_list = response.prompt.tools
            results = await self._execute_tools(response, tool_calls)
            filter_tool_attachments(results, response.model)
            injected = self._queued_messages(close_if_empty=not tool_calls)
            stop_reason = stop_reason or self.budget.limit_reason()
            if not results and not injected:
                break
            if stop_reason:
                irc_print(f"Chain stopped: {stop_reason}", colour="14")
                break
            response = self._continue(response, results, injected)

    async def _execute_tools(self, response, tool_calls):
        if not tool_calls:
            return []
        tools = list(response.prompt.tools)
        agent_tool = next(
            (tool for tool in tools if isinstance(tool, Tool) and tool.name == "spawn_agent"),
            None,
        )
        callbacks = {
            "before_call": self.session.before_call,
            "after_call": self.session.after_call,
        }
        if agent_tool is None or not any(call.name == agent_tool.name for call in tool_calls):
            return response.execute_tool_calls(**callbacks)

        kv = KvContext("commands.gpt_agent")
        options = kv.get(".", default={}).expect(dict)
        configured_limit = int(options.get("max_simultaneous", 4))
        max_simultaneous = max(1, min(configured_limit, MAX_PARALLEL_AGENTS))
        results = []
        for agents, calls in groupby(tool_calls, key=lambda call: call.name == agent_tool.name):
            calls = list(calls)
            if agents:
                for start in range(0, len(calls), max_simultaneous):
                    batch = calls[start : start + max_simultaneous]
                    results.extend(await self._run_agent_batch(response, agent_tool, batch))
            else:
                results.extend(
                    response.execute_tool_calls(tool_calls_list=calls, tools=tools, **callbacks)
                )
        return results

    async def _run_agent_batch(self, response, tool, calls):
        remaining = []
        scope = current_scope()
        while scope:
            if scope.budget and scope.budget.max_completion:
                remaining.append(scope.budget.max_completion - scope.budget.completion_tokens)
            scope = scope.parent
        if remaining:
            share, extra = divmod(max(0, min(remaining)), len(calls))
            limits = [share + (index < extra) for index in range(len(calls))]
        else:
            limits = [None] * len(calls)

        work = asyncio.gather(
            *(self._run_agent_call(response, tool, call, limit) for call, limit in zip(calls, limits)),
            return_exceptions=True,
        )
        try:
            results = await asyncio.shield(work)
        except asyncio.CancelledError:
            await work
            raise
        for result in results:
            if isinstance(result, BaseException):
                raise result
        return results

    async def _run_agent_call(self, response, tool, call, completion_limit):
        try:
            if completion_limit == 0:
                raise CancelToolCall("No completion tokens available for this subagent")
            self.session.before_call(tool, call)
        except CancelToolCall as error:
            return ToolResult(
                name=call.name,
                output=f"Cancelled: {error}",
                tool_call_id=call.tool_call_id,
                exception=error,
            )
        agent_call = AgentToolCall(call.name, call.arguments, call.tool_call_id, completion_limit)
        (result,) = await asyncio.to_thread(
            response.execute_tool_calls, tool_calls_list=[agent_call], tools=[tool]
        )
        self.session.after_call(tool, call, result)
        return result

    def _response(self, prompt):
        return Response(
            prompt,
            self.chain.model,
            stream=self.chain.stream,
            key=self.chain._key,
            conversation=self.chain.conversation,
            before_call=self.session.before_call,
            after_call=self.session.after_call,
        )

    def _stream(self, response):
        while True:
            buffer = MarkdownOutputBuffer(
                self.model.colour,
                wrap_width=KvContext("commands.gpt")
                .get("wrap_width", default=100)
                .expect(int),
                output_fn=irc_print,
            )
            received_chunk = False
            try:
                for chunk in response:
                    received_chunk = True
                    buffer.add_chunk(chunk)
            except Exception as error:
                recovery = (
                    recover_media_prompt(response.prompt, error)
                    if not self.media_retried and not received_chunk
                    else None
                )
                if recovery is None:
                    raise
                logger.warning(
                    "Provider rejected media; continuing without attachments: %s",
                    request_error_message(error),
                )
                self.media_retried = True
                response = self._response(recovery)
                continue
            buffer.finalize()
            return response

    def _commit(self, response):
        text = response.text()
        if text.strip():
            PyyChatMsg(
                ts=time.time(),
                role="assistant",
                channel=self.prompt.channel,
                nickname=bot_nickname(),
                username="bot",
                hostname="127.0.0.1",
                message=text,
                model=self.model.get_fqn(),
                reply_to=self.prompt.msg_id,
            ).commit()
        logger.info("Response:\n%s", text)

    def _queued_messages(self, *, close_if_empty):
        if not self.active:
            return ""
        text = injection.format_messages(
            injection.pop_messages(self.session_id, close_if_empty=close_if_empty)
        )
        if text:
            irc_print(
                "Injected queued message(s) into the active tool chain.", colour="14"
            )
        return text

    def _continue(self, response, results, injected):
        attachments = [
            attachment for result in results for attachment in result.attachments
        ]
        messages = _chain_for_tool_results(response, results, attachments)
        if injected:
            messages.append(Message(role="user", parts=[TextPart(text=injected)]))
        messages.append(
            Message(role="user", parts=[TextPart(text=budget_text(self.budget))])
        )
        return self._response(
            Prompt(
                injected,
                self.chain.model,
                tools=response.prompt.tools,
                tool_results=results,
                messages=messages,
                attachments=attachments,
                system=self.chain.prompt._system,
                system_fragments=self.chain.prompt.system_fragments,
                options=next_chain_options(response, self.budget),
                hide_reasoning=response.prompt.hide_reasoning,
            )
        )
