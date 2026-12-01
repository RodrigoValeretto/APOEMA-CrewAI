-- V13: assessment task cache — reuse the task-1/task-2 results of an assessment
-- across every analysis that shares the same converted form (corpus). Tasks 1-2
-- depend only on the assessment (the CAPES form), not on the PNG/CSV chart, so
-- a report of ~50 charts would otherwise re-run them 50 times.
--
-- Keyed by (converted_form_id, model): the form's analysis_files.id + the LLM
-- model that produced the pair. Two models can extract different structures
-- from the same form, so a single-form key would silently serve one model's
-- extraction to the other. model IS NULL means "model-agnostic" (the input is
-- deterministic once the prompt carries the corpus name/quadrennium).
CREATE TABLE IF NOT EXISTS assessment_task_cache (
    id SERIAL PRIMARY KEY,
    converted_form_id INTEGER NOT NULL
        REFERENCES analysis_files(id) ON DELETE CASCADE,
    model VARCHAR(50) NOT NULL DEFAULT '',
    task_1_result TEXT NOT NULL,
    task_2_result TEXT NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (converted_form_id, model)
);

CREATE INDEX IF NOT EXISTS idx_assessment_task_cache_converted_form_id
    ON assessment_task_cache(converted_form_id);
