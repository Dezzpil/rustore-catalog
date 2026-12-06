import json


def sse_frame(event: str, data: dict) -> str:
    """Один кадр потока событий. Общий для монитора обхода и разбора игр."""
    body = json.dumps(data, default=str, ensure_ascii=False)
    return f"event: {event}\ndata: {body}\n\n"
