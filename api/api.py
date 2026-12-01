"""
APOEMA FastAPI Application with all endpoints
"""
from fastapi import (
    FastAPI,
    HTTPException,
    Depends,
    Query,
    File,
    UploadFile,
    Form,
    status,
)
from fastapi.responses import FileResponse, JSONResponse
from datetime import datetime
from typing import Optional, List
import asyncio
import contextlib
import os

from config import get_config
from db_manager import (
    create_analysis,
    get_analysis,
    update_analysis_status,
    save_analysis_result,
    get_analysis_results,
    delete_analysis,
)
from .models import (
    AnalysisRequest,
    AnalysisResponse,
    AnalysisDetailResponse,
    AnalysisListResponse,
    FileUploadResponse,
    FileExistsRequest,
    FileExistsResponse,
    HealthCheckResponse,
    ErrorResponse,
    DeleteResponse,
    ResultsResponse,
    TaskResult,
    ProgressInfo,
    FileDownloadRequest,
    CorpusCreate,
    CorpusResponse,
    CorpusListResponse,
    CorpusDocumentResponse,
    CorpusDocumentListResponse,
    AreaResponse,
    AreaListResponse,
    ReportResponse,
    ReportAnalysisItem,
    ReportIngestRequest,
    ReportIngestResponse,
    ReportIngestItem,
    ReportBatchIngestRequest,
    ReportBatchIngestResponse,
    ReportBatchIngestItem,
    ReportBatchReprocessRequest,
    ReportBatchReprocessResponse,
    ReportReprocessRequest,
    ReportStatusItem,
    ReportBatchStatusRequest,
    ReportBatchStatusResponse,
)
from .constants import (
    AnalysisType,
    AnalysisStatus,
    FileType,
    ErrorCode,
    EXPECTED_TASKS,
    DEFAULT_MODEL,
    DocumentKind,
    ConversionStatus,
    KIND_ALLOWED_EXTENSIONS,
    CONVERTED_EXTRA_FILE_TYPE,
)
from .exceptions import (
    ApoemaException,
    AnalysisNotFound,
    InvalidAnalysisInput,
    InvalidAnalysisState,
    InvalidURL,
    InvalidFileType,
    DatabaseError,
    CorpusNotFound,
    CorpusDocumentNotFound,
)
from .validators import (
    validate_analysis_request,
    determine_workflow_type,
    validate_model_choice,
    slugify,
)
from .middleware import setup_middleware
from . import database, file_manager, report_ingestion, report_service
from . import queue_repair
from zombie_kill import (
    kill_zombie_analysis as zombie_kill_single,
    cleanup_zombies as zombie_cleanup_all,
    run_watchdog_once,
)
from tasks import (
    enqueue_analysis_for_sequential_processing,
    ingest_report_batch,
    reprocess_report_batch,
)
from conversion_tasks import convert_corpus_document
from . import drive_ingestion
from .areas_catalog import CAPES_AREAS, area_key, area_code_from_name


config = get_config()

# Module logger (used by the zombie watchdog)
import logging
logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Zombie watchdog: periodic automatic cleanup of analyses stuck in
# 'processing'/'queued' (zombies that block the FIFO gate forever).
# ---------------------------------------------------------------------------
_WATCHDOG_INTERVAL = int(os.getenv("ZOMBIE_WATCHDOG_INTERVAL", "1800"))  # seconds
_WATCHDOG_THRESHOLD = int(os.getenv("ZOMBIE_WATCHDOG_THRESHOLD", "1800"))  # seconds


async def _zombie_watchdog_loop():
    """Background loop: every `_WATCHDOG_INTERVAL` seconds, kill stale zombies."""
    if _WATCHDOG_INTERVAL <= 0:
        logger.info("Zombie watchdog disabled (ZOMBIE_WATCHDOG_INTERVAL=0)")
        return
    logger.info(
        "Zombie watchdog started (interval=%ss, threshold=%ss)",
        _WATCHDOG_INTERVAL,
        _WATCHDOG_THRESHOLD,
    )
    while True:
        await asyncio.sleep(_WATCHDOG_INTERVAL)
        try:
            result = run_watchdog_once(older_than_seconds=_WATCHDOG_THRESHOLD)
            if result.get("killed"):
                logger.info(
                    "Watchdog killed zombies: %s (purged %d queue messages)",
                    result["killed"],
                    result.get("purged_messages", 0),
                )
        except Exception as e:  # never let the loop die
            logger.exception("Zombie watchdog pass failed: %s", e)

        # Orphan repair (separate concern, same cadence): when pending analyses
        # exist but nothing is processing, the FIFO gate is deadlocked by rows
        # whose messages were lost. Re-enqueue them oldest-first to unlock it.
        try:
            repair = await asyncio.to_thread(queue_repair.run_orphan_repair_once)
            if repair.get("deadlocked"):
                logger.info(
                    "Watchdog repaired orphaned pending: reenqueued=%d checked=%d skipped=%d",
                    repair.get("reenqueued", 0),
                    repair.get("checked", 0),
                    len(repair.get("skipped", [])),
                )
        except Exception as e:  # never let the loop die
            logger.exception("Orphan repair watchdog pass failed: %s", e)


@contextlib.asynccontextmanager
async def lifespan(app: FastAPI):
    """Start the zombie watchdog and the first-run Drive ingestion."""
    task = asyncio.create_task(_zombie_watchdog_loop())
    _start_drive_auto_ingest()
    yield
    task.cancel()


def _start_drive_auto_ingest():
    """Kick off idempotent Drive ingestion in the background (non-blocking).

    Only runs when DRIVE_AUTO_INGEST is enabled and DRIVE_FOLDER_ID is set.
    The ingestion downloads PDFs and enqueues conversion jobs; the converter
    worker consumes them, so the API stays responsive either way.
    """
    if not config.DRIVE_AUTO_INGEST:
        logger.info("Drive auto-ingest disabled (DRIVE_AUTO_INGEST=false)")
        return
    if not config.DRIVE_FOLDER_ID:
        logger.info("Drive auto-ingest skipped: DRIVE_FOLDER_ID is not set")
        return

    def _run():
        try:
            stats = drive_ingestion.ingest_drive_folder(config.DRIVE_FOLDER_ID)
            logger.info(f"Drive auto-ingest complete: {stats}")
        except Exception as e:
            logger.exception(f"Drive auto-ingest failed: {e}")

    asyncio.get_running_loop().run_in_executor(None, _run)


