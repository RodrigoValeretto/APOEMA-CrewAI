"""
Dramatiq tasks for async processing of APOEMA analysis

The workflow:
1. API creates 'analysis' record and sends Dramatiq task with analysis_id
2. Task receives analysis_id and creates callback function
3. Task runs CrewAI flow with callback
4. Each task completion in flow triggers callback → saves result to DB
5. Task updates final status to 'completed' or 'failed'
"""
import os
import dramatiq
from datetime import datetime
import traceback
import logging

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

# Configure RabbitMQ broker BEFORE defining actors
# This must happen before @dramatiq.actor decorators are processed
from dramatiq_broker import broker  # noqa: F401  (registers the broker on dramatiq)

# Now import the modules that use dramatiq
from apoema_flow import run_apoema_flow
from apoema_agent import run_apoema_pipeline
from retry_utils import is_transient_error
from db_manager import (
    update_analysis_status,
    save_analysis_result,
    count_processing_analyses,
    count_older_pending_analyses,
    claim_analysis_processing_slot,
    get_analysis,
)
from api import database
from api.constants import DocumentKind
from api.exceptions import AnalysisNotFound
from config import get_config


def _gate_recheck_delay_ms(analysis_id: int) -> int:
    """Backoff (ms) for a gate requeue, growing with the analysis's queue position.

    The old flat 2s delay made every non-head pending analysis re-check the
    gate every 2s: with ~700 pending analyses that was a ~350 msg/s requeue
    storm (RabbitMQ churn + --verbose log spam) that OOM-killed the worker.
    Scaling the delay with the analysis's position (base * (position + 1),
    capped) keeps the head of the queue responsive while spreading the tail's
    polling out over minutes.
    """
    cfg = get_config()
    base = cfg.GATE_RECHECK_BASE_DELAY_MS
    cap = cfg.GATE_RECHECK_MAX_DELAY_MS
    try:
        position = count_older_pending_analyses(analysis_id)
    except Exception:
        position = 0
    return min(base * (position + 1), cap)


def _requeue_through_gate(
    analysis_id: int,
    assessment_file: str,
    pdf_file,
    png_file,
    csv_file,
    output_prefix,
    model,
    important_programs,
    reason: str,
    knowledge_files: list = None,
) -> dict:
    """Re-queue an analysis through the sequential-processing gate."""
    logger.info(f"[Analysis {analysis_id}] Gate busy ({reason}). Requeuing through the gate...")
    enqueue_analysis_for_sequential_processing.send_with_options(
        kwargs={
            "analysis_id": analysis_id,
            "assessment_file": assessment_file,
            "pdf_file": pdf_file,
            "png_file": png_file,
            "csv_file": csv_file,
            "output_prefix": output_prefix,
            "model": model,
            "important_programs": important_programs,
            "knowledge_files": knowledge_files,
        },
        delay=_gate_recheck_delay_ms(analysis_id),
    )
    return {
        "analysis_id": analysis_id,
        "status": "queued",
        "message": f"Gate busy ({reason}); requeued",
    }


