"""滤镜工坊统一业务错误。"""
from __future__ import annotations


class StudioError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
