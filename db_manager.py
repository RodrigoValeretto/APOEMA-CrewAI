"""
Database manager wrapper for APOEMA
Provides a reusable interface for database operations shared between API and Dramatiq
"""
from typing import Dict, List, Optional, Any, Tuple
from datetime import datetime
from api.database import (
    create_analysis as db_create_analysis,
    get_analysis as db_get_analysis,
    get_all_analyses as db_get_all_analyses,
    update_analysis_status as db_update_analysis_status,
    claim_analysis_for_processing as db_claim_analysis_for_processing,
    save_analysis_result as db_save_analysis_result,
    get_analysis_results as db_get_analysis_results,
    get_assessment_task_cache as db_get_assessment_task_cache,
    save_assessment_task_cache as db_save_assessment_task_cache,
    delete_assessment_task_cache as db_delete_assessment_task_cache,
    delete_analysis as db_delete_analysis,
    create_analysis_file as db_create_analysis_file,
    get_analysis_file as db_get_analysis_file,
    delete_analysis_file as db_delete_analysis_file,
    get_analysis_files as db_get_analysis_files,
    count_completed_results as db_count_completed_results,
    count_processing_analyses as db_count_processing_analyses,
    count_older_pending_analyses as db_count_older_pending_analyses,
)
from api.exceptions import AnalysisNotFound, DatabaseError
from api.constants import AnalysisStatus
from config import get_config


class DatabaseManager:
    """Wrapper for database operations"""

    def create_analysis(
        self,
        analysis_type: str,
        status: str = AnalysisStatus.PENDING.value,
        model: Optional[str] = None,
    ) -> int:
        """
        Create a new analysis

        Args:
            analysis_type: Type of analysis (pdf, png_csv, basic)
            status: Initial status
            model: LLM model used for the analysis (stored for retry support)

        Returns:
            analysis_id
        """
        return db_create_analysis(analysis_type, status, model)

    def get_analysis(self, analysis_id: int) -> Dict[str, Any]:
        """Get analysis by ID"""
        return db_get_analysis(analysis_id)

    def get_all_analyses(
        self,
        skip: int = 0,
        limit: int = 10,
        analysis_type: Optional[str] = None,
        status: Optional[str] = None,
    ) -> Tuple[int, List[Dict[str, Any]]]:
        """Get paginated list of analyses"""
        return db_get_all_analyses(skip, limit, analysis_type, status)

    def update_status(self, analysis_id: int, status: str) -> None:
        """Update analysis status"""
        db_update_analysis_status(analysis_id, status)

    def claim_processing_slot(self, analysis_id: int, max_concurrent: Optional[int] = None) -> bool:
        """Atomically claim a processing slot (FIFO gate).

        `max_concurrent` defaults to ANALYSIS_CONCURRENCY (the gate's slot
        count). Callers that want to override it pass it explicitly.
        """
        if max_concurrent is None:
            max_concurrent = get_config().ANALYSIS_CONCURRENCY
        return db_claim_analysis_for_processing(analysis_id, max_concurrent)

    def save_result(
        self,
        analysis_id: int,
        task_name: str,
        result: str,
    ) -> int:
        """Save a task result"""
        return db_save_analysis_result(analysis_id, task_name, result)

    def get_results(
        self,
        analysis_id: int,
        task_name: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Get all results for an analysis"""
        return db_get_analysis_results(analysis_id, task_name)

    def delete_analysis(self, analysis_id: int) -> None:
        """Delete an analysis"""
        db_delete_analysis(analysis_id)

    def create_file_record(
        self,
        file_type: str,
        file_name: str,
        file_path: str,
        file_size: int,
        url: Optional[str] = None,
    ) -> int:
        """Create a file tracking record"""
        return db_create_analysis_file(
            file_type,
            file_name,
            file_path,
            file_size,
            url,
        )

    def get_file_record(self, file_id: int) -> Optional[Dict[str, Any]]:
        """Get file tracking record"""
        return db_get_analysis_file(file_id)

    def delete_file_record(self, file_id: int) -> None:
        """Delete file tracking record"""
        db_delete_analysis_file(file_id)

    def count_results(self, analysis_id: int) -> int:
        """Count number of results for an analysis"""
        return db_count_completed_results(analysis_id)


# Global instance
_db_manager: Optional[DatabaseManager] = None


def get_db_manager() -> DatabaseManager:
    """
    Get or create database manager instance (singleton pattern)

    Returns:
        DatabaseManager instance
    """
    global _db_manager
    if _db_manager is None:
        _db_manager = DatabaseManager()
    return _db_manager


# Convenience functions for direct usage
def create_analysis(
    analysis_type: str,
    status: str = AnalysisStatus.PENDING.value,
) -> int:
    """Create a new analysis"""
    return get_db_manager().create_analysis(analysis_type, status)


def get_analysis(analysis_id: int) -> Dict[str, Any]:
    """Get analysis by ID"""
    return get_db_manager().get_analysis(analysis_id)


def update_analysis_status(analysis_id: int, status: str) -> None:
    """Update analysis status"""
    get_db_manager().update_status(analysis_id, status)


def claim_analysis_processing_slot(analysis_id: int, max_concurrent: Optional[int] = None) -> bool:
    """Atomically claim a processing slot (FIFO gate).

    `max_concurrent` defaults to ANALYSIS_CONCURRENCY.
    """
    return get_db_manager().claim_processing_slot(analysis_id, max_concurrent)


def save_analysis_result(analysis_id: int, task_name: str, result: str) -> int:
    """Save a task result"""
    return get_db_manager().save_result(analysis_id, task_name, result)


def get_analysis_results(
    analysis_id: int,
    task_name: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Get all results for an analysis"""
    return get_db_manager().get_results(analysis_id, task_name)


def get_assessment_task_cache(
    converted_form_id: int, model: Optional[str] = None
) -> Optional[Dict[str, Any]]:
    """Return the cached task-1/task-2 results for a converted form (or None)."""
    return db_get_assessment_task_cache(converted_form_id, model)


def save_assessment_task_cache(
    converted_form_id: int,
    task_1_result: str,
    task_2_result: str,
    model: Optional[str] = None,
) -> int:
    """Upsert the cached task-1/task-2 results for a converted form."""
    return db_save_assessment_task_cache(converted_form_id, task_1_result, task_2_result, model)


def delete_assessment_task_cache(
    converted_form_id: int, model: Optional[str] = None
) -> int:
    """Delete the cached task-1/task-2 pair for a converted form (and model)."""
    return db_delete_assessment_task_cache(converted_form_id, model)


def get_analysis_files(analysis_id: int) -> List[Dict[str, Any]]:
    """Get all file records (with paths) mapped to an analysis"""
    return db_get_analysis_files(analysis_id)


def delete_analysis(analysis_id: int) -> None:
    """Delete an analysis"""
    get_db_manager().delete_analysis(analysis_id)


def count_processing_analyses(exclude_analysis_id: Optional[int] = None) -> int:
    """Count analyses currently being processed"""
    return db_count_processing_analyses(exclude_analysis_id)


def count_older_pending_analyses(analysis_id: int) -> int:
    """Count analyses older (lower ID) that are still pending or processing"""
    return db_count_older_pending_analyses(analysis_id)