# Create FastAPI app
app = FastAPI(
    title="APOEMA API",
    description="API for APOEMA - AI-powered assessment analysis",
    version="1.0.0",
    lifespan=lifespan,
)

# Wire CORS, request logging, and generic exception handlers
setup_middleware(app)


def _document_response(doc: dict) -> CorpusDocumentResponse:
    """Build a CorpusDocumentResponse from a joined DB row."""
    return CorpusDocumentResponse(
        id=doc["id"],
        corpus_id=doc["corpus_id"],
        kind=doc["kind"],
        status=doc["status"],
        error=doc.get("error"),
        original_file_id=doc.get("original_file_id"),
        original_file_name=doc.get("original_file_name"),
        original_file_size=doc.get("original_file_size"),
        converted_file_id=doc.get("converted_file_id"),
        converted_file_name=doc.get("converted_file_name"),
        converted_file_size=doc.get("converted_file_size"),
        created_at=doc["created_at"],
        updated_at=doc.get("updated_at"),
    )


def _resolve_corpus_inputs(corpus_id: int):
    """Resolve a corpus into analysis inputs.

    Returns:
        (assessment_file, assessment_file_id, knowledge_files, mappings):
        the latest converted form becomes the assessment source and every
        completed attachment/addendum becomes an extra Knowledge file (retrieval).
    """
    corpus = database.get_corpus(corpus_id)  # 404 if missing
    forms = database.get_completed_documents_by_kinds(
        corpus_id, [DocumentKind.FORM.value]
    )
    if not forms:
        raise InvalidAnalysisInput(
            f"Corpus '{corpus['name']}' has no converted form (completed). "
            "Upload the form PDF and wait for the conversion job to finish."
        )
    form = forms[-1]  # latest converted form
    extras = database.get_completed_documents_by_kinds(
        corpus_id, [DocumentKind.ATTACHMENT.value, DocumentKind.ADDENDUM.value]
    )
    knowledge_files = [d["converted_file_path"] for d in extras]
    mappings = [(d["converted_file_id"], CONVERTED_EXTRA_FILE_TYPE) for d in extras]
    return form["converted_file_path"], form["converted_file_id"], knowledge_files, mappings


# Exception handlers
@app.exception_handler(ApoemaException)
async def apoema_exception_handler(request, exc: ApoemaException):
    """Handle APOEMA custom exceptions"""
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "error": exc.error_code.value,
            "message": exc.detail,
            "timestamp": datetime.now().isoformat(),
        },
    )


@app.exception_handler(HTTPException)
async def http_exception_handler(request, exc: HTTPException):
    """Handle HTTP exceptions"""
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "error": ErrorCode.INTERNAL_SERVER_ERROR.value,
            "message": str(exc.detail),
            "timestamp": datetime.now().isoformat(),
        },
    )


# Health check endpoint
@app.get(
    "/health",
    response_model=HealthCheckResponse,
    tags=["Health"],
)
async def health_check():
    """
    Health check endpoint

    Returns:
        Health status and service availability
    """
    services = {"api": "ok"}

    # Check database
    try:
        with database.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1")
        services["database"] = "ok"
    except Exception as e:
        services["database"] = f"error: {str(e)}"

    # Determine overall status
    overall_status = "ok" if all(v == "ok" for v in services.values()) else "degraded"

    return HealthCheckResponse(
        status=overall_status,
        timestamp=datetime.now(),
        services=services,
    )


# Helper function for resolving file sources
async def resolve_file_sources(request: AnalysisRequest) -> dict:
    """
    Resolve file sources by downloading from URLs if provided, otherwise using paths or file IDs.

    Args:
        request: AnalysisRequest with file specifications

    Returns:
        Dictionary with:
            - resolved file paths (assessment_file, pdf_path, png_path, csv_path)
            - file_ids: list of tuples (file_id, file_type) for downloaded files
    """
    resolved = {
        'assessment_file': request.assessment_file,
        'pdf_path': request.pdf_path,
        'png_path': request.png_path,
        'csv_path': request.csv_path,
        'file_ids': [],  # List of (file_id, file_type) tuples
    }

    # Download from URLs if provided and track file IDs
    if request.assessment_file_url:
        file_id, resolved['assessment_file'] = await file_manager.download_file_from_url(
            request.assessment_file_url,
            FileType.ASSESSMENT,
        )
        resolved['file_ids'].append((file_id, FileType.ASSESSMENT.value))

    if request.pdf_url:
        file_id, resolved['pdf_path'] = await file_manager.download_file_from_url(
            request.pdf_url,
            FileType.PDF,
        )
        resolved['file_ids'].append((file_id, FileType.PDF.value))

    if request.png_url:
        file_id, resolved['png_path'] = await file_manager.download_file_from_url(
            request.png_url,
            FileType.PNG,
        )
        resolved['file_ids'].append((file_id, FileType.PNG.value))

    if request.csv_url:
        file_id, resolved['csv_path'] = await file_manager.download_file_from_url(
            request.csv_url,
            FileType.CSV,
        )
        resolved['file_ids'].append((file_id, FileType.CSV.value))

    # Resolve file IDs to actual paths (for paths not set by URLs)
    if not resolved['assessment_file'] and request.assessment_file_id:
        resolved['assessment_file'] = file_manager.get_file_path(request.assessment_file_id)

    if not resolved['pdf_path'] and request.pdf_file_id:
        resolved['pdf_path'] = file_manager.get_file_path(request.pdf_file_id)

    if not resolved['png_path'] and request.png_file_id:
        resolved['png_path'] = file_manager.get_file_path(request.png_file_id)

    if not resolved['csv_path'] and request.csv_file_id:
        resolved['csv_path'] = file_manager.get_file_path(request.csv_file_id)

    return resolved


