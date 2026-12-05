"""No shared HTTP mounts; evaluation routes live in the app domains."""

from fastapi import APIRouter

router = APIRouter()
