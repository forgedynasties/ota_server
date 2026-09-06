from pydantic import BaseModel
from typing import Optional, List


class DevicePoll(BaseModel):
    serial_number: str
    build_id: str


class UpdateRequest(DevicePoll):
    pass


class UpdateResponse(BaseModel):
    update_available: bool
    update_url: Optional[str] = None
    payload_offset: Optional[int] = None
    payload_size: Optional[int] = None
    payload_headers: Optional[List[str]] = None

class UpdateStatusReport(BaseModel):
    serial_number: str
    build_id: str
    phase: str  # downloading | installing | complete | failed | idle
    progress: Optional[int] = None
    error: Optional[str] = None


class UpdateConfigModel(BaseModel):
    latest_build_id: str
    update_url: str
    payload_offset: int
    payload_size: int
    payload_headers: List[str]

class GroupUpdateConfig(BaseModel):
    """The actual update payload for a specific group"""
    latest_build_id: str
    update_url: str
    payload_offset: int
    payload_size: int
    payload_headers: List[str]
    enabled: bool = True  # Your requirement: enable/disable per group

class GroupModel(BaseModel):
    """The Group container"""
    name: str  # e.g., "beta-testers", "internal-qa", "production"
    config: GroupUpdateConfig
    allowlist: List[str]  # List of serial numbers
    priority: int = 0  # Higher number = matched first when a serial is in multiple groups