from app.providers.base import ProviderError


def field(data: dict, *names: str) -> str:
    """First non-empty string among the given keys. Providers mix case and snake_case."""
    for name in names:
        value = data.get(name)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def json_body(response) -> dict:
    try:
        payload = response.json()
    except ValueError:
        return {}
    return payload if isinstance(payload, dict) else {}


def require_keys(present: bool, message: str) -> None:
    if not present:
        raise ProviderError(message)


def response_message(payload: dict, status_code: int) -> str:
    return field(payload, "message", "error") or f"The provider returned {status_code}."
