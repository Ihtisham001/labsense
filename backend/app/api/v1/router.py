"""Aggregate API v1 router."""

from fastapi import APIRouter

from app.api.v1.endpoints import (
    ai_summaries,
    analytics,
    auth,
    catalogue,
    consents,
    documents,
    fhir,
    inbound_fhir,
    integrations,
    invitations,
    ocr,
    organizations,
    patients,
    reports,
    system,
)

api_v1_router = APIRouter()
api_v1_router.include_router(auth.router)
api_v1_router.include_router(patients.router)
api_v1_router.include_router(invitations.router)
api_v1_router.include_router(organizations.router)
api_v1_router.include_router(consents.router)
api_v1_router.include_router(documents.router)
api_v1_router.include_router(ocr.router)
api_v1_router.include_router(catalogue.router)
api_v1_router.include_router(analytics.router)
api_v1_router.include_router(reports.router)
api_v1_router.include_router(ai_summaries.router)
api_v1_router.include_router(fhir.router)
api_v1_router.include_router(integrations.router)
api_v1_router.include_router(inbound_fhir.router)
api_v1_router.include_router(system.router)
