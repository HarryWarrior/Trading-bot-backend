"""HTTP routes of the bridge.

EA-facing (``Authorization: Bearer <ingest token>``):
    ``/ingest/deals``, ``/ingest/heartbeat``, ``/ingest/market``, ``/ingest/positions``,
    ``/commands/next``, ``/commands/{id}/ack``.
User-facing (JWT from auth):
    ``/tokens``, ``/accounts``, ``/candles``, ``/quotes``, ``/positions``, ``/commands``, ``/ea/download``.
Internal service-facing (``X-Service-Key``):
    ``/commands``, ``/commands/{id}``, ``/internal/market/candles``,
    ``/internal/market/symbols``, ``/internal/market/quotes``,
    ``/internal/accounts/{account_ref}``, ``/internal/accounts/{account_ref}/positions``,
    ``/internal/accounts/{account_ref}/arm``.
"""

import hmac
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import TypeVar

from fastapi import APIRouter, Depends, FastAPI, Header, Query, Request, Response
from fastapi.responses import FileResponse, JSONResponse

from mt5_bridge_service.adapters.inbound.http.dependencies import get_container
from mt5_bridge_service.adapters.inbound.http.schemas import (
    AccountEnvelope,
    AccountListOut,
    AccountOut,
    AccountSymbolOut,
    AccountSymbolsOut,
    ArmAccountIn,
    BrokerCommandOut,
    CandleListOut,
    CandleSymbolListOut,
    CandleSymbolOut,
    CommandAckIn,
    CommandEnvelope,
    CreatedTokenOut,
    CreateTokenIn,
    EnqueueCommandIn,
    HeartbeatIn,
    IngestDealsIn,
    IngestDealsOut,
    IngestMarketIn,
    IngestMarketOut,
    IngestPositionsIn,
    IngestPositionsOut,
    MarketCandleOut,
    NextCommandEnvelope,
    OpenPositionOut,
    PositionListOut,
    QuoteListOut,
    QuoteOut,
    TokenEnvelope,
    TokenOut,
)
from mt5_bridge_service.adapters.inbound.http.token_auth import ingest_token_owner
from mt5_bridge_service.bootstrap import Container
from mt5_bridge_service.domain.account import AccountStatus, account_ref
from mt5_bridge_service.domain.command import CommandStatus
from mt5_bridge_service.domain.errors import DomainError
from mt5_bridge_service.domain.token import IngestToken
from trading_shared.auth import CurrentUser, current_user_dependency
from trading_shared.envelope import Page, PageParams, SuccessResponse, build_pagination, ok
from trading_shared.errors import AppError, render_error
from trading_shared.http import page_params

EA_DOWNLOAD_NAME = "TradingJournalBridge.ex5"

T = TypeVar("T")

router = APIRouter(prefix="/api/v1/mt5-bridge", tags=["mt5-bridge"])


def _current_user(request: Request) -> CurrentUser:
    secret = request.app.state.container.settings.jwt_secret_key.get_secret_value()
    return current_user_dependency(lambda: secret)(request.headers.get("authorization"))


def _require_service_key(
    x_service_key: str | None = Header(default=None),
    container: Container = Depends(get_container),
) -> None:
    expected = container.settings.ingest_service_key.get_secret_value()
    if x_service_key is None or not hmac.compare_digest(x_service_key, expected):
        raise AppError("FORBIDDEN", "A valid service key is required", 403)


def _paginate(items: Sequence[T], params: PageParams) -> tuple[list[T], int]:
    start = (params.page - 1) * params.page_size
    return list(items[start : start + params.page_size]), len(items)


def to_app_error(error: DomainError) -> AppError:
    """The single place where domain errors become client-facing errors."""
    return AppError(error.code, str(error), error.http_status, getattr(error, "details", None))


def register_bridge_error_mapping(app: FastAPI) -> None:
    @app.exception_handler(DomainError)
    async def _domain_error(_: Request, exc: DomainError) -> JSONResponse:
        mapped = to_app_error(exc)
        return render_error(mapped.status_code, mapped.code, mapped.message, details=mapped.details)


# --- EA-facing ------------------------------------------------------------------------------


