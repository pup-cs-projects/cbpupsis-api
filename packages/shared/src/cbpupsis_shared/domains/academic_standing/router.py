"""No shared HTTP mounts; standing endpoints live in student and admin apps."""

from fastapi import APIRouter

router = APIRouter()