@dramatiq.actor(
    max_retries=10,  # Increased retries for queue management (10 retries with backoff = good time buffer)
    time_limit=30000,  # 30 seconds timeout for the queueing logic
    min_backoff=2000,   # 2 seconds initial backoff
    max_backoff=30000,  # 30 seconds max backoff
    priority=10,        # Higher priority for queue management
)
def enqueue_analysis_for_sequential_processing(
    analysis_id: int,
    assessment_file: str,
    pdf_file: str = None,
    png_file: str = None,
    csv_file: str = None,
    output_prefix: str = None,
    model: str = "ollama",
    important_programs: list = None,
    knowledge_files: list = None,
) -> dict:
    """
    Intermediate task that manages sequential processing of analyses.

    This task ensures only ONE analysis is processing at a time:
    1. Checks if any OTHER analysis is currently processing
    2. If not → marks this analysis as processing and calls run_analysis_flow_with_tracking
    3. If yes → requeues itself with a delay (exponential backoff)

    This prevents multiple analyses from running concurrently by using database state
    as a coordination point, without modifying the database schema.

    Args:
        analysis_id: ID of analysis (created by API)
        assessment_file: Path to assessment JSON file
        pdf_file: Path to PDF report file (optional)
        png_file: Path to PNG image file (optional)
        csv_file: Path to CSV data file (optional)
        output_prefix: Prefix for output files
        model: Model to use (gemini, ollama)
        important_programs: Programs marked as important by the user (Sigla
            values from the plot CSV)

    Returns:
        Dictionary with queue status or result of actual processing
    """
    try:
        logger.info(f"[Analysis {analysis_id}] Checking sequential processing queue (FIFO)...")

        # Check 1: If any OTHER analysis is currently processing
        processing_count = count_processing_analyses(exclude_analysis_id=analysis_id)

        # Check 2: FIFO ordering - if there are older (lower ID) analyses still pending/queued
        older_pending_count = count_older_pending_analyses(analysis_id)

        if processing_count >= max(1, get_config().ANALYSIS_CONCURRENCY) or older_pending_count > 0:
            # Either another analysis is processing OR there are older analyses waiting
            # Requeue this one with delay
            reason = ""
            if processing_count > 0:
                reason = f"{processing_count} analysis(es) currently processing"
            if older_pending_count > 0:
                if reason:
                    reason += f" and {older_pending_count} older analysis(es) pending"
                else:
                    reason = f"{older_pending_count} older analysis(es) pending (FIFO)"

            logger.info(
                f"[Analysis {analysis_id}] {reason}. "
                f"Requeuing with exponential backoff..."
            )
            # Requeue by calling itself again - Dramatiq will apply backoff
            enqueue_analysis_for_sequential_processing.send_with_options(
                kwargs={
                    "analysis_id": analysis_id,
                    "assessment_file": assessment_file,
                    "pdf_file": pdf_file,
                    "png_file": png_file,
                    "csv_file": csv_file,
                    "output_prefix": output_prefix,
                    "model": model,
                    "important_programs": important_programs,
                    "knowledge_files": knowledge_files,
                },
                delay=_gate_recheck_delay_ms(analysis_id),
            )
            return {
                "analysis_id": analysis_id,
                "status": "queued",
                "message": f"Queued for processing. {reason}",
            }

        # No other analysis processing, proceed with actual processing
        logger.info(f"[Analysis {analysis_id}] Queue is clear, starting processing...")
        result = run_analysis_flow_with_tracking.send(
            analysis_id=analysis_id,
            assessment_file=assessment_file,
            pdf_file=pdf_file,
            png_file=png_file,
            csv_file=csv_file,
            output_prefix=output_prefix,
            model=model,
            important_programs=important_programs,
            knowledge_files=knowledge_files,
        )

        return {
            "analysis_id": analysis_id,
            "status": "processing",
            "message": "Analysis started processing",
        }

    except Exception as e:
        logger.error(f"[Analysis {analysis_id}] ✗ Queue management failed: {str(e)}")
        logger.error(f"[Analysis {analysis_id}] Traceback:\n{traceback.format_exc()}")
        # Still try to process - don't let queueing fail the analysis
        logger.info(f"[Analysis {analysis_id}] Attempting direct processing despite queueing error...")
        result = run_analysis_flow_with_tracking.send(
            analysis_id=analysis_id,
            assessment_file=assessment_file,
            pdf_file=pdf_file,
            png_file=png_file,
            csv_file=csv_file,
            output_prefix=output_prefix,
            model=model,
            important_programs=important_programs,
            knowledge_files=knowledge_files,
        )
        return {
            "analysis_id": analysis_id,
            "status": "processing",
            "message": "Analysis started processing (after queueing error)",
        }


