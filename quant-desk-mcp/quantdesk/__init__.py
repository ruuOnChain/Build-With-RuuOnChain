"""Quant Desk MCP: an open source quant desk for AI agents."""

__version__ = "2.0.0"

from .audit import AuditLog
from .config import Policy
from .desk import Desk
from .lab import Lab
from .state import DeskState
from .strategies import StrategySpec, signal

__all__ = ["AuditLog", "Desk", "DeskState", "Lab", "Policy", "StrategySpec", "signal", "__version__"]
