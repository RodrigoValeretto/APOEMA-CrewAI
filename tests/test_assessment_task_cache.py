"""Tests for the assessment task cache (V13).

Tasks 1-2 depend only on the assessment (CAPES form), so analyses sharing a
converted form reuse the pair. The cache is keyed by (converted_form_id, model).
"""
import json

from api import database


class _Cursor:
    def __init__(self, row_factory=None):
        self.row_factory = row_factory
        self.statements = []
        self.rowcount = 0

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params):
        self.statements.append((sql, params))
        self.rowcount = 1

    def fetchone(self):
        # get_assessment_task_cache uses dict_row → return a dict; save (no
        # row_factory) returns a plain tuple.
        if self.row_factory is not None:
            return {"id": 1, "task_1_result": "r1", "task_2_result": "r2"}
        return (1,)


class _Conn:
    def __init__(self):
        self.cursor_obj = _Cursor()
        self.cursors = []

    def cursor(self, row_factory=None):
        # save uses conn.cursor() (no row_factory); get uses
        # conn.cursor(row_factory=dict_row). Respect the factory so fetchone
        # returns a dict only for the dict_row path.
        cur = _Cursor(row_factory=row_factory)
        self.cursors.append(cur)
        return cur

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def commit(self):
        return None


def test_save_upserts_by_converted_form_and_model(monkeypatch):
    conn = _Conn()
    monkeypatch.setattr(database, "get_connection", lambda: conn)
    monkeypatch.setattr(database, "datetime", type("D", (), {"now": lambda: "2026-01-01"}))

    database.save_assessment_task_cache(
        42, '{"area": "X"}', "# resumo", model="ollama"
    )

    # DELETE first, then INSERT (upsert).
    cur = conn.cursors[0]
    assert len(cur.statements) == 2
    delete_sql, delete_params = cur.statements[0]
    assert "DELETE FROM assessment_task_cache" in delete_sql
    assert delete_params == (42, "ollama")

    insert_sql, insert_params = cur.statements[1]
    assert "INSERT INTO assessment_task_cache" in insert_sql
    # (converted_form_id, model, task_1_result, task_2_result, created_at, updated_at)
    assert insert_params[0] == 42
    assert insert_params[1] == "ollama"
    assert insert_params[2] == '{"area": "X"}'
    assert insert_params[3] == "# resumo"


def test_get_queries_by_converted_form_and_model(monkeypatch):
    conn = _Conn()
    monkeypatch.setattr(database, "get_connection", lambda: conn)

    database.get_assessment_task_cache(42, "ollama")

    sql, params = conn.cursors[0].statements[0]
    assert "WHERE converted_form_id = %s AND model = %s" in sql
    assert params == (42, "ollama")


def test_get_null_model_matches_empty_string(monkeypatch):
    """model=None (model-agnostic) queries the '' row."""
    conn = _Conn()
    monkeypatch.setattr(database, "get_connection", lambda: conn)

    database.get_assessment_task_cache(42, None)

    sql, params = conn.cursors[0].statements[0]
    assert params == (42, "")


def test_delete_scoped_by_model(monkeypatch):
    conn = _Conn()
    monkeypatch.setattr(database, "get_connection", lambda: conn)

    database.delete_assessment_task_cache(42, "ollama")

    sql, params = conn.cursors[0].statements[0]
    assert "DELETE FROM assessment_task_cache" in sql
    assert "AND model = %s" in sql
    assert params == (42, "ollama")


def test_delete_without_model_clears_all(monkeypatch):
    """model=None deletes every model's entry for the form."""
    conn = _Conn()
    monkeypatch.setattr(database, "get_connection", lambda: conn)

    database.delete_assessment_task_cache(42, None)

    sql, params = conn.cursors[0].statements[0]
    assert "AND model = %s" not in sql
    assert params == (42,)


def test_task1_prompt_injects_corpus_metadata():
    """create_tasks substitutes {area_conhecimento}/{quadrienio} into task 1."""
    from apoema_agent import get_llm, create_agents, create_tasks
    from crewai_files import TextFile

    agents = create_agents(get_llm(model="gemini"))
    input_files = {"assessment_data": TextFile(source="input/cc_assessment_data.json")}

    tasks = create_tasks(
        "test",
        agents,
        input_files=input_files,
        corpus_name="Administração Pública e de Empresas, Ciências Contábeis e Turismo",
        quadrennium="2025-2028",
    )
    task1 = tasks[0]
    assert "Administração Pública e de Empresas" in task1.description
    assert "2025-2028" in task1.description
    # Placeholders fully substituted (no literal {area_conhecimento} left).
    assert "{area_conhecimento}" not in task1.description
    assert "{quadrienio}" not in task1.description


def test_task1_prompt_without_metadata_leaves_blank():
    """Without corpus metadata the placeholders resolve to empty (deduce path)."""
    from apoema_agent import get_llm, create_agents, create_tasks
    from crewai_files import TextFile

    agents = create_agents(get_llm(model="gemini"))
    input_files = {"assessment_data": TextFile(source="input/cc_assessment_data.json")}

    tasks = create_tasks("test", agents, input_files=input_files)
    task1 = tasks[0]
    assert "{area_conhecimento}" not in task1.description
    assert "{quadrienio}" not in task1.description