@router.post("/ingest/deals")
async def ingest_deals(
    body: IngestDealsIn,
    token: IngestToken = Depends(ingest_token_owner),
    container: Container = Depends(get_container),
) -> SuccessResponse[IngestDealsOut]:
    """503 means "keep the batch and retry"; 422 means "this batch can never be accepted"."""
    result = await container.ingest_deals.execute(
        token.user_id, body.account_login, body.server, [d.to_domain() for d in body.deals]
    )
    return ok(IngestDealsOut.from_domain(result), container.settings.version, "Deals ingested")


@router.post("/ingest/heartbeat")
async def ingest_heartbeat(
    body: HeartbeatIn,
    token: IngestToken = Depends(ingest_token_owner),
    container: Container = Depends(get_container),
) -> SuccessResponse[AccountEnvelope]:
    account = await container.record_heartbeat.execute(token.user_id, body.to_domain())
    poll_interval = await container.record_heartbeat.poll_interval_seconds(token.user_id, account)
    out = AccountOut.from_domain(account, AccountStatus.CONNECTED.value)
    return ok(
        AccountEnvelope(account=out, command_poll_interval_seconds=poll_interval),
        container.settings.version,
        "Heartbeat recorded",
    )


@router.post("/ingest/market")
async def ingest_market(
    body: IngestMarketIn,
    token: IngestToken = Depends(ingest_token_owner),
    container: Container = Depends(get_container),
) -> SuccessResponse[IngestMarketOut]:
    result = await container.ingest_market.execute(
        token.user_id,
        body.account_login,
        body.server,
        [c.to_input() for c in body.candles],
        [q.to_input() for q in body.quotes],
    )
    return ok(IngestMarketOut.from_domain(result), container.settings.version, "Market ingested")


@router.post("/ingest/positions")
async def ingest_positions(
    body: IngestPositionsIn,
    token: IngestToken = Depends(ingest_token_owner),
    container: Container = Depends(get_container),
) -> SuccessResponse[IngestPositionsOut]:
    count = await container.ingest_positions.execute(
        token.user_id,
        body.account_login,
        body.server,
        [p.to_input() for p in body.positions],
    )
    ref = account_ref(body.account_login, body.server.strip())
    return ok(
        IngestPositionsOut(account_ref=ref, positions_count=count),
        container.settings.version,
        "Positions ingested",
    )


@router.get("/commands/next")
async def lease_next_command(
    account_login: int = Query(gt=0),
    server: str = Query(min_length=1, max_length=128),
    token: IngestToken = Depends(ingest_token_owner),
    container: Container = Depends(get_container),
) -> SuccessResponse[NextCommandEnvelope]:
    cmd = await container.lease_next_command.execute(token.user_id, account_login, server)
    ref = account_ref(account_login, server.strip())
    acct = await container.accounts.get_account(token.user_id, ref)
    poll = (
        await container.record_heartbeat.poll_interval_seconds(token.user_id, acct)
        if acct is not None
        else 60
    )
    return ok(
        NextCommandEnvelope(
            command=BrokerCommandOut.from_domain(cmd) if cmd is not None else None,
            poll_interval_seconds=poll,
        ),
        container.settings.version,
    )


@router.post("/commands/{command_id}/ack")
async def ack_command(
    command_id: str,
    body: CommandAckIn,
    token: IngestToken = Depends(ingest_token_owner),
    container: Container = Depends(get_container),
) -> SuccessResponse[CommandEnvelope]:
    cmd = await container.ack_command.execute(token.user_id, command_id, body.to_domain())
    return ok(
        CommandEnvelope(command=BrokerCommandOut.from_domain(cmd)),
        container.settings.version,
        "Command acknowledged",
    )


# --- user-facing ----------------------------------------------------------------------------


@router.post("/tokens", status_code=201)
async def create_token(
    body: CreateTokenIn,
    user: CurrentUser = Depends(_current_user),
    container: Container = Depends(get_container),
) -> SuccessResponse[CreatedTokenOut]:
    token, plaintext = await container.issue_token.execute(user.id, body.name)
    out = CreatedTokenOut(token=TokenOut.from_domain(token), plaintext_token=plaintext)
    return ok(out, container.settings.version, "Token created; it is shown only once")


