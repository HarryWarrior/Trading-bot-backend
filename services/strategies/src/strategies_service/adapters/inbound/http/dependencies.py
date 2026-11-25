from fastapi import Request

from strategies_service.bootstrap import Container
from trading_shared.auth import CurrentUser, current_user_dependency


def get_container(request: Request) -> Container:
    return request.app.state.container


def get_current_user(request: Request) -> CurrentUser:
    secret = request.app.state.container.settings.jwt_secret_key.get_secret_value()
    return current_user_dependency(lambda: secret)(request.headers.get("authorization"))
