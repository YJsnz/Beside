"""Health endpoints for the SYS-01 service."""

from __future__ import annotations

import asyncio
import os
from contextlib import asynccontextmanager, suppress

import psycopg
from fastapi import FastAPI
from fastapi.responses import JSONResponse

from .ai.reader_qa.routes import router as reader_answer_router
from .ai.followup.simulation_routes import router as simulation_router
from .community.share_routes import router as community_share_router
from .community.replay_routes import router as community_replay_router
from .community.teacher_routes import router as community_teacher_router
from .community.draft_routes import router as community_draft_router
from .community.publication_routes import router as community_publication_router
from .community.memory_routes import router as community_memory_router
from .ai.parent_assistant.routes import router as parent_assistant_router
from .ai.recommendations.routes import router as recommendations_router
from .ai.reader_qa.zipvoice_warmup import prewarm_zipvoice_phrases, warmup_zipvoice

from .auth.routes import router as auth_router
from .classrooms.routes import router as classrooms_router
from .dashboard.routes import router as dashboard_router
from .assignments.routes import router as assignments_router
from .catalog.asset_routes import router as asset_router
from .catalog.book_tag_routes import router as book_tags_router
from .catalog.manifest_routes import router as manifest_router
from .devices.profile_routes import router as device_profiles_router
from .devices.unbinding_routes import router as device_unbinding_router
from .devices.wipe_routes import router as device_wipe_router
from .families.routes import router as families_router
from .family_interaction.routes import router as family_interaction_router
from .family_interaction.encouragement_routes import router as encouragement_router
from .family_interaction.task_practice_routes import router as task_practice_router
from .family_interaction.practice_media_routes import router as practice_media_router
from .family_interaction.practice_reply_routes import router as practice_reply_router
from .family_interaction.voice_share_routes import router as voice_share_router
from .family_interaction.daily_limit_routes import router as daily_limit_router
from .family_interaction.unread_routes import router as unread_router
from .families.invitation_routes import router as companion_router
from .pairing.routes import router as pairing_router
from .plans.delivery_routes import router as delivery_router
from .plans.routes import router as plans_router
from .questions.routes import router as questions_router
from .questions.answer_routes import router as answer_drafts_router
from .discussions.routes import router as discussions_router
from .reading.routes import router as reading_router
from .safety_learning.routes import router as safety_learning_router
from .narrator.routes import router as narrator_router
from .catalog.private_pack_routes import router as private_pack_router
from .catalog.public_review_routes import router as public_review_router
from .catalog.class_review_routes import router as class_review_router
from .sync.routes import router as sync_router
from .sync.inbox_routes import router as inbox_router

@asynccontextmanager
async def lifespan(app):
    await warmup_zipvoice()
    prewarm = asyncio.create_task(prewarm_zipvoice_phrases())
    try:
        yield
    finally:
        prewarm.cancel()
        with suppress(asyncio.CancelledError):
            await prewarm


app = FastAPI(title="SYS-01", lifespan=lifespan)
app.include_router(reader_answer_router)
app.include_router(simulation_router)
app.include_router(community_share_router)
app.include_router(community_replay_router)
app.include_router(community_teacher_router)
app.include_router(community_draft_router)
app.include_router(community_publication_router)
app.include_router(community_memory_router)
app.include_router(parent_assistant_router)
app.include_router(recommendations_router)
app.include_router(auth_router)
app.include_router(classrooms_router)
app.include_router(dashboard_router)
app.include_router(assignments_router)
app.include_router(asset_router)
app.include_router(book_tags_router)
app.include_router(private_pack_router)
app.include_router(public_review_router)
app.include_router(class_review_router)
app.include_router(manifest_router)
app.include_router(device_profiles_router)
app.include_router(device_unbinding_router)
app.include_router(device_wipe_router)
app.include_router(families_router)
app.include_router(family_interaction_router)
app.include_router(encouragement_router)
app.include_router(task_practice_router)
app.include_router(practice_media_router)
app.include_router(practice_reply_router)
app.include_router(voice_share_router)
app.include_router(daily_limit_router)
app.include_router(unread_router)
app.include_router(companion_router)
app.include_router(pairing_router)
app.include_router(plans_router)
app.include_router(delivery_router)
app.include_router(questions_router)
app.include_router(answer_drafts_router)
app.include_router(discussions_router)
app.include_router(reading_router)
app.include_router(safety_learning_router)
app.include_router(narrator_router)
app.include_router(sync_router)
app.include_router(inbox_router)

DB_CONNECT_TIMEOUT_SECONDS = 2


def database_is_ready() -> bool:
    """Return True only when PostgreSQL successfully answers SELECT 1."""
    database_url = os.environ.get("DATABASE_URL")
    if not database_url or not database_url.strip():
        return False

    connection = None
    try:
        connection = psycopg.connect(
            database_url,
            connect_timeout=DB_CONNECT_TIMEOUT_SECONDS,
        )
        cursor = connection.cursor()
        cursor.execute("SELECT 1")
    except Exception:
        # Keep driver errors and connection details out of responses and logs.
        return False
    finally:
        if connection is not None:
            try:
                connection.close()
            except Exception:
                pass
    return True


@app.get("/health/live")
def health_live() -> dict[str, str]:
    """Report process liveness without touching the database."""
    return {"status": "ok"}


@app.get("/health/ready")
def health_ready() -> JSONResponse:
    """Report readiness based on a live PostgreSQL query."""
    if database_is_ready():
        return JSONResponse(status_code=200, content={"status": "ready"})
    return JSONResponse(status_code=503, content={"status": "unavailable"})
