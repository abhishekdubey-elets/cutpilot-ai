"""Edit Like This: style profile library (per user) and applying a style to a project."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends

from cutpilot.api.deps import CurrentUser, DBSession, OwnedProject, ai_rate_limit, rate_limit
from cutpilot.schemas.chat import ChatMessageOut, ChatSendResponse, ChatSessionOut
from cutpilot.schemas.common import OkResponse
from cutpilot.schemas.style import (
    StyleApplyRequest,
    StyleProfileCreate,
    StyleProfileDetailOut,
    StyleProfileOut,
    StyleProfileUpdate,
)
from cutpilot.services import style_service as svc

router = APIRouter(prefix="/style-profiles", tags=["styles"], dependencies=[Depends(rate_limit)])
project_router = APIRouter(
    prefix="/projects/{project_id}/style-profiles",
    tags=["styles"],
    dependencies=[Depends(rate_limit)],
)


@router.get("", response_model=list[StyleProfileOut])
async def list_profiles(user: CurrentUser, db: DBSession) -> list[StyleProfileOut]:
    return [svc.serialize(r) for r in await svc.list_profiles(db, user)]


@router.get("/{profile_id}", response_model=StyleProfileDetailOut)
async def get_profile(profile_id: uuid.UUID, user: CurrentUser, db: DBSession) -> StyleProfileOut:
    return svc.serialize(await svc.get_profile(db, user, profile_id), detail=True)


@router.patch("/{profile_id}", response_model=StyleProfileOut)
async def update_profile(
    profile_id: uuid.UUID, body: StyleProfileUpdate, user: CurrentUser, db: DBSession
) -> StyleProfileOut:
    row = await svc.update_profile(
        db, user=user, profile_id=profile_id, name=body.name, profile=body.profile
    )
    return svc.serialize(row)


@router.post(
    "/{profile_id}/reanalyze", response_model=StyleProfileOut, dependencies=[Depends(ai_rate_limit)]
)
async def reanalyze(profile_id: uuid.UUID, user: CurrentUser, db: DBSession) -> StyleProfileOut:
    return svc.serialize(await svc.reanalyze(db, user=user, profile_id=profile_id))


@router.delete("/{profile_id}", response_model=OkResponse)
async def delete_profile(profile_id: uuid.UUID, user: CurrentUser, db: DBSession) -> OkResponse:
    await svc.delete_profile(db, user=user, profile_id=profile_id)
    return OkResponse()


@project_router.post(
    "", response_model=StyleProfileOut, status_code=202, dependencies=[Depends(ai_rate_limit)]
)
async def create_profile(
    body: StyleProfileCreate, project: OwnedProject, user: CurrentUser, db: DBSession
) -> StyleProfileOut:
    row = await svc.create_from_asset(
        db, project=project, user=user, asset_id=body.asset_id, name=body.name
    )
    return svc.serialize(row)


@project_router.post(
    "/{profile_id}/apply", response_model=ChatSendResponse, dependencies=[Depends(ai_rate_limit)]
)
async def apply_profile(
    profile_id: uuid.UUID,
    body: StyleApplyRequest,
    project: OwnedProject,
    user: CurrentUser,
    db: DBSession,
) -> ChatSendResponse:
    options = body.model_dump(exclude={"asset_id", "timeline_id"})
    session, user_msg, assistant, job_id = await svc.apply_profile(
        db,
        project=project,
        user=user,
        profile_id=profile_id,
        options=options,
        asset_id=body.asset_id,
        timeline_id=body.timeline_id,
    )
    return ChatSendResponse(
        session=ChatSessionOut.model_validate(session),
        user_message=ChatMessageOut.model_validate(user_msg),
        assistant_message=ChatMessageOut.model_validate(assistant),
        job_id=job_id,
    )