# Analysis endpoints
@app.post(
    "/api/analysis",
    response_model=AnalysisResponse,
    status_code=status.HTTP_201_CREATED,
    tags=["Analysis"],
)
async def create_analysis_endpoint(request: AnalysisRequest):
    """
    Submit a new analysis

    Args:
        request: Analysis request with file paths and model

    Returns:
        Analysis metadata with ID and status

    Raises:
        InvalidAnalysisInput: If input is invalid
    """
    try:
        # Resolve corpus_key -> corpus_id (textual key = corpus slug).
        if request.corpus_key:
            corpus = database.get_corpus_by_slug(request.corpus_key)
            if corpus is None:
                raise InvalidAnalysisInput(
                    f"Unknown area key '{request.corpus_key}'. "
                    "See GET /api/areas for the available keys."
                )
            request.corpus_id = corpus["id"]
            # Normalize: the textual key is resolved to its id; leaving both set
            # would trip the "mutually exclusive" check in validate_analysis_request.
            request.corpus_key = None

        # Validate input (including URLs)
        is_valid, error_msg = validate_analysis_request(
            assessment_file=request.assessment_file,
            assessment_file_id=request.assessment_file_id,
            assessment_file_url=request.assessment_file_url,
            pdf_path=request.pdf_path,
            pdf_file_id=request.pdf_file_id,
            pdf_url=request.pdf_url,
            png_path=request.png_path,
            png_file_id=request.png_file_id,
            png_url=request.png_url,
            csv_path=request.csv_path,
            csv_file_id=request.csv_file_id,
            csv_url=request.csv_url,
            model=request.model,
            corpus_id=request.corpus_id,
            corpus_key=request.corpus_key,
        )
        if not is_valid:
            raise InvalidAnalysisInput(error_msg)

        # Validate model
        validate_model_choice(request.model)

        # Resolve corpus (if provided): converted form = assessment,
        # converted attachments/addenda = extra Knowledge files.
        knowledge_files = []
        corpus_mappings = []
        converted_form_id = None
        if request.corpus_id:
            assessment_file, converted_form_id, knowledge_files, corpus_mappings = (
                _resolve_corpus_inputs(request.corpus_id)
            )

        # Resolve file sources (download from URLs, resolve IDs to paths)
        resolved_files = await resolve_file_sources(request)
        if not request.corpus_id:
            assessment_file = resolved_files['assessment_file']
        pdf_path = resolved_files['pdf_path']
        png_path = resolved_files['png_path']
        csv_path = resolved_files['csv_path']
        downloaded_file_ids = resolved_files['file_ids']

        # Determine workflow type (with resolved file paths)
        workflow_type = determine_workflow_type(
            pdf_path,
            png_path,
            csv_path,
        )

        # Create analysis record
        analysis_id = database.create_analysis(
            analysis_type=workflow_type,
            status=AnalysisStatus.PENDING.value,
            model=request.model,
            important_programs=request.important_programs,
            corpus_id=request.corpus_id,
            report_reference=request.report_reference,
        )

        # Collect all file IDs for mapping (both downloaded and passed as reference)
        all_file_mappings = list(downloaded_file_ids)  # Downloaded files

        # Corpus-sourced files: the converted form (assessment) and every
        # converted attachment/addendum (knowledge extras) mapped for retry support.
        if request.corpus_id and converted_form_id:
            all_file_mappings.append((converted_form_id, FileType.ASSESSMENT.value))
            all_file_mappings.extend(corpus_mappings)

        # Add file IDs that were passed as references (not downloaded)
        if request.assessment_file_id and not any(ftype == FileType.ASSESSMENT.value for _, ftype in downloaded_file_ids):
            all_file_mappings.append((request.assessment_file_id, FileType.ASSESSMENT.value))

        if request.pdf_file_id and not any(ftype == FileType.PDF.value for _, ftype in downloaded_file_ids):
            all_file_mappings.append((request.pdf_file_id, FileType.PDF.value))

        if request.png_file_id and not any(ftype == FileType.PNG.value for _, ftype in downloaded_file_ids):
            all_file_mappings.append((request.png_file_id, FileType.PNG.value))

        if request.csv_file_id and not any(ftype == FileType.CSV.value for _, ftype in downloaded_file_ids):
            all_file_mappings.append((request.csv_file_id, FileType.CSV.value))

        # Create file mappings for all files (downloaded and referenced)
        for file_id, file_type in all_file_mappings:
            database.create_analysis_file_mapping(
                analysis_id=analysis_id,
                file_id=file_id,
                file_type=file_type,
            )

        # Submit Dramatiq task (via queue manager for sequential processing)
        enqueue_analysis_for_sequential_processing.send(
            analysis_id=analysis_id,
            assessment_file=assessment_file,
            pdf_file=pdf_path,
            png_file=png_path,
            csv_file=csv_path,
            output_prefix=f"analysis_{analysis_id}",
            model=request.model,
            important_programs=request.important_programs,
            knowledge_files=knowledge_files,
        )

        return AnalysisResponse(
            id=analysis_id,
            type=workflow_type,
            status=AnalysisStatus.PENDING.value,
            created_at=datetime.now(),
            important_programs=request.important_programs,
            corpus_id=request.corpus_id,
            report_reference=request.report_reference,
        )

    except ApoemaException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(e),
        )


@app.post(
    "/api/analysis/{analysis_id}/retry",
    response_model=AnalysisResponse,
    tags=["Analysis"],
)
async def retry_analysis_endpoint(analysis_id: int):
    """
    Re-queue a failed analysis.

    Uses the same analysis_id (and therefore the same output_prefix), so the
    flow resumes from the last checkpointed task instead of starting over.
    """
    try:
        analysis = database.get_analysis(analysis_id)

        if analysis["status"] != AnalysisStatus.FAILED.value:
            raise InvalidAnalysisState(
                f"Only failed analyses can be retried (current status: {analysis['status']})"
            )

        # Rebuild the original input file paths from the stored mappings.
        # NOTE: converted attachments/addenda share file_type 'attachment', so
        # collect them as a list instead of a single-path dict.
        files = database.get_analysis_files(analysis_id)
        paths = {}
        knowledge_files = []
        for f in files:
            if f["file_type"] == CONVERTED_EXTRA_FILE_TYPE:
                knowledge_files.append(f["file_path"])
            elif f["file_type"] not in paths:
                paths[f["file_type"]] = f["file_path"]
        assessment_file = paths.get(FileType.ASSESSMENT.value)
        if not assessment_file:
            raise InvalidAnalysisInput(
                "Analysis has no assessment file mapping; cannot retry"
            )

        # Guard against missing input files (the flow would fail at startup)
        for label, path in (
            ("assessment", assessment_file),
            ("pdf", paths.get(FileType.PDF.value)),
            ("png", paths.get(FileType.PNG.value)),
            ("csv", paths.get(FileType.CSV.value)),
        ):
            if path and not os.path.exists(path):
                raise InvalidAnalysisInput(
                    f"Input file for '{label}' no longer exists: {path}"
                )
        for kf in knowledge_files:
            if not os.path.exists(kf):
                raise InvalidAnalysisInput(
                    f"Knowledge file no longer exists: {kf}"
                )

        model = analysis.get("model") or os.getenv("DEFAULT_MODEL") or DEFAULT_MODEL
        validate_model_choice(model)
        important_programs = analysis.get("important_programs") or []

        # Re-enqueue with the SAME output_prefix so the checkpoint is resumed.
        # Note: status is NOT flipped to 'processing' here — the run actor's
        # atomic claim (advisory-lock gate) owns that transition, so a retried
        # analysis can never show 'processing' while actually waiting in the
        # queue (which would wrongly block other analyses).
        enqueue_analysis_for_sequential_processing.send(
            analysis_id=analysis_id,
            assessment_file=assessment_file,
            pdf_file=paths.get(FileType.PDF.value) or "",
            png_file=paths.get(FileType.PNG.value) or "",
            csv_file=paths.get(FileType.CSV.value) or "",
            output_prefix=f"analysis_{analysis_id}",
            model=model,
            important_programs=important_programs,
            knowledge_files=knowledge_files,
        )

        return AnalysisResponse(
            id=analysis_id,
            type=analysis["type"],
            status=AnalysisStatus.PROCESSING.value,
            created_at=analysis["created_at"],
            important_programs=important_programs,
            corpus_id=analysis.get("corpus_id"),
            report_reference=analysis.get("report_reference"),
        )

    except ApoemaException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(e),
        )