@dramatiq.actor(
    max_retries=2,
    time_limit=7200000,  # 120 minutes (covers full 5-task flow even on a loaded/slow host)
    min_backoff=1000,   # 1 second
    max_backoff=30000,  # 30 seconds
    priority=0,         # Normal priority
)
def run_analysis_flow_with_tracking(
    analysis_id: int,
    assessment_file: str,
    pdf_file: str = None,
    png_file: str = None,
    csv_file: str = None,
    output_prefix: str = None,
    model: str = "ollama",
    important_programs: list = None,
    knowledge_files: list = None,
) -> dict:
    """
    Async task to run APOEMA Flow analysis with database tracking.

    This task:
    1. Receives analysis_id (already created in DB via API)
    2. Updates status to 'processing'
    3. Creates callback that saves results to DB
    4. Runs the CrewAI flow with callback
    5. Each task completion triggers callback → INSERT analysis_results
    6. Updates final status to 'completed' or 'failed'

    Args:
        analysis_id: ID of analysis (created by API)
        assessment_file: Path to assessment JSON file
        pdf_file: Path to PDF report file (optional)
        png_file: Path to PNG image file (optional)
        csv_file: Path to CSV data file (optional)
        output_prefix: Prefix for output files
        model: Model to use (gemini, ollama)
        important_programs: Programs marked as important by the user (Sigla
            values from the plot CSV)

    Returns:
        Dictionary with analysis info
    """
    try:
        logger.info(f"[Analysis {analysis_id}] Starting APOEMA Flow analysis with model={model}")

        # Guard against a deleted row: reprocessing a report deletes its
        # analyses while their queue messages are still in flight. Requeueing a
        # message whose analysis no longer exists would loop forever (the claim
        # below finds no row and _requeue_through_gate re-enqueues it), so drop
        # the message instead of running a flow whose results have nowhere to
        # go (and whose slot no longer exists to block the gate).
        try:
            row = get_analysis(analysis_id)
        except AnalysisNotFound:
            logger.info(
                f"[Analysis {analysis_id}] Row deleted (reprocess?); dropping message"
            )
            return {
                "analysis_id": analysis_id,
                "status": "dropped",
                "message": "Analysis row no longer exists; message dropped",
            }

        # Idempotency guard: drop duplicate messages for an analysis that is
        # already running, finished, or cancelled. Without this, a second
        # message for the same analysis finds the claim's CAS false once
        # completed/cancelled and _requeue_through_gate re-enqueues it forever
        # (a tight requeue loop). It also stops a re-delivered orphan message
        # from resurrecting a zombie back to 'processing' (the resurrection
        # trap) — the zombie watchdog/repair owns that recovery, not a stale
        # message. 'failed' is deliberately allowed through: that is the normal
        # actor-retry path (a transient failure re-runs from checkpoint).
        if row["status"] in ("processing", "completed", "cancelled"):
            logger.info(
                f"[Analysis {analysis_id}] Already %s; dropping duplicate message",
                row["status"],
            )
            return {
                "analysis_id": analysis_id,
                "status": "dropped",
                "message": f"Analysis already {row['status']}; duplicate message dropped",
            }

        # Atomically claim the single-processing slot. Actor-level retries
        # bypass the enqueue actor's FIFO check, so the claim here (advisory
        # lock + compare-and-swap) is the authoritative gate: if another
        # analysis is processing, requeue through the gate instead of running
        # concurrently.
        if not claim_analysis_processing_slot(analysis_id):
            return _requeue_through_gate(
                analysis_id,
                assessment_file,
                pdf_file,
                png_file,
                csv_file,
                output_prefix,
                model,
                important_programs,
                "another analysis holds the processing slot",
                knowledge_files=knowledge_files,
            )

        logger.info(f"[Analysis {analysis_id}] Status updated to 'processing'")

        # Resolve the assessment-task-cache key + deterministic task-1 metadata
        # from the corpus the analysis was created from. This lives here (not in
        # the enqueue path) because `row` is the single authoritative record:
        # every call site that spawns this actor (API, retry, report ingest)
        # already stores corpus_id on the analysis row, so resolving here means
        # there is exactly ONE place to keep in sync.
        converted_form_id = None
        corpus_name = None
        quadrennium = None
        corpus_id = row.get("corpus_id")
        if corpus_id:
            try:
                corpus = database.get_corpus(corpus_id)
                corpus_name = corpus.get("name")
                quadrennium = corpus.get("quadrennium")
                forms = database.get_completed_documents_by_kinds(
                    corpus_id, [DocumentKind.FORM.value]
                )
                if forms:
                    converted_form_id = forms[-1].get("converted_file_id")
            except Exception as e:
                logger.warning(
                    "[Analysis %s] Could not resolve corpus metadata (cache+area "
                    "propagation disabled): %s",
                    analysis_id,
                    e,
                )

        # Create callback that saves results to database
        def on_task_complete(task_name: str, result: str):
            """Callback called when each task completes"""
            try:
                save_analysis_result(
                    analysis_id=analysis_id,
                    task_name=task_name,
                    result=result,
                )
                logger.info(f"[Analysis {analysis_id}] ✓ Saved result for task: {task_name}")
            except Exception as e:
                logger.error(f"[Analysis {analysis_id}] ✗ Failed to save result for {task_name}: {str(e)}")

        # Run the APOEMA Flow with callback
        # Note: run_apoema_flow is synchronous - Dramatiq workers already handle async execution
        logger.info(f"[Analysis {analysis_id}] Running CrewAI flow (max 15 minutes timeout)")
        analysis_result = run_apoema_flow(
            assessment_file=assessment_file,
            pdf_path=pdf_file,
            output_prefix=output_prefix,
            png_path=png_file,
            csv_path=csv_file,
            model=model,
            important_programs=important_programs,
            analysis_id=analysis_id,
            on_task_complete=on_task_complete,
            knowledge_files=knowledge_files,
            converted_form_id=converted_form_id,
            corpus_name=corpus_name,
            quadrennium=quadrennium,
        )
        logger.info(f"[Analysis {analysis_id}] CrewAI flow completed successfully")

        # Update analysis status to completed
        update_analysis_status(analysis_id, "completed")
        logger.info(f"[Analysis {analysis_id}] Analysis marked as completed")

        return {
            "analysis_id": analysis_id,
            "status": "completed",
            "message": "APOEMA Flow analysis completed successfully",
        }

    except Exception as e:
        logger.error(f"[Analysis {analysis_id}] ✗ Analysis failed with error: {str(e)}")
        logger.error(f"[Analysis {analysis_id}] Traceback:\n{traceback.format_exc()}")
        # Update analysis status to failed
        update_analysis_status(analysis_id, "failed")
        save_analysis_result(
            analysis_id,
            "run_analysis_flow_error",
            f"Error: {str(e)}\n\n{traceback.format_exc()}",
        )
        # Only transient failures warrant an actor-level retry (which re-runs
        # the whole flow). Non-transient ones (e.g. daily-quota 429) would just
        # fail again identically — return so Dramatiq does not waste retries.
        if is_transient_error(e):
            raise e
        return {
            "analysis_id": analysis_id,
            "status": "failed",
            "message": f"APOEMA Flow analysis failed (non-transient): {str(e)[:200]}",
        }


