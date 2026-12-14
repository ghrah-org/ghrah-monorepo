"""Core 与 Subject 间的 Project 归属及消息动作。"""

from ghrah_kernel.integration.identity import Subject

SUBJECT_PRINCIPAL = Subject("ghrah", "subject", "service").ref
PROJECT_MOUNT = "/scheme/project/default"
MANAGED_SEND = "project_agent_managed_message_send"