@router.get("/tokens")
async def list_tokens(
    params: PageParams = Depends(page_params),
    user: CurrentUser = Depends(_current_user),
    container: Container = Depends(get_container),
) -> SuccessResponse[Page[TokenOut]]:
    """Newest first."""
    tokens, total = _paginate(await container.list_tokens.execute(user.id), params)
    page = Page[TokenOut](
        items=[TokenOut.from_domain(t) for t in tokens],
        pagination=build_pagination(params.page, params.page_size, total),
    )
    return ok(page, container.settings.version)


@router.delete("/tokens/{token_id}")
async def revoke_token(
    token_id: str,
    user: CurrentUser = Depends(_current_user),
    container: Container = Depends(get_container),
) -> SuccessResponse[TokenEnvelope]:
    token = await container.revoke_token.execute(user.id, token_id)
    out = TokenEnvelope(token=TokenOut.from_domain(token))
    return ok(out, container.settings.version, "Token revoked")


@router.get("/accounts")
async def list_accounts(
    params: PageParams = Depends(page_params),
    user: CurrentUser = Depends(_current_user),
    container: Container = Depends(get_container),
) -> SuccessResponse[Page[AccountOut]]:
    """Ordered by ``account_ref``."""
    overviews, total = _paginate(await container.list_accounts.execute(user.id), params)
    page = Page[AccountOut](
        items=[AccountOut.from_overview(o) for o in overviews],
        pagination=build_pagination(params.page, params.page_size, total),
    )
    return ok(page, container.settings.version)


@router.get("/accounts/{account_ref_str}/symbols")
async def list_account_symbols(
    account_ref_str: str,
    user: CurrentUser = Depends(_current_user),
    container: Container = Depends(get_container),
) -> SuccessResponse[AccountSymbolsOut]:
    account = await container.get_account.execute(user.id, account_ref_str)
    quotes = await container.list_quotes.execute(user.id, account_ref=account.account_ref)
    return ok(
        AccountSymbolsOut(
            account_ref=account.account_ref,
            trade_mode=account.trade_mode,
            items=[AccountSymbolOut.from_domain(q, account.trade_mode) for q in quotes],
        ),
        container.settings.version,
    )


@router.get("/candles")
async def list_candles(
    symbol: str | None = Query(default=None),
    timeframe: str | None = Query(default=None),
    account_ref_q: str | None = Query(default=None, alias="account_ref"),
    start: datetime | None = Query(default=None),
    end: datetime | None = Query(default=None),
    params: PageParams = Depends(page_params),
    user: CurrentUser = Depends(_current_user),
    container: Container = Depends(get_container),
) -> SuccessResponse[Page[MarketCandleOut]]:
    items = await container.list_candles.execute(
        user.id,
        symbol=symbol,
        timeframe=timeframe,
        account_ref=account_ref_q,
        start=start,
        end=end,
        limit=2000,
    )
    paged, total = _paginate(items, params)
    page = Page[MarketCandleOut](
        items=[MarketCandleOut.from_domain(c) for c in paged],
        pagination=build_pagination(params.page, params.page_size, total),
    )
    return ok(page, container.settings.version)


@router.get("/quotes")
async def list_quotes(
    account_ref_q: str | None = Query(default=None, alias="account_ref"),
    symbol: str | None = Query(default=None),
    params: PageParams = Depends(page_params),
    user: CurrentUser = Depends(_current_user),
    container: Container = Depends(get_container),
) -> SuccessResponse[Page[QuoteOut]]:
    items = await container.list_quotes.execute(user.id, account_ref=account_ref_q, symbol=symbol)
    paged, total = _paginate(items, params)
    page = Page[QuoteOut](
        items=[QuoteOut.from_domain(q) for q in paged],
        pagination=build_pagination(params.page, params.page_size, total),
    )
    return ok(page, container.settings.version)