@dramatiq.actor(
    max_retries=2,
    time_limit=7200000,  # 120 minutes (covers full 5-task flow even on a loaded/slow host)
    min_backoff=1000,   # 1 second
    max_backoff=30000,  # 30 seconds
    priority=0,         # Normal priority
)
def run_analysis_crew_with_tracking(
    analysis_id: int,
    assessment_file: str,
    pdf_file: str = None,
    output_prefix: str = None,
    png_file: str = None,
    csv_file: str = None,
    model: str = "gemini",
) -> dict:
    """
    Async task to run APOEMA Crew (traditional) analysis with database tracking.

    Args:
        analysis_id: ID of analysis (created by API)
        assessment_file: Path to assessment JSON file
        pdf_file: Path to PDF report file (optional)
        output_prefix: Prefix for output files
        png_file: Path to PNG image file (optional)
        csv_file: Path to CSV data file (optional)
        model: Model to use (gemini, ollama)

    Returns:
        Dictionary with analysis info
    """
    try:
        logger.info(f"[Analysis {analysis_id}] Starting APOEMA Crew analysis with model={model}")

        # Atomically claim the single-processing slot (same gate as the Flow
        # actor): actor-level retries bypass the enqueue actor's FIFO check,
        # so the claim is the authoritative gate against concurrent runs.
        if not claim_analysis_processing_slot(analysis_id):
            return _requeue_through_gate(
                analysis_id,
                assessment_file,
                pdf_file,
                png_file,
                csv_file,
                output_prefix,
                model,
                None,
                "another analysis holds the processing slot",
            )

        logger.info(f"[Analysis {analysis_id}] Status updated to 'processing'")

        # Create callback that saves results to database
        def on_task_complete(task_name: str, result: str):
            """Callback called when each task completes"""
            try:
                save_analysis_result(
                    analysis_id=analysis_id,
                    task_name=task_name,
                    result=result,
                )
                logger.info(f"[Analysis {analysis_id}] ✓ Saved result for task: {task_name}")
            except Exception as e:
                logger.error(f"[Analysis {analysis_id}] ✗ Failed to save result for {task_name}: {str(e)}")

        # Run the APOEMA Crew (traditional)
        logger.info(f"[Analysis {analysis_id}] Running CrewAI crew (max 15 minutes timeout)")
        crew_result = run_apoema_pipeline(
            assessment_file=assessment_file,
            pdf_path=pdf_file,
            output_prefix=output_prefix,
            png_path=png_file,
            csv_path=csv_file,
            model=model,
        )
        logger.info(f"[Analysis {analysis_id}] CrewAI crew completed successfully")

        # Save final result
        save_analysis_result(
            analysis_id,
            "crew_completion",
            str(crew_result),
        )
        logger.info(f"[Analysis {analysis_id}] Final result saved")

        # Update analysis status to completed
        update_analysis_status(analysis_id, "completed")
        logger.info(f"[Analysis {analysis_id}] Analysis marked as completed")

        return {
            "analysis_id": analysis_id,
            "status": "completed",
            "message": "APOEMA Crew analysis completed successfully",
        }

    except Exception as e:
        logger.error(f"[Analysis {analysis_id}] ✗ Analysis failed with error: {str(e)}")
        logger.error(f"[Analysis {analysis_id}] Traceback:\n{traceback.format_exc()}")
        # Update analysis status to failed
        update_analysis_status(analysis_id, "failed")
        save_analysis_result(
            analysis_id,
            "run_analysis_crew_error",
            f"Error: {str(e)}\n\n{traceback.format_exc()}",
        )
        # Only transient failures warrant an actor-level retry (see the Flow actor).
        if is_transient_error(e):
            raise e
        return {
            "analysis_id": analysis_id,
            "status": "failed",
            "message": f"APOEMA Crew analysis failed (non-transient): {str(e)[:200]}",
        }


