from fastapi import APIRouter, Depends, HTTPException, Request
from datetime import datetime, timezone
import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from db.session import get_session
from models import PartnerApplicationCreate
from rate_limiter import limiter
from repositories.partner_applications import PartnerApplicationsRepository
from services.field_registry import register_fields, register_module_events, register_module_config

router = APIRouter()

register_module_config("partners", "partner_applications", "application_id", "Admin")
register_module_events("partners", "partner_application", ["created"])
register_fields("partners", "partner_application", [
    {"name": "company_name", "type": "string", "label": "Company Name", "description": "Applicant's company name"},
    {"name": "contact_name", "type": "string", "label": "Contact Name", "description": "Primary contact person"},
    {"name": "email", "type": "string", "label": "Email", "description": "Contact email address"},
    {"name": "status", "type": "string", "label": "Status", "description": "Application status (pending, approved, rejected)"},
])


@router.post("/apply")
@limiter.limit("3/hour")  # SECURITY FIX H-4: Add rate limiting to prevent application spam
async def apply_partner(data: PartnerApplicationCreate, request: Request,
                        pg: AsyncSession = Depends(get_session)):
    # Phase 3a (D2): Postgres via PartnerApplicationsRepository.
    repo = PartnerApplicationsRepository(pg)
    if await repo.get_application_by_email(data.email.lower()):
        raise HTTPException(status_code=400, detail="Application already submitted for this email")
    app_id = f"app_{uuid.uuid4().hex[:12]}"
    doc = {
        "application_id": app_id,
        **data.model_dump(),
        "email": data.email.lower(),
        "status": "pending",
        "applied_at": datetime.now(timezone.utc),
        "reviewed_at": None,
        "reviewed_by": None,
        "notes": None,
    }
    await repo.create_application(doc)
    return {"message": "Application submitted successfully", "application_id": app_id}
