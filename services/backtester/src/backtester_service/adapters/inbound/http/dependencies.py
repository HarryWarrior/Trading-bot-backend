from fastapi import Request

from backtester_service.bootstrap import Container


def get_container(request: Request) -> Container:
    return request.app.state.container
