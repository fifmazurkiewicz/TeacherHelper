from __future__ import annotations

import json

from fastapi import APIRouter

from teacher_helper.adapters.http.deps import ApprovedUser, DbSession
from teacher_helper.adapters.http.schemas import AnalyzeIntentRequest
from teacher_helper.infrastructure.db.llm_usage import billed_completion
from teacher_helper.infrastructure.factories import build_llm_client
from teacher_helper.use_cases.chat_orchestrator import orchestrator_system_prompt, parse_orchestration_json

router = APIRouter(prefix="/v1/intent", tags=["intent"])
_llm = build_llm_client()


@router.post("/analyze")
async def analyze_intent(session: DbSession, user: ApprovedUser, body: AnalyzeIntentRequest) -> dict:
    """Lekki endpoint diagnostyczny — ten sam kontrakt JSON co orchestrator."""
    user_text = body.message.strip()
    sys_prompt = orchestrator_system_prompt()
    comp = await billed_completion(
        session, _llm,
        user_id=user.id,
        call_kind="intent_analyze",
        module_name=None,
        system_text=sys_prompt,
        user_text=user_text,
    )
    await session.commit()
    plan = parse_orchestration_json(comp.text)
    return {
        "summary": plan["assistant_reply"],
        "suggested_modules": plan["run_modules"],
        "needs_clarification": plan["needs_clarification"],
        "raw_json": json.dumps(plan, ensure_ascii=False),
    }
