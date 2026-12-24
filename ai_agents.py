"""Agentes que pueden editar. Cada transporte ofrece models() y ask() con el mismo contrato."""

import claude_local
import codex_local

TRANSPORTS = {"codex": codex_local, "claude": claude_local}
NAMES = {"codex": "Codex", "claude": "Claude"}
ACCOUNTS = {"codex": "ChatGPT", "claude": "Claude"}
DEFAULT = "codex"


def known(agent):
    return agent if agent in TRANSPORTS else DEFAULT


def name(turn):
    """Los chats y borradores anteriores a Claude no guardaban el agente."""
    return NAMES[known(turn.get("agent"))]


def ask(agent, *args, **kwargs):
    return TRANSPORTS[known(agent)].ask(*args, **kwargs)