@app.post(
    "/api/analysis/{analysis_id}/zombie-kill",
    tags=["Analysis"],
)
async def zombie_kill_endpoint(analysis_id: int):
    """
    Kill a single zombie analysis.

    A zombie is an analysis stuck in 'processing'/'queued' whose worker died
    or stalled (e.g. runaway generation). Zombies block the FIFO gate forever.
    This marks it 'failed' and purges the RabbitMQ queues so any orphaned
    message stops looping (the resurrection trap).

    Returns 200 with {"killed": true, ...} if the analysis was a zombie, or
    200 with {"killed": false, ...} if it was not in a zombie state.
    """
    try:
        result = zombie_kill_single(analysis_id)
        return result
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(e),
        )


@app.post(
    "/api/zombies/cleanup",
    tags=["Analysis"],
)
async def zombie_cleanup_endpoint(
    older_than_seconds: int = Query(1800, ge=60, description="Minimum age (seconds) of a 'processing'/'queued' analysis to be considered a zombie"),
):
    """
    Kill every zombie analysis older than `older_than_seconds`.

    Marks all stale 'processing'/'queued' analyses as 'failed' and purges the
    RabbitMQ queues. Useful both manually and as the target of a scheduled
    cleanup (cron/watchdog).

    Default threshold: 1800s (30 min) — the longest observed legitimate run.
    """
    try:
        result = zombie_cleanup_all(older_than_seconds=older_than_seconds)
        return result
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(e),
        )


@app.post(
    "/api/analysis/repair-orphans",
    tags=["Analysis"],
)
async def repair_orphans_endpoint(
    max_count: Optional[int] = Query(
        None,
        ge=1,
        description="Optional cap on how many pending analyses to re-enqueue (default: all)",
    ),
):
    """
    Re-enqueue orphaned 'pending' analyses whose RabbitMQ messages were lost.

    A queue purge (manual or the zombie-kill blanket purge) deletes messages
    while their rows stay 'pending'; the FIFO gate then blocks every analysis
    behind them forever. This rebuilds each orphan's inputs from its file
    mappings and re-enqueues it through the gate, oldest first. Safe to call
    repeatedly: the gate actor drops duplicate messages for analyses already
    running/done, and checkpoint/resume keeps execution idempotent.
    """
    try:
        result = await asyncio.to_thread(
            queue_repair.repair_orphaned_pending, max_count=max_count
        )
        return result
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(e),
        )


@app.post(
    "/api/analysis/cancel-pending",
    tags=["Analysis"],
)
async def cancel_pending_endpoint():
    """
    Clear the pending queue WITHOUT running it.

    Marks every 'pending' analysis 'cancelled' (a terminal, non-blocking status
    the FIFO gate ignores) and purges the analysis queues so no residual message
    survives to re-deliver. A cancelled analysis can never execute — the run
    actor's idempotency guard drops its messages and the claim's CAS excludes it.

    Use this when a large backlog was enqueued by mistake and you want to empty
    the queue instead of processing it. Not reversible via the retry endpoint
    (which only re-runs 'failed' analyses); to process the work again, submit new
    analyses.
    """
    try:
        result = await asyncio.to_thread(queue_repair.cancel_pending, purge=True)
        return result
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(e),
        )


@app.get(
    "/api/analysis/{analysis_id}",
    response_model=AnalysisDetailResponse,
    tags=["Analysis"],
)
async def get_analysis_endpoint(analysis_id: int):
    """
    Get detailed information about an analysis

    Args:
        analysis_id: ID of analysis

    Returns:
        Complete analysis details with all results

    Raises:
        AnalysisNotFound: If analysis doesn't exist
    """
    try:
        # Get analysis
        analysis = database.get_analysis(analysis_id)

        # Get results
        results = database.get_analysis_results(analysis_id)
        task_results = [
            TaskResult(
                id=r["id"],
                task_name=r["task_name"],
                result=r["result"],
                result_json=r["result_json"],
                created_at=r["created_at"],
            )
            for r in results
        ]

        # Calculate progress
        expected_tasks = EXPECTED_TASKS.get(analysis["type"], 0)
        completed_tasks = len(results)
        percentage = (completed_tasks / expected_tasks * 100) if expected_tasks > 0 else 0

        progress = ProgressInfo(
            total_tasks_expected=expected_tasks,
            completed_tasks=completed_tasks,
            percentage=round(percentage, 2),
        )

        return AnalysisDetailResponse(
            id=analysis["id"],
            type=analysis["type"],
            status=analysis["status"],
            created_at=analysis["created_at"],
            updated_at=analysis["updated_at"],
            important_programs=analysis.get("important_programs") or None,
            corpus_id=analysis.get("corpus_id"),
            report_reference=analysis.get("report_reference"),
            results=task_results,
            progress=progress,
        )

    except AnalysisNotFound:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(e),
        )


@app.get(
    "/api/analysis",
    response_model=AnalysisListResponse,
    tags=["Analysis"],
)
async def list_analyses_endpoint(
    skip: int = Query(0, ge=0),
    limit: int = Query(10, ge=1, le=100),
    type: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
):
    """
    List analyses with pagination and filters

    Args:
        skip: Number of records to skip
        limit: Maximum number of records
        type: Filter by analysis type (pdf, png_csv, basic)
        status: Filter by status (pending, processing, completed, failed)

    Returns:
        Paginated list of analyses
    """
    try:
        total, analyses = database.get_all_analyses(
            skip=skip,
            limit=limit,
            analysis_type=type,
            status=status,
        )

        items = [
            {
                "id": a["id"],
                "type": a["type"],
                "status": a["status"],
                "created_at": a["created_at"],
                "results_count": a.get("results_count", 0),
                "important_programs": a.get("important_programs") or None,
            }
            for a in analyses
        ]

        return AnalysisListResponse(
            total=total,
            skip=skip,
            limit=limit,
            items=items,
        )

    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(e),
        )


