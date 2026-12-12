"""Blueprint templates and stateless validation."""

from typing import Any, Dict, List

from fastapi import APIRouter, Depends, HTTPException, Query

from src.auth.service import Identity
from src.blueprint import Blueprint, build_template, list_templates
from src.blueprint.drafts import drafts
from src.blueprint.templates import DEFAULT_LOCALE, LOCALES
from src.routes.deps import current_identity

router = APIRouter(prefix="/api", tags=["blueprints"])


@router.get("/blueprint-templates", summary="List starter blueprints")
def templates(locale: str = Query(default=DEFAULT_LOCALE, description=f"One of {', '.join(LOCALES)}")) -> List[Dict[str, str]]:
    return list_templates(locale)


@router.get("/blueprint-templates/{key}", summary="A starter blueprint")
def template(key: str, locale: str = DEFAULT_LOCALE) -> Dict[str, Any]:
    """A complete blueprint document to adapt; it is not saved anywhere."""
    try:
        return build_template(key, locale).to_json()
    except KeyError:
        raise HTTPException(status_code=404, detail=f"Unknown template {key!r}")


@router.post("/blueprints/validate", summary="Validate a blueprint without saving it")
def validate(blueprint: Blueprint, identity: Identity = Depends(current_identity)) -> Dict[str, Any]:
    """Returns the normalised document (defaults filled in), its size and a ``draft_id`` the review card can load it
    by. Invalid documents get a 422 saying why."""
    nodes = blueprint.nodes()
    document = blueprint.to_json()
    return {
        "valid": True,
        "draft_id": drafts.put(document, identity.user_id),
        "blueprint": document,
        "stats": {
            "categories": len(nodes),
            "leaf_categories": len(blueprint.leaf_keys()),
            "groups": len(blueprint.groups),
            "dimensions": len(blueprint.dimensions),
            "rules": len(blueprint.rules),
        },
    }


@router.get("/blueprints/drafts/{draft_id}", summary="A blueprint draft the assistant proposed")
def draft(draft_id: str, identity: Identity = Depends(current_identity)) -> Dict[str, Any]:
    """The document behind a ``draft_id`` of validate / preview, for whoever asked for it. Drafts expire after two
    hours and do not survive a restart: a 404 means "ask the assistant to propose it again"."""
    found = drafts.get(draft_id, identity.user_id, trusted=identity.trusted)
    if found is None:
        raise HTTPException(status_code=404, detail="Unknown or expired draft")
    return found
