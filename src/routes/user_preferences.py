"""Per-user onboarding preferences routes."""

from fastapi import APIRouter, Depends, HTTPException

from src.auth.config import auth_enabled
from src.auth.service import Identity
from src.routes.deps import current_identity

from src.models.user_preferences import UserPreferencesResponse, UserPreferencesUpdate
from src.services.user_preferences_service import UserPreferencesService

router = APIRouter(prefix="/api/preferences", tags=["preferences"])


def own_user_id(user_id: str, identity: Identity = Depends(current_identity)) -> str:
    """With auth on, the ``user_id`` in the path must be the caller (a service token may act for anybody)."""
    if auth_enabled() and not identity.trusted and user_id != identity.user_id:
        raise HTTPException(status_code=403, detail="These preferences belong to another user")
    return user_id


def get_preferences_service():
    from src.database.init import get_unscoped_session

    session = get_unscoped_session()
    service = UserPreferencesService(session=session)
    try:
        yield service
    finally:
        session.close()


@router.get(
    "/{user_id}",
    response_model=UserPreferencesResponse,
    summary="Get a user's onboarding preferences",
    response_description="The user's preferences (auto-created if missing)",
)
def get_preferences(
    user_id: str = Depends(own_user_id),
    service: UserPreferencesService = Depends(get_preferences_service),
):
    """Return the preferences record for user_id, creating an empty one if it doesn't exist yet."""
    return service.get_preferences(user_id)


@router.put(
    "/{user_id}",
    response_model=UserPreferencesResponse,
    summary="Partially update a user's onboarding preferences",
    response_description="The updated preferences",
)
def update_preferences(
    updates: UserPreferencesUpdate,
    user_id: str = Depends(own_user_id),
    service: UserPreferencesService = Depends(get_preferences_service),
):
    """Merge the given fields into the user's preferences record."""
    return service.update_preferences(user_id, updates.model_dump(exclude_unset=True))


@router.post(
    "/{user_id}/confirm",
    response_model=UserPreferencesResponse,
    summary="Confirm onboarding for a user",
    response_description="The preferences marked as onboarding_completed",
)
def confirm_preferences(
    user_id: str = Depends(own_user_id),
    service: UserPreferencesService = Depends(get_preferences_service),
):
    """Mark onboarding as completed for user_id, after the user reviews the draft in the UI."""
    return service.confirm_onboarding(user_id)