@app.get(
    "/api/reports/{report_reference}",
    response_model=ReportResponse,
    tags=["Analysis"],
)
async def get_report_endpoint(report_reference: str):
    """
    Aggregate every analysis that belongs to a report (shared report_reference).

    A report is composed of several images, each analyzed independently with the
    same report_reference. This endpoint returns all those analyses in a single
    array, each carrying its input paths (png/csv/pdf/assessment) so the caller
    can map each analysis back to the image it was produced from.

    Returns an empty analyses array (not an error) when no analysis matches the
    reference — a fresh report simply has no analyses yet.
    """
    try:
        analyses = database.get_analyses_by_report(report_reference)

        items = []
        for a in analyses:
            # Input paths come from the analysis_file_mapping (the same source
            # the retry endpoint uses to rebuild inputs), so the caller can
            # relate each analysis to the image it was run on.
            files = database.get_analysis_files(a["id"])
            paths = {}
            for f in files:
                if f["file_type"] not in paths:
                    paths[f["file_type"]] = f["file_path"]

            results = database.get_analysis_results(a["id"])
            task_results = [
                TaskResult(
                    id=r["id"],
                    task_name=r["task_name"],
                    result=r["result"],
                    result_json=r["result_json"],
                    created_at=r["created_at"],
                )
                for r in results
            ]

            items.append(
                ReportAnalysisItem(
                    id=a["id"],
                    type=a["type"],
                    status=a["status"],
                    created_at=a["created_at"],
                    important_programs=a.get("important_programs") or None,
                    corpus_id=a.get("corpus_id"),
                    assessment_path=paths.get(FileType.ASSESSMENT.value),
                    pdf_path=paths.get(FileType.PDF.value),
                    png_path=paths.get(FileType.PNG.value),
                    csv_path=paths.get(FileType.CSV.value),
                    results=task_results,
                )
            )

        return ReportResponse(
            report_reference=report_reference,
            total=len(items),
            analyses=items,
        )

    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(e),
        )


@app.post(
    "/api/reports/ingest",
    response_model=ReportIngestResponse,
    status_code=status.HTTP_201_CREATED,
    tags=["Analysis"],
)
async def ingest_report_endpoint(request: ReportIngestRequest):
    """Consume a published APOEMA report and enqueue one analysis per chart.

    Given a report id (the md5 in ``.../apoema-pg/view/<id>``), this endpoint:

    1. Reads ``info-report`` to learn the CAPES area name and resolves it to an
       corpus (by textual key) whose converted form becomes the assessment
       source for every chart analysis.
    2. Reads ``charts`` to list the report's charts.
    3. For each chart that has a file, downloads the PNG and fetches its CSV,
       then creates a ``png_csv`` analysis (all grouped under the same
       ``report_reference`` = report id) and enqueues it.

    Idempotent: re-ingesting the same report id skips charts that already have
    an analysis under that reference.
    """
    try:
        # The service runs blocking ``requests``; offload to a thread so the
        # async endpoint does not block the event loop.
        response = await asyncio.to_thread(
            report_service.ingest_report,
            request.report_id,
            request.model,
            request.important_programs,
        )
        return response

    except ApoemaException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(e),
        )


@app.post(
    "/api/reports/ingest-batch",
    response_model=ReportBatchIngestResponse,
    status_code=status.HTTP_202_ACCEPTED,
    tags=["Analysis"],
)
async def ingest_reports_batch_endpoint(request: ReportBatchIngestRequest):
    """Enqueue a list of APOEMA reports to be ingested one at a time.

    The batch is processed asynchronously by a Dramatiq actor
    (``ingest_report_batch``): each report id in ``reports_list`` is consumed
    (charts fetched, PNGs/CSVs downloaded, one ``png_csv`` analysis per chart,
    all grouped under ``report_reference`` = report id) in list order. A report
    that fails to resolve is recorded and skipped without aborting the rest.

    Returns 202 immediately with the list of report ids accepted; track the
    per-report outcome through the worker log (``[Reports] ...``) and the
    ``GET /api/reports/{report_id}`` aggregation endpoint.
    """
    try:
        # Validate the ids up front so a malformed entry fails fast, before
        # consuming any worker time.
        for report_id in request.reports_list:
            if not report_ingestion.validate_report_id(report_id):
                raise InvalidAnalysisInput(
                    f"Invalid report id: {report_id!r} (expected an md5-style hex token)"
                )

        ingest_report_batch.send(
            reports=request.reports_list,
            model=request.model,
            important_programs=request.important_programs,
        )

        items = [
            ReportBatchIngestItem(report_id=rid, status="queued")
            for rid in request.reports_list
        ]
        return ReportBatchIngestResponse(
            total=len(request.reports_list),
            items=items,
        )

    except ApoemaException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(e),
        )


@app.post(
    "/api/reports/reprocess-batch",
    response_model=ReportBatchReprocessResponse,
    status_code=status.HTTP_202_ACCEPTED,
    tags=["Analysis"],
)
async def reprocess_reports_batch_endpoint(request: ReportBatchReprocessRequest):
    """Enqueue a list of APOEMA reports to be reprocessed one at a time.

    The batch is processed asynchronously by a Dramatiq actor
    (``reprocess_report_batch``): each report id in ``reports_list`` is deleted
    (analyses + checkpoints + per-chart assets) and re-ingested in list order.
    With ``partial=true``, only each report's FAILED analyses are re-enqueued
    (completed/pending/processing stay intact). A report that fails to
    reprocess is recorded and skipped without aborting the rest.

    Returns 202 immediately with the list of report ids accepted; track the
    per-report outcome through the worker log (``[Reports] ...``) and the
    ``POST /api/reports/status`` endpoint.
    """
    try:
        for report_id in request.reports_list:
            if not report_ingestion.validate_report_id(report_id):
                raise InvalidAnalysisInput(
                    f"Invalid report id: {report_id!r} (expected an md5-style hex token)"
                )

        reprocess_report_batch.send(
            reports=request.reports_list,
            model=request.model,
            important_programs=request.important_programs,
            partial=request.partial,
        )

        items = [
            ReportBatchIngestItem(report_id=rid, status="queued")
            for rid in request.reports_list
        ]
        return ReportBatchReprocessResponse(
            total=len(request.reports_list),
            items=items,
        )

    except ApoemaException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(e),
        )


