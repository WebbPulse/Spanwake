"""The analysis API: explain one trace on demand.

The route answers 503 with the stable error code `ANALYSIS_DISABLED`, and makes no model call, unless
`ANALYSIS_ENABLED` is set for the environment. It checks the caller's membership of the
path's org as the query API does, and a trace the org does not have answers 404.
"""

from decimal import Decimal
from typing import Annotated, Final

from fastapi import APIRouter, Depends, HTTPException, Path, Query, status
from pydantic import BaseModel

from app.domains.analysis.dependencies import get_analysis_service
from app.domains.analysis.models import Analysis, Depth, Explanation, ModelId, SubjectKind
from app.domains.analysis.ports import ContextUnavailableError, ModelUnavailableError
from app.domains.analysis.service import AnalysisService
from app.domains.analysis.settings import AnalysisSettings, get_analysis_settings
from app.domains.query.filters import TRACE_ID_PATTERN
from app.domains.query.router import CurrentCaller
from app.identity_bearer import REQUIRES_IDENTITY

router = APIRouter(prefix="/v1/orgs/{org_id}/analysis", tags=["analysis"], dependencies=[REQUIRES_IDENTITY])

DISABLED_CODE: Final = "ANALYSIS_DISABLED"
"""The stable error code for a deployment with analysis switched off."""

UNAVAILABLE_CODE: Final = "ANALYSIS_UNAVAILABLE"
"""The stable error code for a telemetry store or model that cannot answer right now."""

NOT_FOUND_CODE: Final = "SUBJECT_NOT_FOUND"
"""The stable error code for a subject the tenant does not have."""


class ModelCallSummary(BaseModel):
    """One model call an analysis made.

    Attributes:
        model: The model that served it.
        input_tokens: Input tokens, cached ones included.
        output_tokens: Output tokens, thinking included.
        cost_usd: Its cost in US dollars, at list price.
    """

    model: ModelId
    input_tokens: int
    output_tokens: int
    cost_usd: Decimal


class AnalysisResponse(BaseModel):
    """A finished analysis.

    Attributes:
        kind: What was explained.
        subject_id: The trace or error group id.
        depth: Whether it ended on the fast or the deep model.
        escalated: Whether the fast model's low confidence moved it to the deep model.
        context_truncated: Whether the subject was cut to fit the context budget.
        explanation: The explanation.
        calls: Every model call made, in order.
    """

    kind: SubjectKind
    subject_id: str
    depth: Depth
    escalated: bool
    context_truncated: bool
    explanation: Explanation
    calls: list[ModelCallSummary]

    @classmethod
    def of(cls, analysis: Analysis) -> "AnalysisResponse":
        """Build the response for a finished analysis.

        Args:
            analysis: The analysis.

        Returns:
            The response body.
        """
        return cls(
            kind=analysis.kind,
            subject_id=analysis.subject_id,
            depth=analysis.depth,
            escalated=analysis.escalated,
            context_truncated=analysis.context_truncated,
            explanation=analysis.explanation,
            calls=[
                ModelCallSummary(
                    model=call.model,
                    input_tokens=call.usage.input_tokens
                    + call.usage.cache_read_input_tokens
                    + call.usage.cache_creation_input_tokens,
                    output_tokens=call.usage.output_tokens,
                    cost_usd=call.cost_usd,
                )
                for call in analysis.calls
            ],
        )


def _error(status_code: int, code: str, message: str) -> HTTPException:
    """Build an analysis error carrying a stable code.

    Args:
        status_code: The HTTP status.
        code: The stable code.
        message: The human-readable explanation.

    Returns:
        The HTTP error.
    """
    return HTTPException(status_code=status_code, detail={"message": message, "error_code": code})


_ERRORS: Final[dict[int | str, dict[str, object]]] = {
    status.HTTP_404_NOT_FOUND: {"description": "The tenant has no such trace."},
    status.HTTP_503_SERVICE_UNAVAILABLE: {
        "description": "Analysis is disabled, or the telemetry store or model is unavailable."
    },
}
"""The documented error responses."""

TraceIdPath = Annotated[str, Path(pattern=TRACE_ID_PATTERN, description="The 32-hex trace id.")]
"""A trace id path parameter."""


@router.post("/traces/{trace_id}/explain", responses=_ERRORS)
async def explain_trace(
    trace_id: TraceIdPath,
    caller: CurrentCaller,
    settings: Annotated[AnalysisSettings, Depends(get_analysis_settings)],
    service: Annotated[AnalysisService, Depends(get_analysis_service)],
    *,
    deep: Annotated[bool, Query(description="Go straight to the deep model.")] = False,
) -> AnalysisResponse:
    """Explain one trace: its likely root cause, the evidence and a suggested fix.

    Args:
        trace_id: The trace id.
        caller: The authenticated caller.
        settings: The analysis settings.
        service: The analysis service.
        deep: Whether to go straight to the deep model.

    Returns:
        The analysis.

    Raises:
        HTTPException: 503 when analysis is disabled or unavailable, 404 when the tenant has no such trace.
    """
    if not settings.enabled:
        raise _error(status.HTTP_503_SERVICE_UNAVAILABLE, DISABLED_CODE, "Analysis is not enabled here.")
    try:
        analysis = await service.explain(caller=caller, kind="trace", subject_id=trace_id, deep=deep)
    except ContextUnavailableError as error:
        raise _error(status.HTTP_503_SERVICE_UNAVAILABLE, UNAVAILABLE_CODE, str(error)) from error
    except ModelUnavailableError as error:
        raise _error(status.HTTP_503_SERVICE_UNAVAILABLE, UNAVAILABLE_CODE, "The model is unavailable.") from error
    if analysis is None:
        raise _error(status.HTTP_404_NOT_FOUND, NOT_FOUND_CODE, "No such trace.")
    return AnalysisResponse.of(analysis)