@dramatiq.actor(
    max_retries=1,
    time_limit=7_200_000,  # 120 minutes: many reports, each with dozens of charts
    min_backoff=10_000,
    max_backoff=60_000,
    priority=5,  # queue-management priority, above the analysis run actors
)
def ingest_report_batch(
    reports: list,
    model: str = "ollama",
    important_programs: list = None,
) -> dict:
    """Ingest a list of APOEMA reports, one at a time.

    Each report is consumed by ``report_service.ingest_report``, which fetches
    the report's charts and enqueues one ``png_csv`` analysis per chart (through
    the existing sequential-processing gate). The reports are processed
    serially in list order; a report that fails to resolve (e.g. its area has no
    ingested ficha) is recorded and skipped without aborting the rest.

    Returns:
        A per-report summary: {report_id: {status, created, skipped, failed}}
    """
    from api.report_service import ingest_report

    results = {}
    for report_id in reports:
        try:
            logger.info(f"[Reports] Ingesting report {report_id} ...")
            resp = ingest_report(report_id, model, important_programs)
            results[report_id] = {
                "status": "ok",
                "created": resp.created,
                "skipped": resp.skipped,
                "failed": resp.failed,
            }
            logger.info(
                f"[Reports] {report_id} done: created={resp.created} "
                f"skipped={resp.skipped} failed={resp.failed}"
            )
        except Exception as e:
            logger.error(f"[Reports] {report_id} failed: {e}")
            results[report_id] = {"status": "error", "message": str(e)[:500]}

    return {"results": results}


@dramatiq.actor(
    max_retries=1,
    time_limit=7_200_000,  # 120 minutes: many reports, each with dozens of charts
    min_backoff=10_000,
    max_backoff=60_000,
    priority=5,  # queue-management priority, above the analysis run actors
)
def reprocess_report_batch(
    reports: list,
    model: str = "ollama",
    important_programs: list = None,
    partial: bool = False,
) -> dict:
    """Reprocess a list of APOEMA reports, one at a time.

    Each report is deleted and re-ingested by
    ``report_service.reprocess_report`` (which drops the report's analyses +
    checkpoints + per-chart assets, then re-runs the ingest). With
    ``partial=True``, only the NON-completed analyses are deleted and recreated
    (completed charts stay). The reports are processed serially in list order;
    a report that fails is recorded and skipped without aborting the rest.
    """
    from api.report_service import reprocess_report

    results = {}
    for report_id in reports:
        try:
            logger.info(
                f"[Reports] Reprocessing report {report_id} (partial={partial}) ..."
            )
            resp = reprocess_report(
                report_id, model, important_programs, partial=partial
            )
            results[report_id] = {
                "status": "ok",
                "created": resp.created,
                "skipped": resp.skipped,
                "failed": resp.failed,
            }
            logger.info(
                f"[Reports] {report_id} reprocessed (partial={partial}): "
                f"created={resp.created} skipped={resp.skipped} failed={resp.failed}"
            )
        except Exception as e:
            logger.error(f"[Reports] {report_id} reprocess failed: {e}")
            results[report_id] = {"status": "error", "message": str(e)[:500]}

    return {"results": results}