@router.get("/positions")
async def list_positions(
    account_ref_q: str | None = Query(default=None, alias="account_ref"),
    magic: int | None = Query(default=None),
    params: PageParams = Depends(page_params),
    user: CurrentUser = Depends(_current_user),
    container: Container = Depends(get_container),
) -> SuccessResponse[Page[OpenPositionOut]]:
    items = await container.list_positions.execute(user.id, account_ref=account_ref_q, magic=magic)
    paged, total = _paginate(items, params)
    page = Page[OpenPositionOut](
        items=[OpenPositionOut.from_domain(p) for p in paged],
        pagination=build_pagination(params.page, params.page_size, total),
    )
    return ok(page, container.settings.version)


@router.get("/commands")
async def list_commands(
    account_ref_q: str | None = Query(default=None, alias="account_ref"),
    deployment_id: str | None = Query(default=None),
    status: CommandStatus | None = Query(default=None),
    params: PageParams = Depends(page_params),
    user: CurrentUser = Depends(_current_user),
    container: Container = Depends(get_container),
) -> SuccessResponse[Page[BrokerCommandOut]]:
    items = await container.list_commands.execute(
        user.id,
        account_ref_str=account_ref_q,
        deployment_id=deployment_id,
        status=status,
    )
    paged, total = _paginate(items, params)
    page = Page[BrokerCommandOut](
        items=[BrokerCommandOut.from_domain(c) for c in paged],
        pagination=build_pagination(params.page, params.page_size, total),
    )
    return ok(page, container.settings.version)


@router.get("/ea/download", response_model=None)
async def download_ea(
    _user: CurrentUser = Depends(_current_user),
    container: Container = Depends(get_container),
) -> FileResponse:
    path = container.settings.ea_file_path
    if not path.is_file():
        raise AppError("NOT_FOUND", "The EA has not been built yet", 404)
    return FileResponse(path, media_type="application/octet-stream", filename=EA_DOWNLOAD_NAME)


# --- internal service-to-service (X-Service-Key) --------------------------------------------


@router.post("/commands", status_code=201)
async def enqueue_command(
    body: EnqueueCommandIn,
    response: Response,
    _: None = Depends(_require_service_key),
    container: Container = Depends(get_container),
) -> SuccessResponse[CommandEnvelope]:
    cmd, created = await container.enqueue_command.execute(
        user_id=body.user_id,
        account_ref_str=body.account_ref,
        command_id=body.command_id,
        deployment_id=body.deployment_id,
        action=body.action,
        symbol=body.symbol,
        side=body.side,
        volume_lots=body.volume_lots,
        sl=body.sl,
        tp=body.tp,
        position_ticket=body.position_ticket,
        magic=body.magic,
        comment=body.comment,
        timeframe=body.timeframe,
        start_time=body.start_time.astimezone(UTC) if body.start_time is not None else None,
        end_time=body.end_time.astimezone(UTC) if body.end_time is not None else None,
        ttl_seconds=body.ttl_seconds,
    )
    response.status_code = 201 if created else 200
    return ok(
        CommandEnvelope(command=BrokerCommandOut.from_domain(cmd), created=created),
        container.settings.version,
        "Command queued" if created else "Command already queued",
    )


@router.get("/commands/{command_id}")
async def get_command_internal(
    command_id: str,
    user_id: str = Query(min_length=1),
    _: None = Depends(_require_service_key),
    container: Container = Depends(get_container),
) -> SuccessResponse[CommandEnvelope]:
    cmd = await container.get_command.execute(user_id, command_id)
    return ok(
        CommandEnvelope(command=BrokerCommandOut.from_domain(cmd)), container.settings.version
    )


@router.get("/internal/commands/{command_id}")
async def internal_get_command(
    command_id: str,
    user_id: str = Query(min_length=1),
    _: None = Depends(_require_service_key),
    container: Container = Depends(get_container),
) -> SuccessResponse[CommandEnvelope]:
    cmd = await container.get_command.execute(user_id, command_id)
    return ok(
        CommandEnvelope(command=BrokerCommandOut.from_domain(cmd)), container.settings.version
    )


@router.get("/internal/accounts")
async def internal_list_accounts(
    user_id: str = Query(min_length=1),
    _: None = Depends(_require_service_key),
    container: Container = Depends(get_container),
) -> SuccessResponse[AccountListOut]:
    overviews = await container.list_accounts.execute(user_id)
    return ok(
        AccountListOut(items=[AccountOut.from_overview(o) for o in overviews]),
        container.settings.version,
    )


