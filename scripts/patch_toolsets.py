#!/usr/bin/env python3
"""
Patch: Add "steward" to _HERMES_CORE_TOOLS in toolsets.py

Changes needed in hermes-agent/toolsets.py:
1. Add "steward" to the _HERMES_CORE_TOOLS list (after kanban tools)
"""

# The patch to apply manually:
#
# In ~/.hermes/hermes-agent/toolsets.py, after line 67:
#     "kanban_comment", "kanban_create", "kanban_link",
# Add:
#     # Steward task management
#     "steward",

# Below is the current state of _HERMES_CORE_TOOLS (from toolsets.py line 31-70)
# for reference when applying the patch.

_HERMES_CORE_TOOLS_REFERENCE = [
    # Web
    "web_search", "web_extract",
    # Terminal + process management
    "terminal", "process",
    # File manipulation
    "read_file", "write_file", "patch", "search_files",
    # Vision + image generation
    "vision_analyze", "image_generate",
    # Skills
    "skills_list", "skill_view", "skill_manage",
    # Browser automation
    "browser_navigate", "browser_snapshot", "browser_click",
    "browser_type", "browser_scroll", "browser_back",
    "browser_press", "browser_get_images",
    "browser_vision", "browser_console", "browser_cdp", "browser_dialog",
    # Text-to-speech
    "text_to_speech",
    # Planning & memory
    "todo", "memory",
    # Session history search
    "session_search",
    # Clarifying questions
    "clarify",
    # Code execution + delegation
    "execute_code", "delegate_task",
    # Cronjob management
    "cronjob",
    # Cross-platform messaging (gated on gateway running via check_fn)
    "send_message",
    # Home Assistant smart home control (gated on HASS_TOKEN via check_fn)
    "ha_list_entities", "ha_get_state", "ha_list_services", "ha_call_service",
    # Kanban multi-agent coordination
    "kanban_show", "kanban_complete", "kanban_block", "kanban_heartbeat",
    "kanban_comment", "kanban_create", "kanban_link",
    # Steward task management  <-- ADD THIS
    "steward",                     # <-- ADD THIS
]
