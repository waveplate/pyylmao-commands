"""Validate attachments and recover from provider media-format rejections."""

import mimetypes
import re
from dataclasses import replace
from urllib.parse import urlsplit

from llm.models import Prompt
from llm.parts import AttachmentPart, Message, TextPart, ToolResultPart

IMAGE_TYPES = frozenset(
    {
        "image/jpeg",
        "image/png",
        "image/gif",
        "image/webp",
        "image/x-icon",
        "image/vnd.microsoft.icon",
    }
)


def _mime(value):
    value = (value or "").split(";", 1)[0].strip().lower()
    return "image/jpeg" if value == "image/jpg" else value


def _type_hint(attachment):
    if attachment.type:
        return _mime(attachment.type)
    if attachment.url and attachment.url.startswith("data:"):
        return _mime(attachment.url[5:].split(",", 1)[0])
    source = attachment.path or urlsplit(attachment.url or "").path
    return _mime(mimetypes.guess_type(str(source))[0])


def attachment_error(attachment, allowed):
    """Return a readable rejection, or cache a supported type on the attachment."""
    allowed = {_mime(value) for value in allowed}
    hint = _type_hint(attachment)
    if hint and hint != "application/octet-stream" and hint not in allowed:
        return f"Unsupported media type {hint}."
    try:
        media_type = (
            hint
            if attachment.url and attachment.url.startswith("data:")
            else _mime(attachment.resolve_type())
        )
    except Exception as exc:
        return f"Could not inspect the media type ({type(exc).__name__})."
    if not media_type or media_type == "application/octet-stream":
        media_type = hint
    if not media_type or media_type not in allowed:
        return f'Unsupported media type {media_type or "unknown"}.'
    attachment.type = media_type
    return None


def filter_tool_attachments(results, model):
    """Turn unsupported tool attachments into feedback before building a request."""
    allowed = getattr(model, "attachment_types", ()) or ()
    for result in results:
        accepted, errors = [], []
        for attachment in result.attachments or []:
            error = attachment_error(attachment, allowed)
            if error:
                errors.append(f"Attachment omitted: {error}")
            else:
                accepted.append(attachment)
        result.attachments = accepted
        if errors:
            result.output = str(result.output or "") + "\n" + "\n".join(errors)


def request_error_message(error):
    """Extract the useful API message without provider metadata or account IDs."""
    body = getattr(error, "body", None)
    if isinstance(body, dict):
        body = body.get("error", body)
        if isinstance(body, dict) and isinstance(body.get("message"), str):
            message = re.sub(r"\s+", " ", body["message"]).strip()
            status = getattr(error, "status_code", None)
            return f"Request failed ({status}): {message}" if status else message
    return str(error)


def recover_media_prompt(prompt, error):
    """Remove rejected media once, keeping text, tool results, and call IDs intact."""
    if prompt is None or getattr(error, "status_code", None) not in (400, 415):
        return None
    message = request_error_message(error)
    if not any(
        marker in message.lower()
        for marker in (
            "unsupported media",
            "unsupported image",
            "unsupported mime",
            "invalid image",
            "invalid media",
        )
    ):
        return None
    removed = bool(prompt.attachments)
    messages = []
    for item in prompt.messages:
        parts = []
        for part in item.parts:
            if isinstance(part, AttachmentPart):
                removed = True
                continue
            if isinstance(part, ToolResultPart) and part.attachments:
                removed = True
                part = replace(
                    part,
                    attachments=[],
                    output=f"{part.output}\nAttachment rejected: {message}",
                )
            parts.append(part)
        if parts:
            messages.append(replace(item, parts=parts))
    results = []
    for result in prompt.tool_results:
        if result.attachments:
            removed = True
            result = replace(result, attachments=[])
        results.append(result)
    if not removed:
        return None
    messages.append(
        Message(
            role="user",
            parts=[
                TextPart(
                    text=(
                        f"The provider rejected the attached media: {message}\n"
                        "The attachments have been removed. Continue using the available text or "
                        "other tools, and explain any limitation. Do not claim to have viewed the rejected media."
                    )
                )
            ],
        )
    )
    return Prompt(
        prompt._prompt,
        prompt.model,
        messages=messages,
        attachments=[],
        tool_results=results,
        tools=prompt.tools,
        system=prompt._system,
        system_fragments=prompt.system_fragments,
        fragments=prompt.fragments,
        schema=prompt.schema,
        prompt_json=prompt.prompt_json,
        options=prompt.options,
        hide_reasoning=prompt.hide_reasoning,
    )