@router.get("/internal/market/candles")
async def internal_list_candles(
    user_id: str = Query(min_length=1),
    symbol: str | None = Query(default=None),
    timeframe: str | None = Query(default=None),
    account_ref_q: str | None = Query(default=None, alias="account_ref"),
    start: datetime | None = Query(default=None),
    end: datetime | None = Query(default=None),
    limit: int = Query(default=2000, ge=1, le=50000),
    _: None = Depends(_require_service_key),
    container: Container = Depends(get_container),
) -> SuccessResponse[CandleListOut]:
    items = await container.list_candles.execute(
        user_id,
        symbol=symbol,
        timeframe=timeframe,
        account_ref=account_ref_q,
        start=start,
        end=end,
        limit=limit,
    )
    return ok(
        CandleListOut(items=[MarketCandleOut.from_domain(c) for c in items]),
        container.settings.version,
    )


@router.get("/internal/market/symbols")
async def internal_list_candle_symbols(
    user_id: str = Query(min_length=1),
    _: None = Depends(_require_service_key),
    container: Container = Depends(get_container),
) -> SuccessResponse[CandleSymbolListOut]:
    rows = await container.list_candle_symbols.execute(user_id)
    return ok(
        CandleSymbolListOut(
            items=[
                CandleSymbolOut(
                    symbol=sym,
                    timeframe=tf,
                    count=cnt,
                    first_time=first,
                    last_time=last,
                )
                for sym, tf, cnt, first, last in rows
            ]
        ),
        container.settings.version,
    )


@router.get("/internal/market/quotes")
async def internal_list_quotes(
    user_id: str = Query(min_length=1),
    account_ref_q: str | None = Query(default=None, alias="account_ref"),
    symbol: str | None = Query(default=None),
    _: None = Depends(_require_service_key),
    container: Container = Depends(get_container),
) -> SuccessResponse[QuoteListOut]:
    items = await container.list_quotes.execute(user_id, account_ref=account_ref_q, symbol=symbol)
    return ok(
        QuoteListOut(items=[QuoteOut.from_domain(q) for q in items]),
        container.settings.version,
    )


@router.get("/internal/accounts/{account_ref_str}")
async def internal_get_account(
    account_ref_str: str,
    user_id: str = Query(min_length=1),
    _: None = Depends(_require_service_key),
    container: Container = Depends(get_container),
) -> SuccessResponse[AccountEnvelope]:
    account = await container.get_account.execute(user_id, account_ref_str)
    status = account.status(container.record_heartbeat._clock.now()).value
    poll = await container.record_heartbeat.poll_interval_seconds(user_id, account)
    return ok(
        AccountEnvelope(
            account=AccountOut.from_domain(account, status),
            command_poll_interval_seconds=poll,
        ),
        container.settings.version,
    )


@router.get("/internal/accounts/{account_ref_str}/positions")
async def internal_list_positions(
    account_ref_str: str,
    user_id: str = Query(min_length=1),
    magic: int | None = Query(default=None),
    _: None = Depends(_require_service_key),
    container: Container = Depends(get_container),
) -> SuccessResponse[PositionListOut]:
    items = await container.list_positions.execute(
        user_id, account_ref=account_ref_str, magic=magic
    )
    return ok(
        PositionListOut(items=[OpenPositionOut.from_domain(p) for p in items]),
        container.settings.version,
    )


@router.post("/internal/accounts/{account_ref_str}/arm")
async def internal_arm_account(
    account_ref_str: str,
    body: ArmAccountIn,
    user_id: str = Query(min_length=1),
    _: None = Depends(_require_service_key),
    container: Container = Depends(get_container),
) -> SuccessResponse[AccountEnvelope]:
    account = await container.set_live_armed.execute(user_id, account_ref_str, body.armed)
    status = account.status(container.record_heartbeat._clock.now()).value
    poll = await container.record_heartbeat.poll_interval_seconds(user_id, account)
    return ok(
        AccountEnvelope(
            account=AccountOut.from_domain(account, status),
            command_poll_interval_seconds=poll,
        ),
        container.settings.version,
    )