@app.post(
    "/api/reports/{report_id}/reprocess",
    tags=["Analysis"],
)
async def reprocess_report_endpoint(report_id: str, request: ReportReprocessRequest):
    """Delete a report's analyses and re-ingest it, fully or partially.

    ``partial=false`` (default): delete EVERY analysis under ``report_reference``
    = report id (and their checkpoints + per-chart PNG/CSV assets), then re-run
    the normal ingest — every chart becomes a fresh ``pending`` analysis.

    ``partial=true``: delete only the NON-completed analyses (failed, pending,
    processing, cancelled), keep ``completed``, then re-run the ingest — the
    idempotent ingest recreates only the deleted charts as ``pending``.

    Both return the same ``ReportIngestResponse`` as ``ingest_report``.
    """
    try:
        if not report_ingestion.validate_report_id(report_id):
            raise InvalidAnalysisInput(
                f"Invalid report id: {report_id!r} (expected an md5-style hex token)"
            )
        response = await asyncio.to_thread(
            report_service.reprocess_report,
            report_id,
            request.model,
            request.important_programs,
            request.partial,
        )
        return response

    except ApoemaException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(e),
        )


@app.post(
    "/api/reports/status",
    response_model=ReportBatchStatusResponse,
    tags=["Analysis"],
)
async def reports_status_endpoint(request: ReportBatchStatusRequest):
    """Return the completion status of a list of reports.

    For each report id, counts its analyses by status and reports the
    completion percentage. ``needs_reprocess`` is True when the report has at
    least one ``failed`` analysis (the caller can then hit the reprocess
    endpoint). A report id with no analyses at all is reported as
    ``total: 0`` / ``completion_pct: 0``.
    """
    try:
        items = []
        for report_id in request.reports_list:
            if not report_ingestion.validate_report_id(report_id):
                raise InvalidAnalysisInput(
                    f"Invalid report id: {report_id!r} (expected an md5-style hex token)"
                )
            counts = database.get_report_status_counts(report_id)
            total = sum(counts.values())
            completed = counts.get(AnalysisStatus.COMPLETED.value, 0)
            failed = counts.get(AnalysisStatus.FAILED.value, 0)
            pending = counts.get(AnalysisStatus.PENDING.value, 0)
            processing = counts.get(AnalysisStatus.PROCESSING.value, 0)
            completion_pct = round((completed / total) * 100, 2) if total else 0.0
            items.append(
                ReportStatusItem(
                    report_id=report_id,
                    total=total,
                    completed=completed,
                    failed=failed,
                    pending=pending,
                    processing=processing,
                    completion_pct=completion_pct,
                    needs_reprocess=failed > 0,
                )
            )
        return ReportBatchStatusResponse(items=items)

    except ApoemaException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(e),
        )


@app.delete(
    "/api/analysis/{analysis_id}",
    response_model=DeleteResponse,
    tags=["Analysis"],
)
async def delete_analysis_endpoint(analysis_id: int):
    """
    Delete an analysis and its results

    Args:
        analysis_id: ID of analysis to delete

    Returns:
        Confirmation message
    """
    try:
        # Verify analysis exists
        _ = database.get_analysis(analysis_id)

        # Delete analysis (cascade deletes results and mappings)
        database.delete_analysis(analysis_id)

        return DeleteResponse(
            message="Analysis deleted successfully",
            id=analysis_id,
        )

    except AnalysisNotFound:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(e),
        )


@app.get(
    "/api/analysis/{analysis_id}/results",
    response_model=ResultsResponse,
    tags=["Analysis"],
)
async def get_analysis_results_endpoint(
    analysis_id: int,
    task_name: Optional[str] = Query(None),
):
    """
    Get all results for an analysis

    Args:
        analysis_id: ID of analysis
        task_name: Optional filter by specific task

    Returns:
        List of task results
    """
    try:
        # Verify analysis exists
        _ = database.get_analysis(analysis_id)

        # Get results
        results = database.get_analysis_results(analysis_id, task_name)
        task_results = [
            TaskResult(
                id=r["id"],
                task_name=r["task_name"],
                result=r["result"],
                result_json=r["result_json"],
                created_at=r["created_at"],
            )
            for r in results
        ]

        return ResultsResponse(
            analysis_id=analysis_id,
            results=task_results,
        )

    except AnalysisNotFound:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(e),
        )


# File upload endpoints
@app.post(
    "/api/files/assessment",
    response_model=FileUploadResponse,
    status_code=status.HTTP_201_CREATED,
    tags=["Files"],
)
async def upload_assessment_file(
    file: UploadFile = File(...),
    analysis_id: Optional[int] = Query(None),
):
    """
    Upload assessment JSON file

    Args:
        file: JSON file to upload
        analysis_id: Optional associated analysis ID

    Returns:
        File metadata with ID
    """
    try:
        file_id, file_path = await file_manager.save_uploaded_file(
            file,
            FileType.ASSESSMENT,
            analysis_id,
        )

        file_record = database.get_analysis_file(file_id)

        return FileUploadResponse(
            id=file_record["id"],
            filename=file_record["file_name"],
            file_type=file_record["file_type"],
            size=file_record["file_size"],
            created_at=file_record["created_at"],
        )

    except ApoemaException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(e),
        )


@app.post(
    "/api/files/pdf",
    response_model=FileUploadResponse,
    status_code=status.HTTP_201_CREATED,
    tags=["Files"],
)
async def upload_pdf_file(
    file: UploadFile = File(...),
    analysis_id: Optional[int] = Query(None),
):
    """
    Upload PDF report file
    """
    try:
        file_id, file_path = await file_manager.save_uploaded_file(
            file,
            FileType.PDF,
            analysis_id,
        )

        file_record = database.get_analysis_file(file_id)

        return FileUploadResponse(
            id=file_record["id"],
            filename=file_record["file_name"],
            file_type=file_record["file_type"],
            size=file_record["file_size"],
            created_at=file_record["created_at"],
        )

    except ApoemaException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(e),
        )


