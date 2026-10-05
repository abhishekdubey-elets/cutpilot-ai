"""Designed thumbnails: generate, edit (instant re-render), duplicate, choose, download."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends
from fastapi.responses import FileResponse, RedirectResponse, Response

from cutpilot.api.deps import CurrentUser, DBSession, OwnedProject, ai_rate_limit, rate_limit
from cutpilot.core.errors import NotFoundError
from cutpilot.schemas.analysis import AnalyzeResponse
from cutpilot.schemas.common import OkResponse
from cutpilot.schemas.job import JobOut
from cutpilot.schemas.thumbnail import (
    ThumbnailDesignOut,
    ThumbnailDesignUpdate,
    ThumbnailGenerateRequest,
)
from cutpilot.services import thumbnail_service as svc
from cutpilot.storage import get_storage

router = APIRouter(
    prefix="/projects/{project_id}/thumbnail-designs",
    tags=["thumbnails"],
    dependencies=[Depends(rate_limit)],
)


@router.get("", response_model=list[ThumbnailDesignOut])
async def list_designs(project: OwnedProject, db: DBSession) -> list[ThumbnailDesignOut]:
    return [svc.serialize(r) for r in await svc.list_designs(db, project)]


@router.post("/generate", response_model=AnalyzeResponse, dependencies=[Depends(ai_rate_limit)])
async def generate(
    body: ThumbnailGenerateRequest, project: OwnedProject, user: CurrentUser, db: DBSession
) -> AnalyzeResponse:
    job = await svc.start_generation(
        db,
        project=project,
        user=user,
        asset_id=body.asset_id,
        count=body.count,
        aspect=body.aspect,
        templates=list(body.templates) if body.templates else None,
        headline=body.headline,
    )
    return AnalyzeResponse(jobs=[JobOut.model_validate(job).model_dump(mode="json")])


@router.get("/{design_id}", response_model=ThumbnailDesignOut)
async def get_design(
    design_id: uuid.UUID, project: OwnedProject, db: DBSession
) -> ThumbnailDesignOut:
    return svc.serialize(await svc.get_design(db, project, design_id))


@router.patch("/{design_id}", response_model=ThumbnailDesignOut)
async def update_design(
    design_id: uuid.UUID, body: ThumbnailDesignUpdate, project: OwnedProject, db: DBSession
) -> ThumbnailDesignOut:
    return svc.serialize(await svc.update_design(db, project, design_id, body))


@router.post("/{design_id}/duplicate", response_model=ThumbnailDesignOut, status_code=201)
async def duplicate_design(
    design_id: uuid.UUID, project: OwnedProject, db: DBSession
) -> ThumbnailDesignOut:
    return svc.serialize(await svc.duplicate_design(db, project, design_id))


@router.post("/{design_id}/use", response_model=ThumbnailDesignOut)
async def use_design(
    design_id: uuid.UUID, project: OwnedProject, db: DBSession
) -> ThumbnailDesignOut:
    return svc.serialize(await svc.use_as_project_thumbnail(db, project, design_id))


@router.delete("/{design_id}", response_model=OkResponse)
async def delete_design(design_id: uuid.UUID, project: OwnedProject, db: DBSession) -> OkResponse:
    await svc.delete_design(db, project, design_id)
    return OkResponse()


@router.get("/{design_id}/cutout")
async def design_cutout(design_id: uuid.UUID, project: OwnedProject, db: DBSession) -> Response:
    """The subject with the background removed, as a transparent PNG."""
    data, filename = await svc.subject_cutout_png(db, project, design_id)
    return Response(
        data,
        media_type="image/png",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "private, max-age=600",
        },
    )


@router.get("/{design_id}/image")
async def design_image(
    design_id: uuid.UUID, project: OwnedProject, db: DBSession, download: bool = False
) -> Response:
    row = await svc.get_design(db, project, design_id)
    if not row.image_key:
        raise NotFoundError("Thumbnail not rendered yet")
    words = "-".join(
        w for w in "".join(c if c.isalnum() else " " for c in row.headline).split()[:6]
    ).lower()
    filename = f"thumbnail-{words or 'design'}-{row.aspect.replace(':', 'x')}.jpg"
    storage = get_storage()
    signed = storage.signed_url(row.image_key, filename=filename if download else None)
    if signed:
        return RedirectResponse(signed, status_code=307)
    path = storage.local_path(row.image_key)
    if path is None:
        raise NotFoundError("File not available")
    headers = {"Cache-Control": "private, max-age=31536000, immutable"}
    if download:
        headers["Content-Disposition"] = f'attachment; filename="{filename}"'
    return FileResponse(path, media_type="image/jpeg", headers=headers)
