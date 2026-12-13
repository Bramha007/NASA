"""Isolated v2 railway disruption email pipeline (body-only extraction, attachments ignored)."""

from nasa_v2.config import V2Settings, get_v2_settings
from nasa_v2.pipeline import PipelineOutcome, process_msg_file

__all__ = ["PipelineOutcome", "V2Settings", "get_v2_settings", "process_msg_file"]
