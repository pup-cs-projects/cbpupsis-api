"""No shared HTTP mounts; grade appeal endpoints live in each role's app."""

from fastapi import APIRouter

router = APIRouter()
