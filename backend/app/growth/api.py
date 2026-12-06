from fastapi import APIRouter

from . import entries, overview, portraits, reminders, warnings

router = APIRouter()
router.include_router(entries.router)
router.include_router(overview.router)
router.include_router(warnings.router)
router.include_router(reminders.router)
router.include_router(portraits.router)