@app.post(
    "/api/files/png",
    response_model=FileUploadResponse,
    status_code=status.HTTP_201_CREATED,
    tags=["Files"],
)
async def upload_png_file(
    file: UploadFile = File(...),
    analysis_id: Optional[int] = Query(None),
):
    """Upload PNG plot image"""
    try:
        file_id, file_path = await file_manager.save_uploaded_file(
            file,
            FileType.PNG,
            analysis_id,
        )

        file_record = database.get_analysis_file(file_id)

        return FileUploadResponse(
            id=file_record["id"],
            filename=file_record["file_name"],
            file_type=file_record["file_type"],
            size=file_record["file_size"],
            created_at=file_record["created_at"],
        )

    except ApoemaException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(e),
        )


@app.post(
    "/api/files/csv",
    response_model=FileUploadResponse,
    status_code=status.HTTP_201_CREATED,
    tags=["Files"],
)
async def upload_csv_file(
    file: UploadFile = File(...),
    analysis_id: Optional[int] = Query(None),
):
    """
    Upload CSV data file
    """
    try:
        file_id, file_path = await file_manager.save_uploaded_file(
            file,
            FileType.CSV,
            analysis_id,
        )

        file_record = database.get_analysis_file(file_id)

        return FileUploadResponse(
            id=file_record["id"],
            filename=file_record["file_name"],
            file_type=file_record["file_type"],
            size=file_record["file_size"],
            created_at=file_record["created_at"],
        )

    except ApoemaException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(e),
        )


@app.post(
    "/api/files/download-from-url",
    response_model=FileUploadResponse,
    status_code=status.HTTP_201_CREATED,
    tags=["Files"],
)
async def download_file_from_url(
    request: FileDownloadRequest,
):
    """
    Download a file from a URL and save it to the system

    Args:
        request: Download request with URL, file type, and optional analysis ID

    Returns:
        File metadata with ID

    Raises:
        InvalidAnalysisInput: If URL is invalid
        URLFetchError: If download fails
    """
    try:
        file_id, file_path = await file_manager.download_file_from_url(
            request.url,
            request.file_type,
        )

        file_record = database.get_analysis_file(file_id)

        return FileUploadResponse(
            id=file_record["id"],
            filename=file_record["file_name"],
            file_type=file_record["file_type"],
            size=file_record["file_size"],
            created_at=file_record["created_at"],
        )

    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(e),
        )


@app.post(
    "/api/files/exists",
    response_model=FileExistsResponse,
    tags=["Files"],
)
async def check_file_exists(request: FileExistsRequest):
    """
    Check if a file from a given URL already exists in the system

    Args:
        request: FileExistsRequest with URL to check

    Returns:
        FileExistsResponse with existence status and file details if it exists

    Raises:
        HTTPException: 400 if URL is invalid, 500 if database error occurs
    """
    try:
        # Validate URL format
        from .validators import validate_url
        validate_url(request.url)

        # Check if file exists
        file_record = file_manager.get_file_by_url(request.url)

        if file_record:
            return FileExistsResponse(
                exists=True,
                file_id=file_record["id"],
                filename=file_record["file_name"],
                created_at=file_record["created_at"],
            )
        else:
            return FileExistsResponse(
                exists=False,
                file_id=None,
                filename=None,
                created_at=None,
            )

    except InvalidURL as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid URL: {str(e)}",
        )
    except DatabaseError as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Database error: {str(e)}",
        )
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(e),
        )


@app.delete(
    "/api/files/{file_id}",
    response_model=DeleteResponse,
    tags=["Files"],
)
async def delete_file_endpoint(file_id: int):
    """
    Delete an uploaded file

    Args:
        file_id: ID of file to delete

    Returns:
        Confirmation message
    """
    try:
        file_manager.delete_file(file_id)

        return DeleteResponse(
            message="File deleted successfully",
            id=file_id,
        )

    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(e),
        )


# Root redirect
@app.get("/", tags=["Root"])
async def root():
    """Redirect to API documentation"""
    from fastapi.responses import RedirectResponse
    return RedirectResponse(url="/docs")


# ---------------------------------------------------------------------------
# Corpora (CAPES area corpus) — document upload + PDF/XLSX -> JSON
# ---------------------------------------------------------------------------
@app.get(
    "/api/corpora",
    response_model=CorpusListResponse,
    tags=["Corpora"],
)
async def list_corpora_endpoint():
    """List corpora (CAPES area corpora) with document counts."""
    try:
        rows = database.list_corpora()
        items = [
            CorpusResponse(
                id=r["id"],
                name=r["name"],
                slug=r["slug"],
                quadrennium=r.get("quadrennium"),
                created_at=r["created_at"],
                total_documents=r.get("total_documents", 0),
                completed_documents=r.get("completed_documents", 0),
            )
            for r in rows
        ]
        return CorpusListResponse(total=len(items), items=items)
    except ApoemaException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(e),
        )


@app.post(
    "/api/corpora",
    response_model=CorpusResponse,
    status_code=status.HTTP_201_CREATED,
    tags=["Corpora"],
)
async def create_corpus_endpoint(request: CorpusCreate):
    """Create a corpus (e.g. 'Ciência da Computação')."""
    try:
        slug = slugify(request.name)
        existing = [i for i in database.list_corpora() if i["slug"] == slug]
        if existing:
            raise InvalidAnalysisInput(
                f"Corpus '{request.name}' already exists (id {existing[0]['id']})"
            )
        corpus_id = database.create_corpus(
            name=request.name, slug=slug, quadrennium=request.quadrennium
        )
        corpus = database.get_corpus(corpus_id)
        return CorpusResponse(
            id=corpus["id"],
            name=corpus["name"],
            slug=corpus["slug"],
            quadrennium=corpus.get("quadrennium"),
            created_at=corpus["created_at"],
            total_documents=0,
            completed_documents=0,
        )
    except ApoemaException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(e),
        )


@app.get(
    "/api/corpora/{corpus_id}",
    response_model=CorpusResponse,
    tags=["Corpora"],
)
async def get_corpus_endpoint(corpus_id: int):
    """Get a corpus with its document counts."""
    try:
        corpus = database.get_corpus(corpus_id)  # 404 if missing
        docs = database.list_corpus_documents(corpus_id)
        return CorpusResponse(
            id=corpus["id"],
            name=corpus["name"],
            slug=corpus["slug"],
            quadrennium=corpus.get("quadrennium"),
            created_at=corpus["created_at"],
            total_documents=len(docs),
            completed_documents=sum(1 for d in docs if d["status"] == ConversionStatus.COMPLETED.value),
        )
    except ApoemaException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(e),
        )


