"""GET /me and PATCH /me/sharing (V-2; workplan §4.4)."""

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, StrictBool
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth.deps import current_user, require_role
from app.db import get_db
from app.models import Course, Enrollment, User

router = APIRouter(prefix="/me", tags=["me"])


def me_body(db: Session, user: User) -> dict:
    rows = db.execute(
        select(Course, Enrollment.course_role)
        .join(Enrollment, Enrollment.course_id == Course.id)
        .where(Enrollment.user_id == user.id)
        .order_by(Course.code, Course.term, Course.id)
    ).all()
    return {
        "id": user.id,
        "username": user.username,
        "role": user.role.value,
        "display_name": user.display_name,
        "share_with_instructor": bool(user.share_with_instructor),
        "courses": [
            {
                "id": course.id,
                "code": course.code,
                "term": course.term,
                "name": course.name,
                "course_role": course_role.value,
            }
            for course, course_role in rows
        ],
    }


@router.get("")
def get_me(user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    return me_body(db, user)


class SharingBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    share_with_instructor: StrictBool


@router.patch("/sharing")
def set_sharing(
    body: SharingBody,
    user: User = Depends(require_role("student")),
    db: Session = Depends(get_db),
) -> dict:
    user.share_with_instructor = body.share_with_instructor
    db.commit()
    return me_body(db, user)
