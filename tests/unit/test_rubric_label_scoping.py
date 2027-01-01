"""Unit tests verifying judge_run_label CRUD methods scope queries by rubric_id."""

import os
import sys
import types
from contextlib import asynccontextmanager

import pytest
from sqlalchemy import Text, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.ext.compiler import compiles


@compiles(JSONB, "sqlite")
def _compile_jsonb_sqlite(type_, compiler, **kw):
    return "JSON"


def _ensure_sqlite_stubs() -> None:
    if "pgvector" not in sys.modules:
        pgv = types.ModuleType("pgvector")
        pgv_sqla = types.ModuleType("pgvector.sqlalchemy")

        class _DummyVector(Text):
            def __init__(self, *args, **kwargs):
                super().__init__()

        pgv_sqla.Vector = _DummyVector  # type: ignore[attr-defined]
        pgv.sqlalchemy = pgv_sqla  # type: ignore[attr-defined]
        sys.modules["pgvector"] = pgv
        sys.modules["pgvector.sqlalchemy"] = pgv_sqla

    for mod_name, attrs in [
        ("docent_core._env_util", {"ENV": os.environ, "get_deployment_id": lambda: None}),
        ("docent_core._env_util.env", {"ENV": os.environ, "get_deployment_id": lambda: None}),
        ("docent_core._server._broker.redis_client", {"enqueue_job": None}),
        ("docent_core.docent.services.job", {"JobService": lambda *a, **kw: None}),
        ("docent_core.docent.services.monoservice", {"MonoService": object}),
    ]:
        if mod_name not in sys.modules:
            mod = types.ModuleType(mod_name)
            for k, v in attrs.items():
                setattr(mod, k, v)
            sys.modules[mod_name] = mod


@pytest.mark.asyncio
async def test_judge_run_label_crud_scoped_by_rubric_id():
    _ensure_sqlite_stubs()
    import docent_core.docent.db.schemas.chat
    import docent_core.docent.db.schemas.refinement
    from docent_core._db_service.schemas.base import SQLABase
    from docent_core.docent.ai_tools.rubric.rubric import JudgeRunLabel
    from docent_core.docent.db.schemas.rubric import SQLAJudgeRunLabel
    from docent_core.docent.services.rubric import RubricService

    _ = docent_core.docent.db.schemas.chat
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(
            lambda c: SQLABase.metadata.create_all(c, tables=[SQLAJudgeRunLabel.__table__])
        )
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    @asynccontextmanager
    async def cm():
        async with session_factory() as s:
            yield s
            await s.commit()

    async with session_factory() as session:
        svc = RubricService(session=session, session_cm_factory=cm, service=None)  # type: ignore[arg-type]
        await svc.create_judge_run_label(
            JudgeRunLabel(
                id="lbl-a", agent_run_id="run-1", rubric_id="rubric-A", label={"ok": True}
            )
        )
        await session.commit()

        assert await svc.get_judge_run_label("rubric-B", "run-1") is None

        await svc.create_judge_run_label(
            JudgeRunLabel(
                id="lbl-b", agent_run_id="run-1", rubric_id="rubric-B", label={"sev": "high"}
            )
        )
        await session.commit()

        got_a = await svc.get_judge_run_label("rubric-A", "run-1")
        assert got_a is not None and got_a.rubric_id == "rubric-A"

        await svc.update_judge_run_label("rubric-A", "run-1", {"ok": False})
        await session.commit()
        rows = {
            r.rubric_id: r.label
            for r in (await session.execute(select(SQLAJudgeRunLabel))).scalars().all()
        }
        assert rows == {"rubric-A": {"ok": False}, "rubric-B": {"sev": "high"}}

        await svc.delete_judge_run_label("rubric-A", "run-1")
        await session.commit()
        remaining = {
            r.rubric_id for r in (await session.execute(select(SQLAJudgeRunLabel))).scalars().all()
        }
        assert remaining == {"rubric-B"}

    await engine.dispose()
