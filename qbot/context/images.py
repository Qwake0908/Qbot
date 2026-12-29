"""Budget the image parts sent with a chat turn, newest first."""

from astrbot.api.provider import ProviderRequest

IMAGE_LIMIT = 4


def _is_image(part) -> bool:
    kind = part.get("type") if isinstance(part, dict) else getattr(part, "type", None)
    return kind == "image_url"


def limit_history_images(req: ProviderRequest) -> None:
    """Reserve space for current uploads and quotes without dropping either."""
    remaining = IMAGE_LIMIT - len(req.image_urls or []) - sum(
        _is_image(part) for part in req.extra_user_content_parts or []
    )
    # The native runner appends the current user message *after* the request hook.
    # Copy only edited lists so other users of the conversation snapshot keep it.
    history = req.contexts or []
    changed = None
    for index in reversed(range(len(history))):
        message = history[index]
        parts = message.get("content")
        if not isinstance(parts, list):
            continue
        replacement = None
        for pos in reversed(range(len(parts))):
            if not _is_image(parts[pos]):
                continue
            if remaining > 0:
                remaining -= 1
                continue
            if replacement is None:
                replacement = parts.copy()
            marker = {"type": "text", "text": "[历史图片已省略]"}
            if isinstance(parts[pos], dict) and parts[pos].get("_no_save"):
                marker["_no_save"] = True
            replacement[pos] = marker
        if replacement is not None:
            if changed is None:
                changed = history.copy()
            changed[index] = {**message, "content": replacement}
    if changed is not None:
        req.contexts = changed
