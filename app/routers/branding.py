from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse

from ..services import branding

router = APIRouter(prefix="/branding")


@router.get("/{slug}/{variant}")
def logo(slug: str, variant: str):
    """Public on purpose: the logo appears on portal and sign-in pages before anyone signs in."""
    p = branding.find(slug, variant)
    if not p:
        raise HTTPException(404)
    return FileResponse(p, media_type=branding.TYPES[p.suffix[1:]], headers={
        "Cache-Control": "public, max-age=86400",
        "X-Content-Type-Options": "nosniff",
        # an SVG opened directly can't run anything
        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; img-src data:",
    })
