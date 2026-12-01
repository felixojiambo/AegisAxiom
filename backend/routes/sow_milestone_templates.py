"""SOW Milestone Templates - Reusable milestone presets sortable by Line of Business.

Phase 3a (D19): Postgres via ``SowMilestoneTemplatesRepository`` (milestones are a
child table, bullets JSONB; §A3).
"""
from fastapi import APIRouter, HTTPException, Depends
from datetime import datetime, timezone
from typing import Optional
import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from auth_helper import get_current_user, has_perm
from db.session import get_session
from models import SOWMilestoneTemplateCreate, SOWMilestoneTemplateUpdate
from repositories.sow_milestone_templates import SowMilestoneTemplatesRepository
from services.api_time import api_doc
from services.field_registry import register_fields, register_module_events, register_module_config

router = APIRouter()

VALID_LOBS = {"professional_services", "field_services", "wholesale_mrr"}

register_module_config("sow_milestone_templates", "sow_milestone_templates", "template_id", "Sales Ops")
register_module_events("sow_milestone_templates", "sow_milestone_template", ["created", "updated", "deleted"])
register_fields("sow_milestone_templates", "sow_milestone_template", [
    {"name": "template_name", "type": "string", "label": "Template Name", "description": "Name of the milestone template"},
    {"name": "line_of_business", "type": "string", "label": "Line of Business", "description": "PS, FS, or Wholesale MRR"},
    {"name": "is_active", "type": "boolean", "label": "Is Active", "description": "Whether template is available for use"},
])


@router.get("/sow-milestone-templates")
async def list_templates(
    lob: Optional[str] = None,
    is_active: Optional[bool] = True,
    current_user=Depends(get_current_user),
    pg: AsyncSession = Depends(get_session),
):
    """List milestone templates, optionally filtered by Line of Business."""
    if not has_perm(current_user, "sales_ops.solutions_design.view"):
        raise HTTPException(status_code=403, detail="Insufficient permissions")

    if lob and lob not in VALID_LOBS:
        raise HTTPException(status_code=400, detail=f"Invalid LOB. Must be one of: {', '.join(sorted(VALID_LOBS))}")

    templates = [api_doc(t) for t in await SowMilestoneTemplatesRepository(pg).list_templates(
        line_of_business=lob or None, is_active=is_active, limit=500)]
    return {"items": templates, "total": len(templates)}


@router.get("/sow-milestone-templates/{template_id}")
async def get_template(template_id: str, current_user=Depends(get_current_user),
    pg: AsyncSession = Depends(get_session)):
    if not has_perm(current_user, "sales_ops.solutions_design.view"):
        raise HTTPException(status_code=403, detail="Insufficient permissions")

    template = await SowMilestoneTemplatesRepository(pg).get_template(template_id)
    if not template:
        raise HTTPException(status_code=404, detail="Template not found")
    return api_doc(template)


@router.post("/sow-milestone-templates")
async def create_template(data: SOWMilestoneTemplateCreate, current_user=Depends(get_current_user),
    pg: AsyncSession = Depends(get_session)):
    """Create a new milestone template. Admin only."""
    if not has_perm(current_user, "contract_templates.create"):
        raise HTTPException(status_code=403, detail="Insufficient permissions")

    if data.line_of_business not in VALID_LOBS:
        raise HTTPException(status_code=400, detail=f"Invalid LOB. Must be one of: {', '.join(sorted(VALID_LOBS))}")
    if not data.template_name.strip():
        raise HTTPException(status_code=400, detail="Template name is required")

    repo = SowMilestoneTemplatesRepository(pg)
    if await repo.get_template_by_name(data.template_name):
        raise HTTPException(status_code=400, detail="Template with this name already exists")

    template_id = f"smt_{uuid.uuid4().hex[:12]}"
    now = datetime.now(timezone.utc)
    template = {
        "template_id": template_id,
        "template_name": data.template_name.strip(),
        "description": data.description,
        "line_of_business": data.line_of_business,
        "milestones": [m.model_dump() for m in (data.milestones or [])],
        "is_active": True,
        "created_by": current_user.user_id,
        "created_by_name": current_user.name,
        "created_at": now,
        "updated_at": now,
    }
    created = await repo.create_template(template)
    return {"message": "Template created successfully", "template": api_doc(created)}


@router.put("/sow-milestone-templates/{template_id}")
async def update_template(template_id: str, data: SOWMilestoneTemplateUpdate, current_user=Depends(get_current_user),
    pg: AsyncSession = Depends(get_session)):
    if not has_perm(current_user, "contract_templates.edit"):
        raise HTTPException(status_code=403, detail="Insufficient permissions")

    repo = SowMilestoneTemplatesRepository(pg)
    template = await repo.get_template(template_id)
    if not template:
        raise HTTPException(status_code=404, detail="Template not found")

    update_data = {"updated_at": datetime.now(timezone.utc)}
    payload = data.model_dump(exclude_unset=True)

    if "line_of_business" in payload and payload["line_of_business"] not in VALID_LOBS:
        raise HTTPException(status_code=400, detail=f"Invalid LOB. Must be one of: {', '.join(sorted(VALID_LOBS))}")

    if "template_name" in payload and payload["template_name"] != template.template_name:
        if await repo.get_template_by_name(payload["template_name"]):
            raise HTTPException(status_code=400, detail="Template with this name already exists")

    if "milestones" in payload and payload["milestones"] is not None:
        # serialize Pydantic models if needed
        payload["milestones"] = [
            m.model_dump() if hasattr(m, "model_dump") else m for m in payload["milestones"]
        ]

    update_data.update({k: v for k, v in payload.items() if v is not None})

    # A milestones payload replaces the whole list, as the Mongo $set did.
    updated = await repo.update_template(template_id, update_data)
    return {"message": "Template updated successfully", "template": api_doc(updated) if updated else None}


@router.delete("/sow-milestone-templates/{template_id}")
async def delete_template(template_id: str, current_user=Depends(get_current_user),
    pg: AsyncSession = Depends(get_session)):
    """Soft delete (set is_active=False)."""
    if not has_perm(current_user, "contract_templates.delete"):
        raise HTTPException(status_code=403, detail="Insufficient permissions")

    repo = SowMilestoneTemplatesRepository(pg)
    if not await repo.get_template(template_id):
        raise HTTPException(status_code=404, detail="Template not found")

    await repo.set_active(template_id, False, at=datetime.now(timezone.utc))
    return {"message": "Template deleted successfully"}
