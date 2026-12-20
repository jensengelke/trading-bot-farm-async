"""
Gateway Monitor Bot Configuration Schema.

Defines Pydantic model for validating the Gateway Monitor bot configuration.
"""

from typing import Literal, Optional
from pydantic import BaseModel, Field


class GatewayMonitorConfig(BaseModel):
    """Configuration schema for the gateway monitor bot."""
    type: Literal["gateway_monitor"] = Field(..., description="Bot type identifier")
    name: str = Field(default="IB Gateway", description="Name used in Telegram messages (put the instance in it)")
    connection: str = Field(default="default", description="Telegram connection name from .secret-config.yaml")

    notify_on_connection: bool = Field(
        default=True, description="Telegram message when the IB connection drops or is established"
    )

    interval_seconds: float = Field(default=60.0, gt=0, description="Seconds between probes")
    probe_timeout_seconds: float = Field(
        default=20.0, gt=0, description="Seconds the SPX contract lookup may take before it counts as unanswered"
    )
    grace_seconds: float = Field(
        default=300.0, ge=0,
        description="How long the Gateway may stay half-dead before the restart command runs (0 = at once)"
    )
    restart_command: Optional[str] = Field(
        default=None,
        description="Command that restarts the Gateway container, e.g. 'systemctl --user restart ib-gateway-live.service'. "
                    "Empty: only alert, never restart"
    )

    model_config = {
        "extra": "forbid",
        "str_strip_whitespace": True,
    }
