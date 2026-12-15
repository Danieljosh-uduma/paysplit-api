from fastapi import HTTPException, status


def api_error(status_code: int, code: str, message: str) -> HTTPException:
    """Money errors use {"error": {code, message}}. main.py unwraps this detail."""
    return HTTPException(
        status_code,
        detail={"error": {"code": code, "message": message, "details": None}},
    )


def not_found(name: str) -> HTTPException:
    return HTTPException(status.HTTP_404_NOT_FOUND, f"{name} not found.")


def conflict(message: str) -> HTTPException:
    return HTTPException(status.HTTP_409_CONFLICT, message)