@app.post(
    "/api/corpora/{corpus_id}/documents",
    response_model=CorpusDocumentResponse,
    status_code=status.HTTP_201_CREATED,
    tags=["Corpora"],
)
async def upload_corpus_document(
    corpus_id: int,
    file: UploadFile = File(...),
    kind: str = Form(...),
):
    """Upload a form (PDF) or attachment/addendum (PDF/XLSX) into a corpus.

    The upload is saved and a Dramatiq conversion job is enqueued on the
    'conversion' queue; poll GET /api/corpora/{id}/documents for status.
    """
    try:
        _ = database.get_corpus(corpus_id)  # 404 if missing

        if kind not in (DocumentKind.FORM.value, DocumentKind.ATTACHMENT.value, DocumentKind.ADDENDUM.value):
            raise InvalidAnalysisInput(
                f"kind must be one of: form, attachment, addendum (got '{kind}')"
            )

        from pathlib import Path as _Path

        file_ext = _Path(file.filename or "").suffix.lower()
        allowed = KIND_ALLOWED_EXTENSIONS.get(kind, [])
        if file_ext not in allowed:
            raise InvalidFileType(file_ext, allowed)

        file_type = FileType.XLSX if file_ext == ".xlsx" else FileType.PDF
        file_id, _ = await file_manager.save_uploaded_file(file, file_type)

        document_id = database.create_corpus_document(
            corpus_id=corpus_id,
            kind=kind,
            original_file_id=file_id,
        )
        # Fire-and-forget conversion job (dedicated 'conversion' queue).
        convert_corpus_document.send(document_id=document_id)

        doc = database.get_corpus_document(document_id)
        return _document_response(doc)
    except ApoemaException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(e),
        )


@app.get(
    "/api/corpora/{corpus_id}/documents",
    response_model=CorpusDocumentListResponse,
    tags=["Corpora"],
)
async def list_corpus_documents_endpoint(corpus_id: int):
    """List the documents of a corpus (with conversion status)."""
    try:
        _ = database.get_corpus(corpus_id)  # 404 if missing
        docs = database.list_corpus_documents(corpus_id)
        return CorpusDocumentListResponse(
            corpus_id=corpus_id,
            items=[_document_response(d) for d in docs],
        )
    except ApoemaException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(e),
        )


@app.get(
    "/api/corpora/{corpus_id}/documents/{document_id}",
    response_model=CorpusDocumentResponse,
    tags=["Corpora"],
)
async def get_corpus_document_endpoint(corpus_id: int, document_id: int):
    """Get one corpus document (conversion status + converted file info)."""
    try:
        doc = database.get_corpus_document(document_id)
        if doc["corpus_id"] != corpus_id:
            raise CorpusDocumentNotFound(document_id)
        return _document_response(doc)
    except ApoemaException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(e),
        )


@app.get(
    "/api/corpora/{corpus_id}/documents/{document_id}/content",
    tags=["Corpora"],
)
async def get_corpus_document_content(corpus_id: int, document_id: int):
    """Download the converted JSON of a corpus document."""
    try:
        doc = database.get_corpus_document(document_id)
        if doc["corpus_id"] != corpus_id:
            raise CorpusDocumentNotFound(document_id)
        if doc["status"] != ConversionStatus.COMPLETED.value:
            raise InvalidAnalysisState(
                f"Document not converted yet (status: {doc['status']})"
            )
        converted_path = doc.get("converted_file_path")
        if not converted_path or not os.path.exists(converted_path):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Converted JSON file missing for document {document_id}",
            )
        filename = doc.get("converted_file_name") or f"doc_{document_id}.json"
        return FileResponse(
            converted_path,
            media_type="application/json",
            filename=filename,
        )
    except ApoemaException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(e),
        )


@app.post(
    "/api/areas/ingest",
    tags=["Areas"],
)
async def ingest_drive_areas_endpoint():
    """Re-run the Drive form ingestion (idempotent).

    Downloads any new forms/attachments added to the configured Drive folder,
    registers them through the corpus+conversion pipeline, and re-enqueues
    documents still pending/failed. Uses DRIVE_FOLDER_ID from config.
    """
    if not config.DRIVE_FOLDER_ID:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="DRIVE_FOLDER_ID is not configured",
        )
    try:
        stats = await asyncio.to_thread(
            drive_ingestion.ingest_drive_folder, config.DRIVE_FOLDER_ID
        )
        return stats
    except ApoemaException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(e),
        )


@app.get(
    "/api/areas",
    response_model=AreaListResponse,
    tags=["Areas"],
)
async def list_areas_endpoint():
    """Every catalogued CAPES area.

    Merges the static catalog (filename code -> official name -> textual key)
    with the ingestion state from the DB (corpus/document ids, conversion
    status, quadrennium, drive file id). Areas not yet ingested have null ids
    and status, so this doubles as the "what's missing" panel.
    """
    try:
        db_rows = {
            r["slug"]: r
            for r in database.get_area_rows()
            if r.get("slug")
        }
        items = []
        for code, name in sorted(CAPES_AREAS.items(), key=lambda kv: kv[0]):
            key = area_key(code)
            row = db_rows.get(key, {})
            items.append(
                AreaResponse(
                    code=code,
                    name=name,
                    key=key,
                    corpus_id=row.get("corpus_id"),
                    document_id=row.get("document_id"),
                    converted_file_id=row.get("converted_file_id"),
                    status=row.get("status"),
                    quadrennium=row.get("quadrennium"),
                    drive_file_id=row.get("drive_file_id"),
                )
            )
        return AreaListResponse(total=len(items), items=items)
    except ApoemaException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(e),
        )


@app.delete(
    "/api/assessment-task-cache/{converted_form_id}",
    tags=["AssessmentTaskCache"],
)
async def delete_assessment_task_cache_endpoint(
    converted_form_id: int,
    model: Optional[str] = Query(None, description="Optional model to scope the invalidation; omit to clear every model's entry for the form"),
):
    """
    Invalidate the cached task-1/task-2 results for a converted form.

    Tasks 1-2 are cached per (converted_form_id, model) so every analysis that
    shares the same form reuses the pair. After re-extracting the assessment
    (a prompt fix, a corpus rename, a re-conversion), call this to drop the
    stale pair so the next analysis re-computes tasks 1-2 from scratch and
    re-populates the cache.

    ``model`` scopes the delete to one model; omitting it clears every model's
    entry for the form (a single-form re-extraction must not leave another
    model's stale pair behind).
    """
    try:
        deleted = await asyncio.to_thread(
            database.delete_assessment_task_cache, converted_form_id, model
        )
        return {"converted_form_id": converted_form_id, "model": model, "deleted": deleted}
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(e),
        )


# Exception handlers setup happens automatically when app is defined
