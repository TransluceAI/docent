"""Unit tests verifying assign_centroids preserves centroid_id when centroid texts collide."""

import os
import sys
import types
from contextlib import asynccontextmanager
from unittest.mock import patch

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
async def test_assign_centroids_handles_duplicate_centroid_text_and_retry():
    _ensure_sqlite_stubs()
    import docent_core.docent.db.schemas.chat
    import docent_core.docent.db.schemas.refinement
    from docent_core._db_service.schemas.base import SQLABase
    from docent_core.docent.ai_tools.rubric.rubric import ResultType
    from docent_core.docent.db.schemas.rubric import (
        SQLAJudgeResult,
        SQLAJudgeResultCentroid,
        SQLARubric,
        SQLARubricCentroid,
    )
    from docent_core.docent.services.rubric import RubricService

    _ = docent_core.docent.db.schemas.chat
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(
            lambda c: SQLABase.metadata.create_all(
                c,
                tables=[
                    SQLARubric.__table__,
                    SQLAJudgeResult.__table__,
                    SQLARubricCentroid.__table__,
                    SQLAJudgeResultCentroid.__table__,
                ],
            )
        )
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    @asynccontextmanager
    async def cm():
        async with session_factory() as s:
            yield s
            await s.commit()

    calls = 0

    async def fake_assign(backend, items, clusters, assignment_callback=None):
        nonlocal calls
        calls += 1
        out = []
        for idx, _ in enumerate(zip(items, clusters)):
            res = (True, f"matched {idx}")
            out.append(res)
            if assignment_callback:
                await assignment_callback(idx, res)
        return out

    async with session_factory() as session:
        sq_rubric = SQLARubric(
            id="rub-1",
            version=1,
            collection_id="col-1",
            rubric_text="r",
            judge_model={"provider": "openai", "model_name": "gpt-4o", "reasoning_effort": None},
            output_schema={},
        )
        session.add_all(
            [
                sq_rubric,
                SQLAJudgeResult(
                    id="jr-direct",
                    agent_run_id="run-1",
                    rubric_id="rub-1",
                    rubric_version=1,
                    output={},
                    result_type=ResultType.DIRECT_RESULT,
                ),
                SQLAJudgeResult(
                    id="jr-near",
                    agent_run_id="run-2",
                    rubric_id="rub-1",
                    rubric_version=1,
                    output={},
                    result_type=ResultType.NEAR_MISS,
                ),
                SQLARubricCentroid(
                    id="c-direct-1",
                    collection_id="col-1",
                    rubric_id="rub-1",
                    rubric_version=1,
                    centroid="Same text",
                    result_type=ResultType.DIRECT_RESULT,
                ),
                SQLARubricCentroid(
                    id="c-near-1",
                    collection_id="col-1",
                    rubric_id="rub-1",
                    rubric_version=1,
                    centroid="Same text",
                    result_type=ResultType.NEAR_MISS,
                ),
            ]
        )
        await session.commit()
        svc = RubricService(session=session, session_cm_factory=cm, service=None)  # type: ignore[arg-type]
        with patch(
            "docent_core.docent.services.rubric.assign_with_backend", side_effect=fake_assign
        ):
            await svc.assign_centroids(sq_rubric)
            await svc.assign_centroids(sq_rubric)

        mapping = sorted(
            (r.judge_result_id, r.centroid_id)
            for r in (await session.execute(select(SQLAJudgeResultCentroid))).scalars().all()
        )
        assert mapping == [("jr-direct", "c-direct-1"), ("jr-near", "c-near-1")]
        assert calls == 1

    await engine.dispose()
